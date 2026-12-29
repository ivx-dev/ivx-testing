"""The vehicle adapter's hands: the guest's KUKSA Databroker, read and actuated, as ivxemu's own Vss reads it.

    python vss.py --ssh 'ssh ... root@localhost' --port 15610 get PATH...      a JSON object {PATH: value or null}
    python vss.py --ssh '...' --port 15610 actuate PATH=VALUE...             each asked of the car, as a plugin asks it

Run with ivxemu's Python (grpc, kuksa); the runner (run.py) calls it. The port is the guest's 55555 forwarded to this
machine. Reads use the image's read-only token for the emulator (/etc/ivx/vehicle/ivxemu.token); an actuation, only for
a mission's setup and cleanup, uses the cabin's set token (/etc/ivx/vehicle/ivx-cabin-set.token), so that the car's own
stand-in moves the door as it does for the cabin. Both are read over ssh and kept in memory only: never written, never
printed. A test guest only.
"""
import argparse
import json
import shlex
import subprocess
import sys

import grpc
from kuksa.val.v2 import types_pb2, val_pb2, val_pb2_grpc


def guest(ssh, command):
    r = subprocess.run([*ssh, command], capture_output=True, text=True, timeout=30)
    if r.returncode:
        raise SystemExit(f"vss: in the guest: {r.stderr.strip() or r.returncode}")
    return r.stdout


def stub(ssh, port, token):
    ca = guest(ssh, "cat /etc/kuksa-val/CA.pem").encode()
    bearer = guest(ssh, f"cat /etc/ivx/vehicle/{token}").strip()
    channel = grpc.secure_channel(f"127.0.0.1:{port}", grpc.ssl_channel_credentials(ca),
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


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--ssh", required=True)
    a.add_argument("--port", type=int, required=True)
    a.add_argument("what", choices=["get", "actuate"])
    a.add_argument("items", nargs="+")
    a = a.parse_args()
    ssh = shlex.split(a.ssh)
    if a.what == "get":
        s, md = stub(ssh, a.port, "ivxemu.token")
        out = {}
        for p in a.items:          # one at a time: a path the Databroker does not know fails only itself
            try:
                r = s.GetValues(val_pb2.GetValuesRequest(signal_ids=[types_pb2.SignalID(path=p)]), metadata=md, timeout=5)
                dp = r.data_points[0]
                k = dp.value.WhichOneof("typed_value") if dp.HasField("value") else None
                out[p] = getattr(dp.value, k) if k else None
            except grpc.RpcError as e:
                out[p] = {"error": e.code().name}
        print(json.dumps(out))
        return 0
    s, md = stub(ssh, a.port, "ivx-cabin-set.token")
    for item in a.items:
        p, _, v = item.partition("=")
        s.Actuate(val_pb2.ActuateRequest(signal_id=types_pb2.SignalID(path=p), value=typed(s, md, p, v)), metadata=md, timeout=10)
    print(json.dumps({"actuated": [i.partition("=")[0] for i in a.items]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
