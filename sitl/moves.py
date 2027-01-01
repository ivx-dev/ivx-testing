"""What the car's signals did during one run, as the probe recorded them (vss.py record), and a deed judged by it.

A record is in KUKSA's own form, kuksa-csv-provider's CSV (steps/kuksa-probe.md v2), so that a recorded run can be
played again as it is: `field,signal,value,delay`, one row a value as the Databroker sent it, field `current`, delay
the seconds until the next row (a player sets a row, then waits its delay; the last row's is 0). The first row of a
path is its value when the subscription began; a path with no value yet has no row. Beside it, FILE.json holds what
the CSV cannot: the first row's time on this machine's clock (the judge places her words by it), the paths the broker
did not know, and how the subscription ended. Never a value in it. A deed is judged on the change after her words were
sent, never on a snapshot: "it was open already" is not "she opened it" (steps/kuksa-probe.md, part 1). What moved
after her words and was not asked for is a fault too, among the paths a person's deed moves (doors, windows, locks,
the roof, the trunk, the hood); a sensor that moves by itself (a temperature, the speed) is recorded, never a fault.
"""
import csv
import json
import pathlib

HEADER = ["field", "signal", "value", "delay"]


def text(v):
    """A value as the CSV writes it: true/false, a number, else the text."""
    return ("true" if v else "false") if isinstance(v, bool) else str(v)


def parsed(s):
    """A CSV value as the judge compares it."""
    low = s.strip().lower()
    if low in ("true", "false"):
        return low == "true"
    for kind in (int, float):
        try:
            return kind(s)
        except ValueError:
            pass
    return s


class Record:
    """A record being written: each row held until the next comes, for its delay."""

    def __init__(self, path):
        self.path = pathlib.Path(path)
        self.f = open(self.path, "w", newline="", buffering=1)
        self.w = csv.writer(self.f)
        self.w.writerow(HEADER)
        self.meta = {"start": None, "unknown": [], "ended": None}
        self.held = None

    def add(self, t, signal, value):
        if value is None:   # no value yet: the CSV has no row for it
            return
        if self.meta["start"] is None:
            self.meta["start"] = t
            self.write_meta()
        if self.held:
            ht, hs, hv = self.held
            self.w.writerow(["current", hs, text(hv), f"{max(t - ht, 0):.3f}"])
        self.held = (t, signal, value)

    def unknown(self, signal):
        self.meta["unknown"].append(signal)

    def close(self, ended=None):
        if self.held:
            self.w.writerow(["current", self.held[1], text(self.held[2]), "0"])
            self.held = None
        self.meta["ended"] = ended
        self.write_meta()
        self.f.close()

    def write_meta(self):
        self.path.with_suffix(".json").write_text(json.dumps(self.meta))


def load(path):
    """The record's changes, oldest first: [{t, path, value}], t on this machine's clock (its .json's start)."""
    path = pathlib.Path(path)
    meta = json.loads(path.with_suffix(".json").read_text()) if path.with_suffix(".json").exists() else {}
    t, rows = meta.get("start") or 0.0, []
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            if r.get("field") != "current" or not r.get("signal"):
                continue   # a target row is what was asked of an actuator: compared, never a change of the car
            rows.append({"t": t, "path": r["signal"], "value": parsed(r["value"])})
            t += float(r.get("delay") or 0)
    return rows


def value_at(changes, path, t):
    """The path's last value at or before t; None when the record has none."""
    v = None
    for r in changes:
        if r["t"] > t:
            break
        if r["path"] == path:
            v = r["value"]
    return v


def transitions(changes):
    """The rows where a path's value became another: a publisher that sends the same value again (the vehicle
    stand-in does every few seconds) moves nothing. The first row of each path is its value at the start, kept."""
    last, out = {}, []
    for r in changes:
        if r["path"] not in last or last[r["path"]] != r["value"]:
            out.append(r)
        last[r["path"]] = r["value"]
    return out


def judge(changes, sent_at, wanted, deeds, ours=()):
    """Faults of one run: each wanted {path: value} must become so after `sent_at`; a path of `deeds` (the paths a
    deed moves) that changed after `sent_at` and is not wanted is a fault too. `ours`: (path, from, to), the runner's
    own setting of a path in that span (a moment's signals held and set back), which is nobody's deed."""
    faults = []
    changes = transitions(changes)
    after = [r for r in changes if r["t"] > sent_at]
    mine = lambda r: any(r["path"] == p and a <= r["t"] <= b for p, a, b in ours)
    unasked = [r for r in after if not mine(r)]
    for path, want in wanted.items():
        if any(r["path"] == path and r["value"] == want for r in after):
            continue
        before = value_at(changes, path, sent_at)
        if before == want:
            faults.append(f"vehicle: {path} was {json.dumps(want)} already; nothing moved it after her words")
        elif before is None and not any(r["path"] == path for r in changes):
            faults.append(f"vehicle: {path} is not in the record (not subscribed, or unknown to the broker)")
        else:
            last = value_at(changes, path, float("inf"))
            faults.append(f"vehicle: {path} did not become {json.dumps(want)} after her words (last {json.dumps(last)})")
    for path in sorted({r["path"] for r in unasked if r["path"] in deeds and r["path"] not in wanted}):
        moved = [r["value"] for r in unasked if r["path"] == path]
        faults.append(f"vehicle: {path} moved to {json.dumps(moved[-1])}, not asked")
    return faults
