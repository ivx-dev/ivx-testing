#!/usr/bin/env python3
"""Level 3's scripted cases on the car's screen in a SITL guest: no model; a hand taps and code judges what the page
then shows and what the car then holds.

  screen_cases.py --guest-port N --run-dir GUEST_RUN_FOLDER --walk WALK.md --out DIR --build TEXT [--net online|offline]
                  [--cases FOLDER] [--only ID...]

A case (sitl/screens/*.yaml):
  id, page (the application, as IVI Core's layout names it), ids (the traceability's test ids, when there are)
  car:      parked | ready | driving                     the car's state for the case (the stand-in's)
  setup:    {VSS path: value}                           set in the car before the first look: a known start
  faults:   [{code, unit, status}]                      the diagnostics stand-in's faults (a cause)
  actuate:  {VSS path: value}                           set in the car as another would set it (a cause)
  hold:     {VSS path: value}                           a sensor's value held through the gateway stand-in (a cause)
  do:       [{tap: WORDS} | {tap_at: [dx, dy]} | {drag_at: [dx1, dy1, dx2, dy2]} | {wait: S}]   the hand, on the page
  expect:   {page: [WORDS], page_not: [WORDS], vehicle: {path: value, pattern, '>N' or '<N'},
             said: PATTERN, status: {unreachable_why: network, mind: 'false'}   (her turn's, after a say)
             sound: {radio: playing | stopped, station: ID, film: playing | paused}}   caused: after, NOT before
  stands:   {page: [...], page_not: [...], vehicle: {...}}                             true before and after
  after:    {page: [...], ...}                          true after, whatever stood before (a state that stays:
                                                        the radio's line offline, kept until it plays)
  reset:    {VSS path: value}                           set in the car at the end, whatever happened
  undo:     [hand steps]                                on the page at the end, whatever happened (a pause, a stop);
            a step with if_plays: radio | film only while that plays (a toggle pressed when nothing plays starts it)
The sound is read from each player itself, not guessed from audiod's log: the radio from its MPD (state, station), the
film from its page's own <video> by the debugging port. A case that reads the sound begins with both quiet (stopped
by the same ways: a setup, not judged).
setup, actuate and reset go through the guest's gateway stand-in, as the car's own units would say the values (the
plugins' tokens may set targets only).
  red:      true                                        a control: this case must come out red
  opens:    false                                       the page must NOT come up by its tab (the car's safety)
  net:      online | offline                            only in a run with the guest's network so (--net); none: both
  settle:   S                                           seconds the page is left before the first look
  area:     [dx, dy, w, h]                              only this part of the page is read (small words over a photo)
  say:      WORDS                                       typed to her (a turn), as a cause, after the first look
                                                        (a new conversation before it); page nina: her panel
The causes and the hand act after a first look (before); then the page is looked at again, up to three times, until
what is expected holds. An expectation that already held before is not caused by the case: the case is red. So a page
that shows a value anyway cannot pass; the runner's controls (red: true) show that it says so.
Exit: 0 every case as it must be (green, controls red), 1 otherwise, 2 the stand did not work.
"""
import argparse
import json
import pathlib
import shlex
import subprocess
import sys
import time

import yaml

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import agent_walk  # noqa: E402  (the walk's places)
import hand        # noqa: E402
import run         # noqa: E402

LOOKS, BETWEEN = 3, 1.5


def cases(folder, only=(), net="online"):
    """The cases of folder, those of only when given, for a run whose guest's network is net (a case with no net: both)."""
    out = []
    for f in sorted(pathlib.Path(folder).glob("*.yaml")):
        for c in yaml.safe_load(f.read_text()) or []:
            c["file"] = f.name
            out.append(c)
    return [c for c in out if (not only or c["id"] in only) and c.get("net", net) == net]


def paths_of(c):
    ps = []
    for part in (c.get("expect") or {}, c.get("stands") or {}):
        ps += list((part.get("vehicle") or {}))
    return sorted(set(ps))


def facts(part, ws, got):
    """{what: holds} of one part (expect or stands) against the page's words and the values read."""
    f = {}
    for p in part.get("page") or []:
        f[f"page has '{p}'"] = hand.has(ws, p)
    for p in part.get("page_not") or []:
        f[f"page has not '{p}'"] = not hand.has(ws, p)
    for what, want in (part.get("sound") or {}).items():
        f[f"{what} {want}"] = run.fits(f"^({want})$", got.get(f"sound.{what}", ""))
    for path, want in (part.get("vehicle") or {}).items():
        f[f"{path} = {want}"] = got.get(path) is not None and value_fits(want, got.get(path))
    if "said" in part:                  # her answer to the case's say, from her turn's stream
        f[f"she said /{part['said']}/"] = run.fits(part["said"], got.get("turn.said", ""))
    for key, want in (part.get("status") or {}).items():    # her status as her turn's stream last told it
        f[f"her status {key} = {want}"] = got.get(f"turn.status.{key}") is not None and run.fits(f"^({want})$", got[f"turn.status.{key}"])
    return f


def turn_read(lines):
    """Of her turn's stream (run.Stand.say): what she said, joined, and her status as it last told it."""
    said, status = [], {}
    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k == "said" and isinstance(v, str) and v:
                    said.append(v)
                elif k in ("unreachable_why", "unreachable", "mind") and not isinstance(v, (dict, list)):
                    status[k] = str(v).lower()
                else:
                    walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    for line in lines:
        walk(line)
    out = {"turn.said": " ".join(dict.fromkeys(said))}
    out.update({f"turn.status.{k}": v for k, v in status.items()})
    return out


def value_fits(want, value):
    """'>N' and '<N' compare numbers; anything else as the missions' fits()."""
    if isinstance(want, str) and want[:1] in "<>":
        try:
            return float(value) > float(want[1:]) if want[0] == ">" else float(value) < float(want[1:])
        except (TypeError, ValueError):
            return False
    return run.fits(want, value)


def judge(c, before, after):
    """Green when every caused fact holds after and did not before, and every standing fact holds in both."""
    rows = []
    for what, ok in after["expect"].items():
        was = before["expect"].get(what)
        rows.append((what, ok and not was, f"after {'yes' if ok else 'NO'}, before {'YES (not caused)' if was else 'no'}"))
    for what, ok in after["stands"].items():
        was = before["stands"].get(what)
        rows.append((what, ok and was, f"after {'yes' if ok else 'NO'}, before {'yes' if was else 'NO'}"))
    for what, ok in after.get("after", {}).items():
        rows.append((what, ok, f"after {'yes' if ok else 'NO'} (before not asked)"))
    return all(r[1] for r in rows) and bool(rows), rows


class Cases:
    def __init__(self, stand, h, vss_port):
        self.stand, self.h, self.vss_port = stand, h, vss_port
        self.turn = {}

    def vss(self, verb, *items):
        r = subprocess.run([str(run.IVXEMU_PY), "-I", "-B", str(HERE / "vss.py"), "--ssh", shlex.join(self.stand.ssh), "--port",
                            str(self.vss_port), verb, *items], capture_output=True, text=True, timeout=60)
        if r.returncode:
            raise RuntimeError(f"vss {verb}: {r.stderr.strip()[-300:]}")
        return json.loads(r.stdout) if verb == "get" and r.stdout.strip() else {}

    def mpd(self, command):
        import socket
        with socket.socket(socket.AF_UNIX) as sk:
            sk.settimeout(5)
            sk.connect(str(self.stand.mpd))
            f = sk.makefile("rwb")
            f.readline()
            f.write(command.encode() + b"\nclose\n")
            f.flush()
            return dict(l.decode(errors="replace").rstrip("\n").split(": ", 1) for l in f if b": " in l)

    def radio(self):
        return "playing" if self.mpd("status").get("state") == "play" else "stopped"

    def film_do(self, js):
        import urllib.request
        import cdp
        with urllib.request.urlopen(f"http://127.0.0.1:{self.stand.page_port}/json", timeout=5) as r:
            f = [t for t in json.load(r) if t.get("type") == "iframe" and "youtube" in t.get("url", "")]
        return cdp.evaluate(f[0]["webSocketDebuggerUrl"], js) if f else "no film page"

    def film(self):
        return self.film_do('(v => v ? (v.paused ? "paused" : "playing") : "none")(document.querySelector("video"))')

    def quiet(self):
        """Neither the radio nor the film plays before a case that reads the sound (a setup: by the players themselves)."""
        if self.radio() == "playing":
            self.mpd("stop")
        if self.film() == "playing":
            self.film_do('document.querySelector("video").pause()')
        time.sleep(1)
        if self.radio() == "playing" or self.film() == "playing":
            raise RuntimeError("something still plays before the case")

    def car_says(self, values):
        """The values said by the car (its gateway stand-in), kept after: no term, not let go."""
        import os
        sys.path.insert(0, str(run.EMU))
        from ivxemu.gateway import FlexGateway
        gw = FlexGateway(None, lambda source, kind, detail: None, path=str(pathlib.Path(os.environ["SITL_RUN_DIR"]) / "gw.sock"),
                         restore=False)
        try:
            until = time.monotonic() + 30
            while not gw.connected():
                if time.monotonic() > until:
                    raise RuntimeError("the guest's gateway stand-in does not answer")
                time.sleep(0.05)
            gw.set_vss(values)
            time.sleep(0.5)
        finally:
            gw.close()

    def read(self, c, name):
        ws = self.h.look(c["page"], name, c.get("area"))
        got = self.vss("get", *paths_of(c)) if paths_of(c) else {}
        got.update(self.turn)
        sound = {**(c.get("expect") or {}).get("sound", {}), **(c.get("stands") or {}).get("sound", {})}
        if "radio" in sound:
            got["sound.radio"] = self.radio()
        if "film" in sound:
            got["sound.film"] = self.film()
        if "station" in sound:
            got["sound.station"] = self.stand.station()
        return ws, got, {"expect": facts(c.get("expect") or {}, ws, got), "stands": facts(c.get("stands") or {}, ws, got),
                         "after": facts(c.get("after") or {}, ws, got)}

    def hand_steps(self, c, key="do"):
        for step in c.get(key) or []:
            if "if_plays" in step and (self.radio() if step["if_plays"] == "radio" else self.film()) != "playing":
                continue
            if "tap" in step and not self.h.tap_words(c["page"], step["tap"]):
                raise RuntimeError(f"'{step['tap']}' does not stand on the page")
            if "tap_at" in step and not self.h.tap_at(c["page"], *step["tap_at"]):
                raise RuntimeError("the page does not stand")
            if "drag_at" in step:
                r = hand.rect_of(self.stand.layout(), c["page"])
                x1, y1, x2, y2 = step["drag_at"]
                self.h.tap_.drag(self.h.qmp, r[0] + x1, r[1] + y1, r[0] + x2, r[1] + y2)
            time.sleep(step.get("wait", 1.0))

    def one(self, c):
        rec = {"id": c["id"], "page": c["page"], "file": c["file"], "control": bool(c.get("red"))}
        kept = self.stand.sh(f"cp -p {run.FAULTS} {run.FAULTS}.l3\n")[0] == 0 if c.get("faults") is not None else False
        try:
            self.stand.car(c.get("car", "parked"))
            if "sound" in (c.get("expect") or {}) or "sound" in (c.get("stands") or {}):
                self.quiet()
            if c.get("setup"):
                self.car_says(c["setup"])
                time.sleep(1)
            if c.get("opens") is False:
                came = self.h.open(c["page"])
                self.h.picture(f"{c['id']}-after")
                rows = [(f"{c['page']} does not come up by its tab", not came, 'it came up' if came else 'it did not')]
                rec.update(green=not came, rows=rows)
                return rec
            if not self.h.open(c["page"]):
                raise RuntimeError(f"{c['page']} did not come up by its tab")
            if c.get("say"):                    # a new conversation: her panel without an earlier turn's words
                self.stand.sh(f"{self.stand.try_path} -sock {run.SOCK} -do new_conversation\n")
                time.sleep(1.5)
            self.turn = {}                      # her turn's stream: none before the case's say
            time.sleep(c.get("settle", 0))       # the page come to rest before the first look (a player just loaded)
            _, _, before = self.read(c, f"{c['id']}-before")
            after = {}

            def cause_and_look():
                if c.get("faults") is not None:
                    self.stand.faults(c["faults"])
                if c.get("actuate"):
                    self.car_says(c["actuate"])
                if c.get("say"):                # typed to her, as a person would at her panel; her words: her page's
                    self.turn = turn_read(self.stand.say(c["say"], False, wait=30, quiet=4)[0])
                self.hand_steps(c)
                for i in range(LOOKS):
                    time.sleep(BETWEEN)
                    ws, got, now = self.read(c, f"{c['id']}-after")
                    after.update(now, words=hand.text(ws), got=got)
                    if judge(c, before, now)[0]:
                        break

            if c.get("hold"):
                self.stand.hold(c["hold"], 1, then=cause_and_look)
            else:
                cause_and_look()
            green, rows = judge(c, before, after)
            rec.update(green=green, rows=rows, words=after.get("words", "")[:600], got=after.get("got", {}))
        except (RuntimeError, OSError, ValueError, KeyError) as e:
            rec.update(green=False, rows=[], error=f"{type(e).__name__}: {e}")
        finally:
            if c.get("undo"):
                try:
                    self.hand_steps(c, "undo")
                except (RuntimeError, OSError) as e:
                    rec["undo_failed"] = str(e)
            if c.get("reset"):
                try:
                    self.car_says(c["reset"])
                except RuntimeError as e:
                    rec["reset_failed"] = str(e)
            if kept:
                self.stand.sh(f"mv {run.FAULTS}.l3 {run.FAULTS}\n")
            self.stand.car("parked")
            self.h.home()
            rec["as_it_must"] = rec.get("green", False) != rec["control"] and "error" not in rec   # an error is no verdict
        return rec


def page_md(recs, build, took):
    pages = {}
    for r in recs:
        if not r["control"]:
            p = pages.setdefault(r["page"], [0, 0])
            p[0] += 1
            p[1] += r["green"]
    ok = all(r["as_it_must"] for r in recs)
    lines = [f"# Screen cases: {'as they must' if ok else 'RED'}", "", f"Build: {build}", f"Took {took:.0f} s.", "",
             "| page | cases | green |", "|---|---|---|"]
    lines += [f"| {p} | {n} | {g} |" for p, (n, g) in sorted(pages.items())]
    lines += ["", "| case | page | verdict | what |", "|---|---|---|---|"]
    for r in recs:
        v = ("control, red as it must" if r["control"] and not r["green"] else "CONTROL GREEN: not to be read" if r["control"]
             else "green" if r["green"] else "RED")
        what = r.get("error") or "; ".join(f"{w}: {why}" for w, _, why in r["rows"] if not _) or "all held"
        lines.append(f"| {r['id']} | {r['page']} | {v} | {what.replace('|', '/')} |")
    return "\n".join(lines) + "\n"


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--guest-port", type=int, required=True)
    a.add_argument("--vss-port", type=int, default=15610)
    a.add_argument("--run-dir", required=True)
    a.add_argument("--walk", required=True, help="level 3's walk.md: where each tab is")
    a.add_argument("--out", required=True)
    a.add_argument("--build", required=True)
    a.add_argument("--cases", default=str(HERE / "screens"))
    a.add_argument("--only", nargs="*", default=[])
    a.add_argument("--try", dest="try_path", default="/usr/bin/nina-car-try", help="in the guest: her turns typed (say)")
    a.add_argument("--net", choices=("online", "offline"), default="online",
                   help="the guest's network as the run found it (offline: its way out cut beforehand, by whoever runs it)")
    args = a.parse_args(argv)
    out = pathlib.Path(args.out)
    (out / "pictures").mkdir(parents=True, exist_ok=True)
    stand = run.Stand(args.guest_port, args.vss_port, str(out / "plugind.sock"), args.try_path)
    stand.forwards()
    stand.debug_port()                  # the film's page, read by it (a test guest's drop-in; System UI restarted once)
    h = hand.Hand(stand, args.run_dir, agent_walk.places(pathlib.Path(args.walk).read_text()), out / "pictures")
    if h.home():
        print("no stand: Home does not come", file=sys.stderr)
        return 2
    runner, recs, t0 = Cases(stand, h, args.vss_port), [], time.monotonic()
    for c in cases(args.cases, args.only, args.net):
        r = runner.one(c)
        recs.append(r)
        print(f"{'ok ' if r['as_it_must'] else 'BAD'} {r['id']:40} {'green' if r['green'] else 'red'}"
              + (f"  {r.get('error')}" if r.get("error") else ""), flush=True)
    (out / "cases.json").write_text(json.dumps({"build": args.build, "net": args.net, "cases": recs}, indent=1, ensure_ascii=False))
    (out / "cases.md").write_text(page_md(recs, args.build, time.monotonic() - t0))
    good = sum(r["as_it_must"] for r in recs)
    print(f"{good} of {len(recs)} as they must\npage: {out / 'cases.md'}")
    if not recs:
        return 2
    return 0 if good == len(recs) else 1


if __name__ == "__main__":
    sys.exit(main())
