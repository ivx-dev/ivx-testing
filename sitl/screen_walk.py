#!/usr/bin/env python3
"""Level 3's walk over the car's screen in a SITL guest: every page opened by a hand, and what stands there checked.

  screen_walk.py --guest-port N --run-dir GUEST_RUN_FOLDER --out DIR --build TEXT

A hand taps along the top bar's tabs (the bar dragged aside for the ones beyond it), each time from Home with no left
pane; after each tap IVI Core's layout says which application stands left or in the middle, and a picture of the
screen is kept (DIR/PAGE.png). The pages wanted are the plugins whose views System UI loaded (its log's NodeLibrary
lines); every one must be reached: green, or red with the pages not reached.
Its control comes first: a tap where no tab stands (the clock) must leave Home with no left pane. If the layout then
names an application, the walk reads what is not there, and it ends with 2. One page, DIR/walk.md, names the build.
"""
import argparse
import os
import pathlib
import re
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run   # noqa: E402  (the stand: ssh, IVI Core's layout, the picture)
import tap   # noqa: E402

BAR_Y, STEP, FIRST, LAST = 30, 25, 40, 895   # the top bar's row and the taps along it (1280 x 400; Nina's panel right)
# Up to the clock (at 900), 25 px apart: with taps to 840, 50 apart, the Videos tab at 845-900 was never hit, and one drag flings
# the bar to its end, where that tab stands under the pinned Home (trial 8, 2 Jan 2027).
NO_TAB_X = 910                               # the clock: no tab stands there (the control)
HOME = {"left": "none", "shows": "home"}


def views(stand):
    """The plugins whose views System UI loaded."""
    out = stand.sh(f"grep -o 'plugins/[a-z0-9-]*/view' {run.SYSTEM_UI_LOG} | sort -u\n")[1]
    return sorted({m.group(1) for m in re.finditer(r"plugins/([a-z0-9-]+)/view", out)})


def standing(stand):
    l = stand.layout()
    return {p: (l.get(p) or {}).get("app") for p in ("left", "middle")}


def link_phone(stand, standins, folder):
    """The stand's phone up and linked, as run.py does for a phone mission; what came of it, in words. Without the
    stand-ins' folder (SITL_PHONE_STANDINS) it is not tried: before 2 Jan 2027 the walk asked for a link with no phone up
    and ended on it."""
    if not standins:
        return "not linked: no SITL_PHONE_STANDINS, so phone and android-auto cannot be reached"
    try:
        stand.phone_up(standins, folder)
        stand.phone_connected()
        return "the stand's phone linked first"
    except (RuntimeError, OSError, subprocess.SubprocessError) as e:
        return f"the stand's phone could not be linked ({str(e)[-120:]})"


def walk(stand, qmp, out, drags=4):
    """Each page reached: {app: (tab x, drags)}; a picture of each."""
    reached, quiet = {}, 0
    for d in range(drags + 1):
        new = 0
        for x in range(FIRST, LAST, STEP):
            stand.set_screen(HOME, str(qmp.parent))
            for _ in range(d):
                tap.drag(str(qmp), 850, BAR_Y, 350, BAR_Y)
                time.sleep(0.6)
            tap.tap(str(qmp), x, BAR_Y)
            time.sleep(2)
            for app in standing(stand).values():
                if app and app != "home" and app not in reached:
                    reached[app] = (x, d)
                    new += 1
                    stand.picture(out / f"{app}.png", str(qmp.parent))
        quiet = 0 if new else quiet + 1
        if quiet == 2:
            break
    stand.set_screen(HOME, str(qmp.parent))
    return reached


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--guest-port", type=int, required=True)
    a.add_argument("--run-dir", required=True, help="the guest's run folder (its qmp.sock)")
    a.add_argument("--out", required=True)
    a.add_argument("--build", required=True)
    args = a.parse_args(argv)
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stand = run.Stand(args.guest_port, 0, "/dev/null", "")
    qmp = pathlib.Path(args.run_dir) / "qmp.sock"
    wanted = views(stand)
    if not wanted:
        print("System UI loaded no view: the stand is not there", file=sys.stderr)
        return 2
    t0 = time.monotonic()
    linked = link_phone(stand, os.environ.get("SITL_PHONE_STANDINS", ""), pathlib.Path(args.run_dir) / "phone") \
        if {"phone", "android-auto"} & set(wanted) else ""   # their tabs stand only while a phone is linked
    stand.set_screen(HOME, args.run_dir)
    tap.tap(str(qmp), NO_TAB_X, BAR_Y)
    time.sleep(2)
    control = standing(stand)
    control_ok = control == {"left": None, "middle": "home"}   # nothing opened, as it must be
    reached = walk(stand, qmp, out)
    missing = [w for w in wanted if w not in reached]
    verdict = "red" if missing else "green"
    lines = [f"# Screen walk: {verdict}", "", f"Build: {args.build}", f"Took {time.monotonic() - t0:.0f} s." + (f" Phone: {linked}." if linked else ""),
             f"Control (a tap at x {NO_TAB_X}, where no tab stands): "
             + ("nothing opened, as it must." if control_ok else f"OPENED {control}: the walk is not to be read."), "",
             "| page | reached | by |", "|---|---|---|"]
    for w in wanted:
        x, d = reached.get(w, (None, None))
        lines.append(f"| {w} | {'yes' if w in reached else 'NO'} | " + (f"tab at x {x}, bar dragged {d}x |" if x else "– |"))
    lines += ["", "Reached, not a plugin's view: " + (", ".join(sorted(set(reached) - set(wanted))) or "none")]
    (out / "walk.md").write_text("\n".join(lines) + "\n")
    print(f"{verdict}: {len(wanted) - len(missing)} of {len(wanted)} pages reached"
          + (f"; not: {', '.join(missing)}" if missing else "") + f"\npage: {out / 'walk.md'}")
    if not control_ok:
        print(f"the control opened {control}: the walk's reading is not to be trusted", file=sys.stderr)
        return 2
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
