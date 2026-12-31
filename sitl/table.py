#!/usr/bin/env python3
"""Level 2's one command: every mission file on one SITL guest, each mission RUNS times, and one page.

  table.py --out DIR --build TEXT --guest-port N [--skip phone sound] [--max-load 25] [-- run.py's own options]

Each file runs as its own run.py (one file that fails does not stop the others), its reports in DIR/FILE/. The page,
DIR/table.md: each file's green / unsteady / red / not run, then one line for each mission that is not green, with
its folder (DIR/FILE/STAMP/MISSION, where its runs' records and the picture of the screen are). No reply is on the
page: verdicts, the faults as run.py names them, cut short.
--page-only: write the page from DIR's reports as they are, running nothing.
--controls DIR: the runner's own controls (sitl/controls) run too, in DIR/controls; each must come out red, and a
control that does not is a red of the stand itself (an adapter that reads nothing).
"""
import argparse
import json
import os
import pathlib
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
COLUMNS = ("green", "unsteady", "red", "not run")


def kind(verdict):
    """A run.py verdict as the page's column."""
    for c in ("green", "unsteady", "red"):
        if verdict.startswith(c):
            return c
    return "not run"   # "could not be run", "not run yet"


def wait_load(limit, most=80 * 60):
    """Up to `most` seconds for a 1-minute load under `limit`; the load at the start, or None."""
    end = time.monotonic() + most
    while True:
        load = os.getloadavg()[0]
        if load < limit:
            return load
        if time.monotonic() > end:
            return None
        time.sleep(15)


def latest(folder):
    """The newest report of one file's folder: (its stamp folder, its missions), or (None, [])."""
    found = sorted(folder.glob("*/report.json"))
    if not found:
        return None, []
    return found[-1].parent, json.loads(found[-1].read_text()).get("missions", [])


def page(out, files, build, notes, controls=False):
    lines = [f"# SITL table: {build}", "", f"Folder: {out}", "",
             "| file | " + " | ".join(COLUMNS) + " |", "|---|" + "---|" * len(COLUMNS)]
    total, rest = dict.fromkeys(COLUMNS, 0), []
    for f in files:
        stamp, missions = latest(out / f)
        if not missions:
            lines.append(f"| {f} | " + " | ".join("–" for _ in COLUMNS) + f" |   {notes.get(f, 'no report')}")
            continue
        count = dict.fromkeys(COLUMNS, 0)
        for m in missions:
            c = kind(m.get("verdict", ""))
            count[c] += 1
            if c != "green":
                fault = "; ".join(m.get("faults") or [m.get("why", "")])[:200]
                runs = "/".join(m.get("runs") or [])
                where = stamp / m["id"]   # a mission that never ran has no folder
                rest.append(f"- {c}: {f} {m['id']} ({m.get('verdict')}{', ' + runs if runs else ''}): {fault}"
                            + (f"\n  {where.relative_to(out)}" if where.is_dir() else ""))
        for c in COLUMNS:
            total[c] += count[c]
        lines.append(f"| {f} | " + " | ".join(str(count[c]) for c in COLUMNS) + " |")
    lines.append("| all | " + " | ".join(str(total[c]) for c in COLUMNS) + " |")
    lines += ["", "## Not green", ""] + (rest or ["none"])
    if controls:
        _, ran = latest(out / "controls")
        lines += ["", "## Controls (each must be red)", ""] + [
            f"- {'red, as it must' if kind(m.get('verdict', '')) == 'red' else 'NOT RED: the stand reads nothing'}: {m['id']}"
            f" ({m.get('verdict')})" for m in ran] + ([] if ran else ["- no report: the controls did not run"])
        total["controls not red"] = sum(kind(m.get("verdict", "")) != "red" for m in ran) + (0 if ran else 1)
    (out / "table.md").write_text("\n".join(lines) + "\n")
    return total


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--out", required=True)
    a.add_argument("--build", required=True, help="what the guest runs, for the page and the reports")
    a.add_argument("--guest-port", type=int)
    a.add_argument("--missions", default=str(HERE / "missions"))
    a.add_argument("--files", nargs="*", default=[], help="mission files by name (default: every one)")
    a.add_argument("--skip", nargs="*", default=[], help="mission files left out, e.g. phone sound")
    a.add_argument("--runs", type=int, default=3)
    a.add_argument("--max-load", type=float, default=25)
    a.add_argument("--page-only", action="store_true")
    a.add_argument("--controls", default="", help="the controls' folder (sitl/controls): each must come out red")
    a.add_argument("rest", nargs=argparse.REMAINDER, help="after --: run.py's own options")
    args = a.parse_args(argv)
    out = pathlib.Path(args.out)
    files = args.files or sorted(p.stem for p in pathlib.Path(args.missions).glob("*.yaml") if p.stem != "expected-red")
    files = [f for f in files if f not in args.skip]
    notes = {}
    if not args.page_only:
        if args.guest_port is None:
            a.error("--guest-port is needed to run")
        rest = args.rest[1:] if args.rest[:1] == ["--"] else args.rest
        runs = [(f, pathlib.Path(args.missions), f) for f in files]
        if args.controls:
            runs.append(("controls", pathlib.Path(args.controls), "controls"))
        for f, src_dir, name_ in runs:
            load = wait_load(args.max_load)
            if load is None:
                notes[f] = f"not run: load above {args.max_load}"
                print(f"== {f}: {notes[f]}", flush=True)
                continue
            print(f"== {f} {time.strftime('%T')}, load {load:.1f}", flush=True)
            one = out / "missions" / f   # run.py reads a folder: the file alone, with its schema and expected reds
            one.mkdir(parents=True, exist_ok=True)
            for name in (name_ + ".yaml", "schema.json", "expected-red.yaml"):
                src = (src_dir if name == name_ + ".yaml" else pathlib.Path(args.missions)) / name
                if src.exists():
                    (one / name).write_bytes(src.read_bytes())
            with open(out / f"{f}.out", "w") as log:
                rc = subprocess.call([sys.executable, "-I", "-B", str(HERE / "run.py"), "--guest-port", str(args.guest_port),
                                      "--missions", str(one), "--runs", str(args.runs), "--reports", str(out / f),
                                      "--build", args.build] + rest, stdout=log, stderr=subprocess.STDOUT, cwd=HERE)
            if rc not in (0, 1):
                notes[f] = f"run.py ended {rc}: {f}.out"
    total = page(out, files, args.build, notes, controls=bool(args.controls))
    print(f"page: {out / 'table.md'}; " + ", ".join(f"{total[c]} {c}" for c in total))
    if total.get("controls not red"):
        return 2   # the stand itself: its verdicts are not to be read
    return 1 if total["red"] or total["unsteady"] else 0


if __name__ == "__main__":
    sys.exit(main())
