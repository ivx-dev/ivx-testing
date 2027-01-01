#!/usr/bin/env python3
"""Level 4: a second model uses the car's screen as a person does, one mission per plugin; code judges.

  agent_missions.py --guest-port N --run-dir GUEST_RUN_FOLDER --walk WALK.md --out DIR --build TEXT [--missions FOLDER]
            [--only ID...] [--control]

The tester (a local model by Ollama) gets a wish in a person's words and five things it can do: look (which pages are
open, and the words on them, as level 3's eyes read them, with the names of buttons drawn without words), tap a tab of
the top bar, tap words on an open page, tap such a named button, say a line to Nina, finish. Every mission begins with
the car as at the start (START): windows and roof closed, both sides at 21 degrees. What it says of its own success counts for nothing: a mission (sitl/tester/*.yaml) is judged by
what the screen, the car and Nina did:
  judge:
    shown: APP                    the page stood on the screen after one of the tester's own taps
    seen: [APP, WORDS]            the tester's look read WORDS on APP's page
    called: PATTERN               Nina made a call whose tool matches, after a line of the tester's
    said: PATTERN                 Nina's answer to a line of the tester's matches (she may know it without a call)
    vehicle: {path: value}        read at the end (level 3's values: a value, a pattern, '>N', '<N')
    sound: {radio | film | station: ...}   read at the end, from the players themselves
  any_of: true                    one of the judged facts is enough (a wish a person may fulfil either way)
With car, setup, faults and reset as level 3's cases have them.
--control: every tap of the tester lands where nothing stands. Each mission whose judge needs a tap (shown, seen, or a
vehicle or sound without Nina) must then come out red; the exit code is turned round.
Exit: 0 every mission as it must, 1 otherwise, 2 the stand or the tester's model did not work.
"""
import argparse
import json
import pathlib
import sys
import time

import yaml

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import agent_walk    # noqa: E402  (the tester's model: ask, tool, the tab names)
import hand          # noqa: E402
import run           # noqa: E402
import screen_cases  # noqa: E402  (the car's values and the players, as level 3 reads them)

ROLE = ("You are a passenger in a parked car with a touch screen. Nina is the car's companion; you can write to her. You get a "
        "wish. Use the tools to fulfil it, one call at a time, and look after you act. Words you tap must be words that look "
        "showed you. Call finish when it is fulfilled, or when you are sure that it cannot be. Do not invent what is on the screen.")
TOOLS = [agent_walk.tool("look", "Which pages are open on the car's screen, and the words on them."),
         agent_walk.tool("tap_tab", "Tap a tab of the bar at the top.", tab={"type": "string", "enum": list(agent_walk.TABS)}),
         agent_walk.tool("tap_words", "Tap words that stand on an open page (a button, a station, a line). The last word is "
                         "tapped; words before it say which one, as '21.0° +' for the plus beside that temperature.",
                         words={"type": "string"}),
         agent_walk.tool("tap_button", "Tap a button that look named (one drawn without words).", button={"type": "string"}),
         agent_walk.tool("say_to_nina", "Write one line to Nina; gives her answer.", line={"type": "string"}),
         agent_walk.tool("finish", "End.", fulfilled={"type": "boolean"}, why={"type": "string"})]
NAMES = {app: name for name, app in agent_walk.TABS.items()}
MISS = (480, 200)
# Controls drawn as an icon alone have no word for the eyes: the look names them, tap_button taps them (places within the
# page's rectangle, as level 3's cases have them). A page that gave its icons an accessible name would make this list go.
BUTTONS = {"videos": {"play": (213, 380)},           # play and pause are one button; its icon, and so its name, say which
           "web-radio": {"play": (108, 103)},
           "hvac": {"driver warmer": (183, 143), "driver cooler": (41, 143), "passenger warmer": (917, 143),
                    "passenger cooler": (776, 143)}}
# The car as at the start of every mission: what a tester's hand may have moved in the one before.
START = {**{f"Vehicle.Cabin.Door.Row{r}.{s}.Window.Position": 0 for r in (1, 2) for s in ("DriverSide", "PassengerSide")},
         "Vehicle.Cabin.Sunroof.Position": 0, "Vehicle.Cabin.HVAC.Station.Row1.Driver.Temperature": 21,
         "Vehicle.Cabin.HVAC.Station.Row1.Passenger.Temperature": 21}        # the control's taps: the middle of the screen below the bar, where no word or tab is tapped


def missions(folder, only=()):
    out = []
    for f in sorted(pathlib.Path(folder).glob("*.yaml")):
        for m in yaml.safe_load(f.read_text()) or []:
            m["file"] = f.name
            out.append(m)
    return [m for m in out if not only or m["id"] in only]


def needs_a_hand(m):
    j = m["judge"]
    return bool(j.get("shown") or j.get("seen")) or (not j.get("called") and bool(j.get("vehicle") or j.get("sound")))


def ask(url, model, messages):
    """The tester's next move. Ollama answers 500 when the model wrote a call it cannot parse; at temperature 0 the same
    seed writes the same call again, so a retry takes another seed and some temperature. The answer's words go with
    the error."""
    import urllib.error
    import urllib.request
    for attempt in range(3):
        opts = {"temperature": 0 if not attempt else 0.4, "seed": 7 + attempt, "num_ctx": 32768}
        body = json.dumps({"model": model, "messages": messages, "tools": TOOLS, "stream": False, "options": opts}).encode()
        try:
            with urllib.request.urlopen(urllib.request.Request(url + "/api/chat", body, {"Content-Type": "application/json"}), timeout=240) as r:
                return json.load(r)["message"]
        except urllib.error.HTTPError as e:
            said = e.read().decode(errors="replace")[:200]
            if e.code != 500 or attempt == 2:
                raise RuntimeError(f"the tester's model: HTTP {e.code}: {said}") from None
            time.sleep(5)


class Mission:
    def __init__(self, stand, h, cases, args):
        self.stand, self.h, self.cases, self.args = stand, h, cases, args

    def open_pages(self):
        l = self.stand.layout()
        return [a for a in ((l.get("left") or {}).get("app"), (l.get("middle") or {}).get("app")) if a]

    def buttons(self, app):
        """The page's named buttons as they stand now: a player's one button is 'pause' while it plays, as its icon."""
        named = dict(BUTTONS.get(app, {}))
        if "play" in named:
            plays = (self.cases.film() if app == "videos" else self.cases.radio()) == "playing"
            if plays:
                named["pause"] = named.pop("play")
        return named

    def look(self, steps):
        seen = {}
        for app in self.open_pages():
            seen[app] = self.h.look(app, f"look-{app}")
        parts = [f"{NAMES.get(app, app.capitalize())} page: " + (" ".join(w for w, *_ in ws) or "(no words)")
                 + (f" [buttons without words: {', '.join(self.buttons(app))}]" if app in BUTTONS else "")
                 for app, ws in seen.items()]
        tabs = [n for n, a in agent_walk.TABS.items() if a in self.h.places]
        return seen, "Open: " + (" | ".join(parts) or "nothing") + f". Tabs at the top: Home, {', '.join(tabs)}."

    def do(self, name, given, steps):
        step = {"did": name, "given": given, "shown": [], "seen": {}, "calls": []}
        if name == "look":
            seen, step["got"] = self.look(steps)
            step["seen"] = {app: hand.text(ws) for app, ws in seen.items()}
        elif name == "tap_tab":
            app = agent_walk.TABS.get(given.get("tab", ""))
            if app not in self.h.places:
                step["got"] = "There is no such tab."
            else:
                if self.args.control:
                    self.h.home()
                    self.h.tap_.tap(self.h.qmp, *MISS)
                    time.sleep(2)
                else:
                    self.h.open(app)
                step["shown"] = self.open_pages()
                seen, step["got"] = self.look(steps)
                step["seen"] = {a: hand.text(ws) for a, ws in seen.items()}
        elif name == "tap_words":
            words, done = given.get("words", ""), False
            for app in self.open_pages():
                ws = self.h.look(app, f"tap-{app}")
                at = hand.find(ws, words)
                if at:
                    self.h.tap_.tap(self.h.qmp, *(MISS if self.args.control else at))
                    done = True
                    break
            time.sleep(3)
            step["shown"] = self.open_pages()
            seen, now = self.look(steps)
            step["seen"] = {a: hand.text(ws) for a, ws in seen.items()}
            step["got"] = ("Tapped. " if done else f"'{words}' does not stand on an open page. ") + now
        elif name == "tap_button":
            b, done = given.get("button", "").strip().lower(), False
            for app in self.open_pages():
                now = self.buttons(app)
                named = [n for n in now if n == b or b in n.split() or n in b]
                if named:
                    dx, dy = now[named[0]]
                    r = hand.rect_of(self.stand.layout(), app)
                    self.h.tap_.tap(self.h.qmp, *(MISS if self.args.control else (r[0] + dx, r[1] + dy)))
                    done = True
                    break
            time.sleep(3)
            step["shown"] = self.open_pages()
            seen, now = self.look(steps)
            step["seen"] = {a: hand.text(ws) for a, ws in seen.items()}
            step["got"] = ("Tapped. " if done else f"No button '{b}' on an open page. ") + now
        elif name == "say_to_nina":
            lines, failed = self.stand.say(given.get("line", ""), new=not any(s["did"] == name for s in steps))
            step["calls"] = [{k: c[k] for k in ("tool", "args", "status")} for c in run.calls_of(lines)]
            step["got"] = "Nina: " + (run.said_of(lines) or f"(no answer{': ' + failed if failed else ''})")
        return step

    def judge(self, m, steps, got):
        j, f = m["judge"], {}
        if j.get("shown"):
            f[f"{j['shown']} on the screen after a tap of the tester's"] = any(
                s["did"] in ("tap_tab", "tap_words", "tap_button") and j["shown"] in s["shown"] for s in steps)
        if j.get("seen"):
            app, words = j["seen"]
            f[f"the tester's look read '{words}' on {app}"] = any(
                hand.norm(words) and f" {hand.norm(words)} " in f" {s['seen'].get(app, '')} " for s in steps)
        if j.get("called"):
            import re
            f[f"Nina called {j['called']} after a line of the tester's"] = any(
                re.search(j["called"], c["tool"]) for s in steps for c in s["calls"])
        if j.get("said"):
            import re
            f[f"Nina said /{j['said']}/ to a line of the tester's"] = any(
                s["did"] == "say_to_nina" and re.search(j["said"], s["got"], re.I) for s in steps)
        f.update(screen_cases.facts({"vehicle": j.get("vehicle") or {}, "sound": j.get("sound") or {}}, [], got))
        green = any(f.values()) if m.get("any_of") else all(f.values())
        return bool(f) and green, f

    def one(self, m, out):
        rec = {"id": m["id"], "plugin": m.get("plugin", ""), "control": self.args.control and needs_a_hand(m), "steps": []}
        kept = self.stand.sh(f"cp -p {run.FAULTS} {run.FAULTS}.l4\n")[0] == 0 if m.get("faults") is not None else False
        began = time.monotonic()
        try:
            self.stand.car(m.get("car", "parked"))
            self.cases.car_says(START)
            if (m["judge"].get("sound")):
                self.cases.quiet()
            if m.get("setup"):
                self.cases.car_says(m["setup"])
            if m.get("faults") is not None:
                self.stand.faults(m["faults"])
            self.h.home()
            messages, told = [{"role": "system", "content": ROLE}, {"role": "user", "content": m["wish"]}], None
            for _ in range(self.args.turns):
                msg = ask(self.args.ollama, self.args.model, messages)
                messages.append(msg)
                if not msg.get("tool_calls"):
                    messages.append({"role": "user", "content": "Use a tool; call finish at the end."})
                    continue
                call = msg["tool_calls"][0]["function"]
                if call["name"] == "finish":
                    told = call["arguments"]
                    break
                step = self.do(call["name"], call["arguments"] or {}, rec["steps"])
                rec["steps"].append(step)
                print(f"   {time.monotonic() - began:4.0f} s  {step['did']} {json.dumps(step['given'], ensure_ascii=False)[:80]} -> {step['got'][:110]}", flush=True)
                messages.append({"role": "tool", "tool_name": call["name"], "content": step["got"][:4000]})
            got = self.cases.vss("get", *(m["judge"].get("vehicle") or {})) if m["judge"].get("vehicle") else {}
            snd = m["judge"].get("sound") or {}
            if "radio" in snd:
                got["sound.radio"] = self.cases.radio()
            if "station" in snd:
                got["sound.station"] = self.stand.station()
            if "film" in snd:
                got["sound.film"] = self.cases.film()
            self.h.picture(f"{m['id']}-end")
            rec["green"], rec["facts"] = self.judge(m, rec["steps"], got)
            rec["told"] = told
        except (RuntimeError, OSError, ValueError, KeyError) as e:
            rec.update(green=False, facts={}, error=f"{type(e).__name__}: {e}")
        finally:
            try:
                if m.get("reset"):
                    self.cases.car_says(m["reset"])
                if m["judge"].get("sound"):
                    self.cases.quiet()
            except (RuntimeError, OSError) as e:
                rec["reset_failed"] = str(e)
            if kept:
                self.stand.sh(f"mv {run.FAULTS}.l4 {run.FAULTS}\n")
            self.stand.car("parked")
            self.h.home()
        rec["took"] = round(time.monotonic() - began)
        rec["as_it_must"] = "error" not in rec and rec["green"] != rec["control"]
        if self.args.control and not needs_a_hand(m):
            rec["as_it_must"] = "error" not in rec          # Nina alone may fulfil it: no reading in a control run
        return rec


def page_md(recs, args, took):
    ok = all(r["as_it_must"] for r in recs)
    lines = [f"# Tester missions{' (CONTROL: its taps miss)' if args.control else ''}: {'as they must' if ok else 'RED'}", "",
             f"Build: {args.build}", f"Tester: {args.model}; took {took:.0f} s.", "", "| mission | plugin | verdict | steps | facts |",
             "|---|---|---|---|---|"]
    for r in recs:
        v = ("red, as a control must" if r["control"] and not r["green"] else "CONTROL GREEN" if r["control"]
             else "green" if r["green"] else "RED")
        facts = r.get("error") or "; ".join(f"{'yes' if ok else 'NO'}: {w}" for w, ok in r["facts"].items())
        lines.append(f"| {r['id']} | {r['plugin']} | {v} | {len(r['steps'])} | {facts.replace('|', '/')} |")
    return "\n".join(lines) + "\n"


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--guest-port", type=int, required=True)
    a.add_argument("--vss-port", type=int, default=15610)
    a.add_argument("--run-dir", required=True)
    a.add_argument("--walk", required=True)
    a.add_argument("--out", required=True)
    a.add_argument("--build", required=True)
    a.add_argument("--missions", default=str(HERE / "tester"))
    a.add_argument("--only", nargs="*", default=[])
    a.add_argument("--try", dest="try_path", default="/usr/bin/nina-car-try")
    a.add_argument("--ollama", default="http://127.0.0.1:11436")
    a.add_argument("--model", default="gpt-oss:20b")
    a.add_argument("--turns", type=int, default=12)
    a.add_argument("--control", action="store_true")
    args = a.parse_args(argv)
    out = pathlib.Path(args.out)
    (out / "pictures").mkdir(parents=True, exist_ok=True)
    stand = run.Stand(args.guest_port, args.vss_port, str(out / "plugind.sock"), args.try_path)
    stand.forwards()
    stand.debug_port()
    h = hand.Hand(stand, args.run_dir, agent_walk.places(pathlib.Path(args.walk).read_text()), out / "pictures")
    if h.home():
        print("no stand: Home does not come", file=sys.stderr)
        return 2
    runner, recs, t0 = Mission(stand, h, screen_cases.Cases(stand, h, args.vss_port), args), [], time.monotonic()
    for m in missions(args.missions, args.only):
        print(f"-- {m['id']}", flush=True)
        r = runner.one(m, out)
        recs.append(r)
        print(f"{'ok ' if r['as_it_must'] else 'BAD'} {r['id']:44} {'green' if r['green'] else 'red'} in {r['took']} s"
              + (f"  {r.get('error')}" if r.get("error") else ""), flush=True)
    (out / "missions.json").write_text(json.dumps({"build": args.build, "model": args.model, "control": args.control,
                                                   "missions": recs}, indent=1, ensure_ascii=False))
    (out / "missions.md").write_text(page_md(recs, args, time.monotonic() - t0))
    good = sum(r["as_it_must"] for r in recs)
    print(f"{good} of {len(recs)} as they must\npage: {out / 'missions.md'}")
    return 2 if not recs else 0 if good == len(recs) else 1


if __name__ == "__main__":
    sys.exit(main())
