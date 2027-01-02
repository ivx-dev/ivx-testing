"""The vehicle adapter's hands: the guest's KUKSA Databroker, read and actuated, as ivxemu's own Vss reads it.

    python vss.py --ssh 'ssh ... root@localhost' --port 15610 get PATH...      a JSON object {PATH: value or null}
    python vss.py --ssh '...' --port 15610 actuate PATH=VALUE...             each asked of the car, as a plugin asks it
    python vss.py --ssh '...' --port 15610 record OUT.csv PATH...            every value, until TERM (moves.py: its form)

Run with ivxemu's Python (grpc, kuksa); the runner (run.py) calls it. The port is the guest's 55555 forwarded to this
machine. Reads use the image's read-only token for the emulator (/etc/ivx/vehicle/ivxemu.token); an actuation, only for
a mission's setup and cleanup, uses the cabin's set token (/etc/ivx/vehicle/ivx-cabin-set.token), so that the car's own
stand-in moves the door as it does for the cabin. Both are read over ssh and kept in memory only: never written, never
printed. A test guest only; record only reads, and --host names another broker (the Pi, the lab's bench: read only).
A record is kuksa-csv-provider's CSV with a .json beside it (moves.py says both); a path the broker does not know is
named in the .json and left out of the subscription.
"""
import argparse
import json
import pathlib
import shlex
import signal
import subprocess
import sys
import time

import grpc
from kuksa.val.v2 import types_pb2, val_pb2, val_pb2_grpc


def guest(ssh, command):
    r = subprocess.run([*ssh, command], capture_output=True, text=True, timeout=30)
    if r.returncode:
        raise SystemExit(f"vss: in the guest: {r.stderr.strip() or r.returncode}")
    return r.stdout


def stub(ssh, port, token, host="127.0.0.1"):
    ca = guest(ssh, "cat /etc/kuksa-val/CA.pem").encode()
    bearer = guest(ssh, f"cat /etc/ivx/vehicle/{token}").strip()
    channel = grpc.secure_channel(f"{host}:{port}", grpc.ssl_channel_credentials(ca),
                                  options=[("grpc.ssl_target_name_override", "localhost")])
    return val_pb2_grpc.VALStub(channel), [("authorization", f"Bearer {bearer}")]


FIELD = {"BOOLEAN": "bool", "STRING": "string", "INT8": "int32", "INT16": "int32", "INT32": "int32", "INT64": "int64",
         "UINT8": "uint32", "UINT16": "uint32", "UINT32": "uint32", "UINT64": "uint64", "FLOAT": "float", "DOUBLE": "double"}


def typed(s, md, path, text):
    """The value in the signal's own type, as the Databroker declares it (a window's Position is a Uint8)."""
    r = s.ListMetadata(val_pb2.ListMetadataRequest(root=path), metadata=md, timeout=5)
    kind = types_pb2.DataType.Name(r.metadata[0].data_type).removeprefix("DATA_TYPE_") if r.metadata else ""
    field = FIELD.get(kind)
    if not field:
        return value(text)
    if field == "bool":
        return types_pb2.Value(bool=text.lower() == "true")
    if field == "string":
        return types_pb2.Value(string=text)
    if field in ("float", "double"):
        return types_pb2.Value(**{field: float(text)})
    return types_pb2.Value(**{field: int(float(text))})


def value(text):
    """A mission's value as the Databroker's: true/false, a whole number, a number, else text."""
    low = text.lower()
    if low in ("true", "false"):
        return types_pb2.Value(bool=low == "true")
    try:
        return types_pb2.Value(int32=int(text))
    except ValueError:
        pass
    try:
        return types_pb2.Value(float=float(text))
    except ValueError:
        return types_pb2.Value(string=text)


def plain(dp):
    """A datapoint's value as JSON has it; None when it has none."""
    k = dp.value.WhichOneof("typed_value") if dp.HasField("value") else None
    return getattr(dp.value, k) if k else None


def rows(entries, t):
    """One subscription message's values as (t, path, value), by path."""
    return [(t, p, plain(dp)) for p, dp in sorted(entries.items())]


def record(s, md, out, paths):
    """Every value of `paths` into `out` (kuksa-csv-provider's CSV, moves.Record) until TERM or INT; the unknown paths
    named and left out."""
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # moves.py beside it (-I leaves it out)
    import moves
    rec, ended = moves.Record(out), None
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        known = []
        for p in paths:
            try:
                ok = bool(s.ListMetadata(val_pb2.ListMetadataRequest(root=p), metadata=md, timeout=5).metadata)
            except grpc.RpcError:
                ok = False
            (known.append if ok else rec.unknown)(p)
        if not known:
            ended = "nothing known"
            return 2
        for msg in s.Subscribe(val_pb2.SubscribeRequest(signal_paths=known), metadata=md):
            for t, p, v in rows(msg.entries, time.time()):
                rec.add(t, p, v)
    except grpc.RpcError as e:   # the status code alone: never the broker's words (its address)
        ended = e.code().name
        return 1
    except (KeyboardInterrupt, SystemExit):
        ended = "stopped"
    finally:
        rec.close(ended)
    return 0


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--ssh", required=True)
    a.add_argument("--port", type=int, required=True)
    a.add_argument("--host", default="127.0.0.1", help="the broker (a forward of the guest's 55555 by default)")
    a.add_argument("what", choices=["get", "actuate", "record"])
    a.add_argument("items", nargs="+")
    a = a.parse_args()
    ssh = shlex.split(a.ssh)
    if a.what == "record":
        s, md = stub(ssh, a.port, "ivxemu.token", a.host)
        return record(s, md, a.items[0], a.items[1:])
    if a.what == "get":
        s, md = stub(ssh, a.port, "ivxemu.token", a.host)
        out = {}
        for p in a.items:          # one at a time: a path the Databroker does not know fails only itself
            try:
                r = s.GetValues(val_pb2.GetValuesRequest(signal_ids=[types_pb2.SignalID(path=p)]), metadata=md, timeout=5)
                out[p] = plain(r.data_points[0])
            except grpc.RpcError as e:
                out[p] = {"error": e.code().name}
        print(json.dumps(out))
        return 0
    if a.host != "127.0.0.1":
        raise SystemExit("vss: actuate only on a test guest's own broker (127.0.0.1)")
    s, md = stub(ssh, a.port, "ivx-cabin-set.token")
    done, failed = actuate(s, md, a.items)
    print(json.dumps({"actuated": done, "refused": failed}))
    for p, code in failed.items():
        print(f"vss: actuate {p}: {code}", file=sys.stderr)
    return 1 if failed else 0


def actuate(s, md, items):
    """PATH=VALUE each, one at a time: ([paths actuated], {path: the status code}) -- the code alone, never the broker's
    words (its address). Before 2 Jan 2027 a refusal ended it with a grpc traceback, and a mission said only its tail."""
    done, failed = [], {}
    for item in items:
        p, _, v = item.partition("=")
        try:
            s.Actuate(val_pb2.ActuateRequest(signal_id=types_pb2.SignalID(path=p), value=typed(s, md, p, v)), metadata=md, timeout=10)
            done.append(p)
        except grpc.RpcError as e:
            failed[p] = e.code().name if hasattr(e, "code") else type(e).__name__
    return done, failed


if __name__ == "__main__":
    sys.exit(main())
