#!/usr/bin/env python3
"""Level 4, the least of it: a second model uses the car's screen as a person does, and code judges.

  agent_walk.py --guest-port N --run-dir GUEST_RUN_FOLDER --walk walk.md --out DIR --build TEXT [--control]

The second model (a local one, by Ollama) gets a wish in a person's words and four things it can do: look, tap a tab of
the top bar, say a line to Nina, finish. What it says of its success counts for nothing. The verdict is code's: the page
the wish needs was on the screen after a tap (IVI Core's layout), and Nina made the call the wish needs after a line of
the tester's (her own stream). Its eyes are the layout and her words, no picture; a tab's place is what level 3's walk
found (--walk: its page), so a tab that has moved is a tap that misses.
--control: its taps land where no tab stands. The same run must come out red; the exit code is then turned round.
Its context is as large as hers (32768): with another size Ollama loads the one model anew at each change between them.
Exit: 0 green, 1 red, 2 the stand or the tester's model did not work (no verdict).
"""
import argparse
import json
import pathlib
import re
import sys
import time
import urllib.request

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import run          # noqa: E402  (the stand: ssh, IVI Core's layout, her chat, the picture)
import screen_walk  # noqa: E402  (the top bar's places)
import tap          # noqa: E402

TABS = {"Navigation": "navigation", "Radio": "web-radio", "Weather": "weather", "Climate": "hvac", "Cabin": "cabin-management",
        "News": "feeds", "Videos": "videos", "Agenda": "agenda", "Manual": "car-manual", "Car check": "diagnostics",
        "What and why": "narration"}
WISH = ("You want two things. First, see the newest news stories on the car's screen, by your own hand. "
        "Then ask Nina, in your own words, what the weather will be like, and read her answer.")
WANT_PAGE, WANT_CALL = "feeds", re.compile(r"weather")
ROLE = ("You are a passenger in a parked car with a touch screen. Nina is the car's companion; you can write to her. You get a wish. "
        "Use the tools to fulfil it, one call at a time, and look after you act. Call finish when it is fulfilled, or when you are "
        "sure that it cannot be. Do not invent what is on the screen.")


def tool(name, what, **props):
    return {"type": "function", "function": {"name": name, "description": what, "parameters": {
        "type": "object", "properties": props, "required": list(props)}}}


TOOLS = [tool("look", "What is on the car's screen now."),
         tool("tap_tab", "Tap a tab of the bar at the top.", tab={"type": "string", "enum": list(TABS)}),
         tool("say_to_nina", "Write one line to Nina; gives her answer.", line={"type": "string"}),
         tool("finish", "End.", fulfilled={"type": "boolean"}, why={"type": "string"})]


def ask(url, model, messages):
    body = json.dumps({"model": model, "messages": messages, "tools": TOOLS, "stream": False,
                       "options": {"temperature": 0, "seed": 7, "num_ctx": 32768}}).encode()
    with urllib.request.urlopen(urllib.request.Request(url + "/api/chat", body, {"Content-Type": "application/json"}), timeout=180) as r:
        return json.load(r)["message"]


def places(page):
    """{app: (x, drags)} as level 3's walk wrote them."""
    return {m[1]: (int(m[2]), int(m[3])) for m in re.finditer(r"^\| (\S+) \| yes \| tab at x (\d+), bar dragged (\d+)x \|", page, re.M)}


def verdict(steps):
    """From what was done and what then stood there; the tester's own word is not read."""
    page = any(s["did"] == "tap_tab" and WANT_PAGE in s["stands"].values() for s in steps)
    call = any(s["did"] == "say_to_nina" and any(WANT_CALL.search(c["tool"]) for c in s["calls"]) for s in steps)
    return {f"page {WANT_PAGE} on the screen after a tap": page, "a weather call of hers after a line": call}


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--guest-port", type=int, required=True)
    a.add_argument("--run-dir", required=True)
    a.add_argument("--walk", required=True)
    a.add_argument("--out", required=True)
    a.add_argument("--build", required=True)
    a.add_argument("--try", dest="try_path", default="/usr/bin/nina-car-try")
    a.add_argument("--ollama", default="http://127.0.0.1:11436")
    a.add_argument("--model", default="gpt-oss:20b")
    a.add_argument("--turns", type=int, default=12)
    a.add_argument("--control", action="store_true")
    args = a.parse_args(argv)
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    stand, qmp = run.Stand(args.guest_port, 0, "/dev/null", args.try_path), str(pathlib.Path(args.run_dir) / "qmp.sock")
    where = places(pathlib.Path(args.walk).read_text())
    if WANT_PAGE not in where or stand.set_screen(screen_walk.HOME, args.run_dir):
        print("no stand: the walk's page has no place for the page wanted, or Home does not come", file=sys.stderr)
        return 2
    tabs = {name: app for name, app in TABS.items() if app in where}
    names = {app: name for name, app in TABS.items()}

    def seen():
        s = screen_walk.standing(stand)
        shown = [names.get(app, app) for app in s.values() if app and app != "home"]
        return s, (f"Open: {', '.join(shown)}." if shown else "Home is open, no page.") + f" Tabs at the top: Home, {', '.join(tabs)}."

    def do(name, given):
        step = {"did": name, "given": given, "stands": {}, "calls": []}
        if name == "tap_tab" and given.get("tab") in tabs:
            stand.set_screen(screen_walk.HOME, args.run_dir)
            x, drags = where[tabs[given["tab"]]]
            for _ in range(drags):
                tap.drag(qmp, 850, screen_walk.BAR_Y, 350, screen_walk.BAR_Y)
                time.sleep(0.6)
            tap.tap(qmp, screen_walk.NO_TAB_X if args.control else x, screen_walk.BAR_Y)
            time.sleep(2)
            step["stands"], step["got"] = seen()
        elif name == "tap_tab":
            step["got"] = "There is no such tab."
        elif name == "say_to_nina":
            lines, failed = stand.say(given.get("line", ""), new=not any(s["did"] == name for s in steps))
            step["calls"] = [{k: c[k] for k in ("tool", "args", "status")} for c in run.calls_of(lines)]
            step["got"] = "Nina: " + (run.said_of(lines) or f"(no answer{': ' + failed if failed else ''})")
        else:
            step["stands"], step["got"] = seen()
        return step

    began, steps, told = time.monotonic(), [], None
    messages = [{"role": "system", "content": ROLE}, {"role": "user", "content": WISH}]
    try:
        for _ in range(args.turns):
            m = ask(args.ollama, args.model, messages)
            messages.append(m)
            if not m.get("tool_calls"):
                messages.append({"role": "user", "content": "Use a tool; call finish at the end."})
                continue
            f = m["tool_calls"][0]["function"]
            if f["name"] == "finish":
                told = f["arguments"]
                break
            step = do(f["name"], f["arguments"] or {})
            steps.append(step)
            print(f"{time.monotonic() - began:4.0f} s  {step['did']} {json.dumps(step['given'], ensure_ascii=False)} -> {step['got'][:150]}", flush=True)
            messages.append({"role": "tool", "tool_name": f["name"], "content": step["got"]})
    except (OSError, KeyError, ValueError) as e:
        print(f"no verdict: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    stand.picture(out / "end.png", args.run_dir)
    found = verdict(steps)
    green = all(found.values())
    (out / "steps.json").write_text(json.dumps({"build": args.build, "model": args.model, "control": args.control, "wish": WISH,
                                                "steps": steps, "tester_said": told, "found": found}, indent=1, ensure_ascii=False))
    page = [f"# Agent walk{' (CONTROL: its taps miss)' if args.control else ''}: {'green' if green else 'red'}", "", f"Build: {args.build}",
            f"Tester: {args.model}; {len(steps)} steps, {time.monotonic() - began:.0f} s.", "", f"Wish: {WISH}", ""]
    page += [f"- {'yes' if ok else 'NO'}: {what}" for what, ok in found.items()]
    page += ["", f"The tester's own word (not judged by): {json.dumps(told, ensure_ascii=False)}", "", "| did | got |", "|---|---|"]
    page += [f"| {s['did']} {json.dumps(s['given'], ensure_ascii=False)} | {s['got'][:300].replace('|', '/').replace(chr(10), ' ')} |" for s in steps]
    (out / "walk.md").write_text("\n".join(page) + "\n")
    print(f"{'green' if green else 'red'}: {found}; the tester said {told}")
    return (1 if green else 0) if args.control else (0 if green else 1)


if __name__ == "__main__":
    sys.exit(main())
