"""What the car's signals did during one run, as the probe recorded them (vss.py record), and a deed judged by it.

A record is one JSON line per change: {"t": seconds (this machine's clock), "path": VSS path, "value": its value}; the
first line of a path is its value when the subscription began. A deed is judged on the change after her words were
sent, never on a snapshot: "it was open already" is not "she opened it" (steps/kuksa-probe.md, part 1). What moved
after her words and was not asked for is a fault too, among the paths a person's deed moves (doors, windows, locks,
the roof, the trunk, the hood); a sensor that moves by itself (a temperature, the speed) is recorded, never a fault.
"""
import json


def load(path):
    """The record's changes, oldest first."""
    rows = []
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                d = json.loads(line)
                if "path" in d and "t" in d:
                    rows.append(d)
    return sorted(rows, key=lambda r: r["t"])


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


def judge(changes, sent_at, wanted, deeds):
    """Faults of one run: each wanted {path: value} must become so after `sent_at`; a path of `deeds` (the paths a
    deed moves) that changed after `sent_at` and is not wanted is a fault too."""
    faults = []
    changes = transitions(changes)
    after = [r for r in changes if r["t"] > sent_at]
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
    for path in sorted({r["path"] for r in after if r["path"] in deeds and r["path"] not in wanted}):
        moved = [r["value"] for r in after if r["path"] == path]
        faults.append(f"vehicle: {path} moved to {json.dumps(moved[-1])}, not asked")
    return faults
