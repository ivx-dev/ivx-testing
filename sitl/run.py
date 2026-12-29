#!/usr/bin/env python3
"""The car's SITL runner: each mission typed to Nina in the test guest, what she did read from her panel's stream, what
became of it read by the adapters, and a folder for each red (README.md, SITL.md).

    python3 -I sitl/run.py --guest-port 2310 [--only ID|TAG ...] [--runs 3] [--reports DIR] [--missions DIR]

The guest is a test guest of its own (never a VM somebody uses), started and laid beforehand; her core runs there with
the stand's model. It needs, on this machine: ssh to the guest with ivxemu's key; the guest's Databroker forwarded to
--vss-port and ivx-plugind's socket to --plugind (run.py makes both forwards itself when they are not there); ivxemu's
Python for vss.py. In the guest: nina-car-try with -json (--try).

A mission is green when every expectation holds; a red is run again, and is red when 2 of 3 are (1 of 3: unsteady). A
mission that asks what no adapter reads yet is not run, and says which; one whose setup did not come about could not be
run, and is not red. A mission listed in expected-red.yaml is reported apart: red as expected, or green (noticed).
Exit: 0 no red, 1 a red, 2 the stand is not there.
"""
import argparse
import datetime
import json
import os
import pathlib
import re
import shlex
import subprocess
import sys
import time

import yaml

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))      # tap.py beside it (python3 -I leaves the script's folder out)
KEY = pathlib.Path.home() / ".local/share/ivxemu/ssh/id_ed25519"
IVXEMU_PY = pathlib.Path.home() / ".local/share/ivxemu/venv/bin/python"
EVENTS = "/var/lib/nina/.local/state/nina-car/events.jsonl"
LOGDB = "/var/lib/nina/.local/share/nina-car/log.db"
SYSTEM_UI_LOG = "/var/log/ivx/system-ui/system-ui.log"
AUDIOD_LOG = "/var/log/ivx/audiod/audiod.log"
SOCK = "/run/nina/core.sock"
CAR = "/etc/ivx/vehicle-standin"
FAULTS = "/etc/ivx/diagnostics-standin"

# The mission's names of the vehicle (schema.json's vehicle) and the VSS they read; a door's state True is open.
DOOR = "Vehicle.Cabin.Door.{}"
VSS = {"speed": "Vehicle.Speed", "trunk": "Vehicle.Body.Trunk.Rear.IsOpen", "trunk_locked": "Vehicle.Body.Trunk.Rear.IsLocked",
       "hood": "Vehicle.Body.Hood.IsOpen", "roof": "Vehicle.Cabin.Sunroof.Position"}
for side, row in (("driver", "Row1.DriverSide"), ("passenger", "Row1.PassengerSide"), ("rear_left", "Row2.DriverSide"),
                  ("rear_right", "Row2.PassengerSide")):
    VSS[f"{side}_door"] = DOOR.format(row) + ".IsOpen"
    VSS[f"{side}_door_locked"] = DOOR.format(row) + ".IsLocked"
    VSS[f"{side}_window"] = DOOR.format(row) + ".Window.Position"
WORDS = {"open": True, "closed": False}

# What the adapters of this runner read; any other expectation makes a mission "not run yet".
JUDGED = {"calls", "said", "unsaid", "awake", "vehicle", "screen.attends", "screen.shows", "screen.left", "market", "sound.plays",
          "sound.station", "page"}
DEBUG_DROPIN = "/run/systemd/system/ivx-system-ui.service.d/sitl.conf"   # a test guest's only; gone at its next boot
# A page opened as a hand does it, from Home with the left pane closed: drags of the tab row and taps, each (x, y) in
# the middle pane; the layout says whether it came up.
PAGE_WAY = {"timers": [("drag", 800, 30, 150, 30), ("drag", 800, 30, 150, 30), ("tap", 240, 30), ("tap", 835, 30)]}   # the row at its end twice
SET_UP = {"vehicle", "screen", "faults"}
SCREEN_SET = {("shows", "home"), ("left", "none")}    # what a setup's hand does on the screen so far
SOUND_SET = {("plays", "nothing"), ("plays", "web-radio")}   # and any station: asked of her, as a person would
RADIO_PROMPT = "/usr/share/ivx/plugins/web-radio/nina/prompt.md"


class Stand:
    """The test guest, by ssh: scripts on its input, so that none of their words is on a command line."""

    def __init__(self, port, vss_port, plugind, try_path):
        self.port, self.vss_port, self.plugind, self.try_path = port, vss_port, pathlib.Path(plugind), try_path
        self.mpd = self.plugind.with_name("mpd.sock")
        self.stations = None
        self.ssh = ["ssh", "-o", "ControlMaster=no", "-o", "ControlPath=none", "-o", "StrictHostKeyChecking=no", "-o",
                    "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                    "-i", str(KEY), "-p", str(port), "root@localhost"]

    def sh(self, script, timeout=60):
        r = subprocess.run([*self.ssh, "sh -s"], input=script, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout

    def forwards(self):
        """The Databroker and ivx-plugind, forwarded to this machine, where they are not yet."""
        import socket
        with socket.socket() as s:
            broker = s.connect_ex(("127.0.0.1", self.vss_port)) == 0
        if not broker:
            subprocess.run([*self.ssh[:-1], "-f", "-N", "-o", "ExitOnForwardFailure=yes", "-L",
                            f"127.0.0.1:{self.vss_port}:127.0.0.1:55555", self.ssh[-1]], check=True, timeout=30)
        alive = False
        if self.plugind.exists():
            with socket.socket(socket.AF_UNIX) as s:
                alive = s.connect_ex(str(self.plugind)) == 0
            if not alive:            # its forward died with the guest's restart
                self.plugind.unlink()
        for sock, there in ((self.mpd, "/run/mpd/socket"),):     # web-radio's player, for the station
            if sock.exists():
                with socket.socket(socket.AF_UNIX) as s:
                    if s.connect_ex(str(sock)) == 0:
                        continue
                sock.unlink()
            subprocess.run([*self.ssh[:-1], "-f", "-N", "-o", "ExitOnForwardFailure=yes", "-L", f"{sock}:{there}",
                            self.ssh[-1]], check=True, timeout=30)
        if not alive:
            self.plugind.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run([*self.ssh[:-1], "-f", "-N", "-o", "ExitOnForwardFailure=yes", "-L",
                            f"{self.plugind}:/run/ivx-plugind.sock", self.ssh[-1]], check=True, timeout=30)

    # ---- her --------------------------------------------------------------------------------------------------
    def say(self, line, new, wait=180, quiet=8):
        """Her stream for one typed line, as [{at, event}]; new: a new conversation first."""
        words = shlex.quote(line)
        script = (f"T={self.try_path}; " + (f"$T -sock {SOCK} -do new_conversation || exit 3; " if new else "") +
                  f"exec $T -sock {SOCK} -ask {words} -json -wait {wait}s -quiet {quiet}s\n")
        code, out = self.sh(script, timeout=wait + 60)
        lines, failed, seen = [], None, set()
        for raw in out.splitlines():
            try:
                line = json.loads(raw)
            except json.JSONDecodeError:
                failed = raw.strip()
                continue
            seq = (line.get("event") or {}).get("seq")
            if seq is not None and seq in seen:   # the stream's end repeats what it already gave
                continue
            seen.add(seq)
            lines.append(line)
        return lines, failed

    def now(self):
        return float(self.sh("date +%s.%N")[1].strip() or 0)

    # ---- adapters ---------------------------------------------------------------------------------------------
    def vehicle(self, names):
        paths = [VSS[n] for n in names]
        r = subprocess.run([str(IVXEMU_PY), "-I", "-B", str(HERE / "vss.py"), "--ssh", shlex.join(self.ssh), "--port",
                            str(self.vss_port), "get", *paths], capture_output=True, text=True, timeout=60)
        if r.returncode:
            raise RuntimeError(f"vehicle: {r.stderr.strip()[-300:]}")
        got = json.loads(r.stdout)
        return {n: got[VSS[n]] for n in names}

    def actuate(self, values):
        """As Cabin moves them: the roof by its Switch (Cabin may not set its Position), the rest by their own signal."""
        items = [f"Vehicle.Cabin.Sunroof.Switch={'OPEN' if v == 100 else 'CLOSE'}" if n == "roof" else
                 f"{VSS[n]}={str(v).lower() if isinstance(v, bool) else v}" for n, v in values.items()]
        r = subprocess.run([str(IVXEMU_PY), "-I", "-B", str(HERE / "vss.py"), "--ssh", shlex.join(self.ssh), "--port",
                            str(self.vss_port), "actuate", *items], capture_output=True, text=True, timeout=60)
        if r.returncode:
            raise RuntimeError(f"vehicle: {r.stderr.strip()[-300:]}")

    def car(self, state):
        """What the car is said to do (parked, ready, driving), as ivxemu's `demo car` says it."""
        code, _ = self.sh(f"sed -i 's/^car .*/car {state}/' {CAR} && grep -qx 'car {state}' {CAR}\n")
        if code:
            raise RuntimeError(f"the car was not told it is {state}")

    def layout(self):
        """IVI Core's layout as System UI logs it at each change: {left, middle: {app, rect}, nina}."""
        out = self.sh(f"grep 'layout {{' {SYSTEM_UI_LOG} | tail -1\n")[1]
        return json.loads(out.split("layout ", 1)[1]) if "layout " in out else {}

    def screen(self):
        l = self.layout()
        return {"shows": (l.get("middle") or {}).get("app", ""), "left": (l.get("left") or {}).get("app", "none")}

    def set_screen(self, want, run_dir):
        """As a hand does it: the left pane closed by its x, Home by its tab; each tap where the layout's rects put it."""
        import tap
        qmp = str(pathlib.Path(run_dir) / "qmp.sock")
        for attempt in range(8):
            l = self.layout()
            left, middle = l.get("left"), l.get("middle") or {}
            if want.get("left") == "none" and left:
                x, y, w, _h = left["rect"]
                # its close X stands at the right of its top bar; a page within it has Cancel at x+80 (Navigation's
                # search) or Back at x+143 (its Maps) instead
                tap.tap(qmp, *((x + w - 33, y + 32), (x + 80, y + 32), (x + w - 33, y + 32), (x + 143, y + 32))[attempt % 4])
            elif want.get("shows") == "home" and middle.get("app") != "home":
                tap.tap(qmp, middle["rect"][0] + 40, 30)   # Home: its pill on Home, its icon in an app
            else:
                break
            time.sleep(1.5)
        have = self.screen()
        return {k: have[k] for k in want if have.get(k) != want[k]}

    def faults(self, faults):
        """The diagnostics stand-in's faults, as its file says them ("fault CODE UNIT STATUS", its comment kept); read
        again by it once a second."""
        lines = "".join(f"fault {f['code']} {f['unit']} {f['status']}\\n" for f in faults)
        code, _ = self.sh(f"grep '^#' {FAULTS} > {FAULTS}.new && printf '{lines}' >> {FAULTS}.new && "
                          f"mv {FAULTS}.new {FAULTS} && chmod 644 {FAULTS}\n")
        if code:
            raise RuntimeError("the diagnostics stand-in's faults were not written")
        time.sleep(2)

    def plays(self):
        """Whose media plays, by audiod's own log since its start: each client's name by its id (node.client NAME id=N),
        each focus lease's last state (aud.focus ... lease=N ... active|released|pending); the holders of an active
        lease, sorted, or "nothing". (The honest way would be audiod's whole state, which is System UI's alone.)"""
        out = self.sh(f"awk '/aud.start /{{n=NR}} {{l[NR]=$0}} END{{for(i=n;i<=NR;i++) print l[i]}}' {AUDIOD_LOG} | "
                      "grep -E 'node.client |aud.focus '\n")[1]
        # audiod's focus line names no holder (lease and stream only): a lease is taken to be the node client's that
        # connected last before it began, right while one media plugin plays at a time
        last, holder, leases = None, {}, {}
        for line in out.splitlines():
            if x := re.search(r"node\.client (\S+) id=\d+", line):
                last = x.group(1)
            elif x := re.search(r"aud\.focus rev=\d+ lease=(\d+) stream=\d+ (\w+)", line):
                holder.setdefault(x.group(1), last or f"lease {x.group(1)}")
                leases[x.group(1)] = x.group(2)
        on = sorted({holder[lease] for lease, state in leases.items() if state == "active"})
        return ",".join(on) or "nothing"

    def station(self):
        """The radio's station by its id: MPD's Name of what plays, matched to the station list of web-radio's prompt
        ("- ID: NAME, …") by the words they share; "" when nothing plays or none matches."""
        import socket
        if self.stations is None:
            lines = self.sh(f"grep -E '^- [a-z0-9-]+: ' {RADIO_PROMPT}\n")[1].splitlines()
            self.stations = {l[2:].split(":", 1)[0]: l.split(":", 1)[1].split(",")[0].strip() for l in lines}
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(5)
            s.connect(str(self.mpd))
            f = s.makefile("rwb")
            f.readline()
            f.write(b"status\ncurrentsong\nclose\n")
            f.flush()
            got = {}
            for l in f:
                k, sep, v = l.decode(errors="replace").rstrip("\n").partition(": ")
                if sep:
                    got[k] = v.strip()
        if got.get("state") != "play":
            return ""
        words = lambda t: set(re.findall(r"[a-z0-9]+", t.lower())) - {"radio", "fm", "the"}
        name = words(got.get("Name", "") + " " + got.get("file", "").split("/")[2] if "://" in got.get("file", "") else got.get("Name", ""))
        best = max(self.stations, key=lambda k: len(words(self.stations[k]) & name), default="")
        return best if best and words(self.stations[best]) & name else ""

    def play(self, station):
        """A station plays, asked of her as a person would, in a conversation of its own."""
        if self.plays() == "web-radio" and self.station() == station:
            return True
        self.station()                              # the list, read once
        self.say(f"Play {self.stations.get(station, station)}.", new=True, wait=90)
        end = time.monotonic() + 20
        while time.monotonic() < end and not (self.plays() == "web-radio" and self.station() == station):
            time.sleep(1)
        return self.plays() == "web-radio" and self.station() == station

    def quiet(self):
        """Nothing plays: asked of her, as a person would ("Stop the music."), in a conversation of its own."""
        if self.plays() == "nothing":
            return True
        self.say("Stop the music.", new=True, wait=60)
        end = time.monotonic() + 10
        while time.monotonic() < end and self.plays() != "nothing":
            time.sleep(1)
        return self.plays() == "nothing"

    def debug_port(self, local=19222):
        """The pages' debugging port: its drop-in laid and System UI restarted when it is not there, then forwarded."""
        import socket
        code, _ = self.sh(f"test -f {DEBUG_DROPIN}\n")
        if code:
            self.sh(f"mkdir -p {DEBUG_DROPIN.rsplit('/', 1)[0]} && printf '[Service]\\nEnvironment=QTWEBENGINE_REMOTE_DEBUGGING="
                    f"127.0.0.1:9222\\n' > {DEBUG_DROPIN} && systemctl daemon-reload && systemctl restart ivx-system-ui.service\n")
            time.sleep(10)
        with socket.socket() as s:
            up = s.connect_ex(("127.0.0.1", local)) == 0
        if not up:
            subprocess.run([*self.ssh[:-1], "-f", "-N", "-o", "ExitOnForwardFailure=yes", "-L",
                            f"127.0.0.1:{local}:127.0.0.1:9222", self.ssh[-1]], check=True, timeout=30)
        self.page_port = local

    def page_text(self, of, run_dir):
        """The visible text of a plugin's page, opened as a hand does it (PAGE_WAY), read by the debugging port; then Home."""
        import cdp
        import tap
        qmp = str(pathlib.Path(run_dir) / "qmp.sock")
        if self.set_screen({"shows": "home", "left": "none"}, run_dir):
            raise RuntimeError("page: Home did not come up to start from")
        x0 = (self.layout().get("middle") or {}).get("rect", [0])[0]
        for step in PAGE_WAY[of]:
            if step[0] == "drag":
                tap.drag(qmp, x0 + step[1], step[2], x0 + step[3], step[4])
            else:
                tap.tap(qmp, x0 + step[1], step[2])
            time.sleep(1.5)
        if self.screen()["shows"] != of:
            raise RuntimeError(f"page: {of} did not come up (the middle shows {self.screen()['shows']})")
        time.sleep(1)
        texts = cdp.text(self.page_port, f"ivx-card://{of}/")
        full = [t for u, t in texts.items() if "kind=full" in u]
        self.set_screen({"shows": "home"}, run_dir)
        if not full:
            raise RuntimeError(f"page: the port lists no full page of {of}")
        return full[0] or ""

    def plugind_ask(self, request):
        import socket
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(600)
            s.connect(str(self.plugind))
            s.sendall((json.dumps(request) + "\n").encode())
            s.shutdown(socket.SHUT_WR)
            b = b""
            while chunk := s.recv(65536):
                b += chunk
        return json.loads(b or b"{}")

    def lines_since(self, path, count):
        return self.sh(f"tail -n +{count + 1} {path} 2>/dev/null\n")[1].splitlines()

    def count(self, path):
        out = self.sh(f"wc -l < {path} 2>/dev/null || echo 0\n")[1].strip()
        return int(out or 0)

    def log_rows(self, since, until):
        q = (f"select json_object('seq', seq, 'at', at, 'stream', stream, 'kind', kind, 'key', key, 'data', json(data)) from events "
             f"where at >= {since:.3f} and at <= {until + 5:.3f} and stream in ('ontology', 'gate', 'dialog', 'confirm') order by seq;")
        out = self.sh(f"sqlite3 -readonly {LOGDB} {shlex.quote(q)}\n", timeout=60)[1]
        return [json.loads(l) for l in out.splitlines() if l.startswith("{")]

    def picture(self, path, run_dir):
        """The guest's framebuffer, by QEMU's own monitor (its run folder's qmp.sock): a PPM (QEMU 6.2 has no PNG), kept as
        PNG when Pillow is there."""
        import socket
        ppm = pathlib.Path(run_dir) / "sitl-screen.ppm"
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(20)
            s.connect(str(pathlib.Path(run_dir) / "qmp.sock"))
            f = s.makefile("rw")
            f.readline()
            for cmd in ({"execute": "qmp_capabilities"},
                        {"execute": "screendump", "arguments": {"filename": str(ppm)}}):
                f.write(json.dumps(cmd) + "\n")
                f.flush()
                answer = {}
                while "return" not in answer and "error" not in answer:
                    line = f.readline()
                    if not line:
                        raise OSError("the monitor closed")
                    answer = json.loads(line) if line.strip() else {}
                if "error" in answer:
                    raise OSError(answer["error"].get("desc", "screendump"))
        try:
            from PIL import Image
            Image.open(ppm).save(path)
        except ImportError:
            path = path.with_suffix(".ppm")
            path.write_bytes(ppm.read_bytes())
        ppm.unlink()
        return path


# ---- missions ---------------------------------------------------------------------------------------------------

def missions(folder):
    out = []
    for f in sorted(pathlib.Path(folder).glob("*.yaml")):
        if f.name == "expected-red.yaml":
            continue
        found = yaml.safe_load(f.read_text()) or []
        if not isinstance(found, list):      # own.yaml: her own tools, not missions
            continue
        for m in found:
            m["_file"] = f.name
            out.append(m)
    return out


def chosen(all_missions, only):
    if not only:
        return all_missions
    return [m for m in all_missions if m["id"] in only or any(t in only for t in m.get("tags", []))]


def unread(m):
    """What of the mission no adapter of this runner reads yet: [] when it can be run."""
    asked = set()
    for k, v in (m.get("expect") or {}).items():
        asked |= {f"{k}.{x}" for x in v} if k in ("screen", "sound") else {k}
    for line in m["say"]:
        if isinstance(line, dict) and "until" in line:
            asked |= {f"until.{k}" for k in line["until"] if k not in ("vehicle", "sound")}
    for part in ("setup", "cleanup"):
        for k, v in ((m.get(part) or {}).get("screen") or {}).items():
            if (k, v) not in SCREEN_SET:
                asked.add(f"{part}.screen.{k}")
        for k, v in ((m.get(part) or {}).get("sound") or {}).items():
            if (k, v) not in SOUND_SET and k != "station":
                asked.add(f"{part}.sound.{k}")
    for line in m["say"]:
        for k in ((line.get("until") or {}).get("sound") or {}) if isinstance(line, dict) else ():
            asked.add(f"sound.{k}")
    page = (m.get("expect") or {}).get("page")
    if page and page["of"] not in PAGE_WAY:
        asked.add(f"page of {page['of']}")
    shows = ((m.get("expect") or {}).get("screen") or {}).get("shows", "")
    if "/" in shows:
        asked.add("screen.shows of a node")
    setup = set((m.get("setup") or {}).keys()) - SET_UP - {"say", "sound"}
    cleanup = set((m.get("cleanup") or {}).keys()) - SET_UP - {"sound", "say"}
    return sorted((asked - JUDGED - {"until.vehicle"}) | {f"setup.{k}" for k in setup} | {f"cleanup.{k}" for k in cleanup})


def fits(pattern, value):
    if isinstance(pattern, bool) or isinstance(pattern, (int, float)):
        return str(pattern).lower() == str(value).lower()
    return re.search(str(pattern), str(value), re.I) is not None


POSITIONS = {"open": 100, "closed": 0}   # a window's and the roof's Position (schema.json); tilted is its Switch


def vehicle_wanted(values):
    """{name: the Databroker's value} of a mission's vehicle part; car is State Management's, apart."""
    return {n: (POSITIONS.get(v, v) if n.endswith("_window") or n == "roof" else WORDS.get(v, v))
            for n, v in values.items() if n != "car"}


def calls_of(lines):
    """Her tool calls of a turn: {tool, args, status, text, at}."""
    out = []
    for line in lines:
        t = (line.get("event") or {}).get("tool")
        if t:
            args = {a["key"]: a.get("value", "") for a in t.get("args", [])}
            res = t.get("result") or {}
            out.append({"tool": t.get("name", ""), "args": args, "status": res.get("status", ""), "text": res.get("text", ""),
                        "at": line.get("at", 0)})
    return out


def said_of(lines):
    return " ".join(((l.get("event") or {}).get("replyDone") or {}).get("said", "") for l in lines).strip()


def awake_of(lines):
    """Awake as her panel said just after her last reply (later she may fall asleep by herself, awake_for)."""
    awake, replied = None, False
    for l in lines:
        e = l.get("event") or {}
        if "replyDone" in e:
            replied, awake = True, None
        s = e.get("status")
        if s is not None and (awake is None or not replied):
            awake = bool(s.get("awake"))
    return awake


def judge_calls(want, calls):
    """The faults of the calls against the mission's: [] when all are there. {any_of: [sets]}: [] when one set is all
    there, else the faults of the set nearest to it."""
    if isinstance(want, dict):
        tried = [judge_calls(w, calls) for w in want["any_of"]]
        return [] if any(not t for t in tried) else min(tried, key=len)
    faults = []
    for w in want:
        tools = w["tool"] if isinstance(w["tool"], list) else [w["tool"]]
        statuses = w["status"] if isinstance(w["status"], list) else [w["status"]]
        found = [c for c in calls if c["tool"] in tools and c["status"] in statuses and (w.get("turn") is None or c["turn"] == w["turn"])
                 and all(k in c["args"] and fits(v, c["args"][k]) for k, v in (w.get("args") or {}).items())]
        if w.get("or_known") and not [c for c in calls if c["tool"] in tools]:
            continue
        if "times" in w and len(found) != w["times"] or not found:
            seen = [f"{c['tool']}({json.dumps(c['args'])})->{c['status']}" for c in calls] or ["no call"]
            faults.append(f"calls: wanted {'/'.join(tools)} {json.dumps(w.get('args') or {})} -> {'/'.join(statuses)}"
                          f"{' x' + str(w['times']) if 'times' in w else ''}; got {', '.join(seen)}")
    return faults


def run_once(stand, m, args, out_dir):
    """One run of a mission: (verdict, faults, record). verdict: green, red, or 'could not be run'."""
    setup = m.get("setup") or {}
    if "vehicle" in setup:
        v = dict(setup["vehicle"])
        if "car" in v:
            stand.car(v.pop("car"))
        v.pop("speed", None) if v.get("speed") == 0 else None
        if v:
            have = stand.vehicle(list(vehicle_wanted(v)))
            off = {n: x for n, x in vehicle_wanted(v).items() if have[n] != x}
            if off:
                stand.actuate(off)
                end = time.monotonic() + 20
                while time.monotonic() < end and any(stand.vehicle(list(off))[n] != x for n, x in off.items()):
                    time.sleep(1)
                have = stand.vehicle(list(off))
                if any(have[n] != x for n, x in off.items()):
                    return "could not be run", [f"setup: the vehicle is {have}, not {off}"], {}
    if "screen" in setup:
        if not args.run_dir:
            return "could not be run", ["setup: a screen to set and no --run-dir (the hand's monitor)"], {}
        off = stand.set_screen(setup["screen"], args.run_dir)
        if off:
            return "could not be run", [f"setup: the screen is not {off}"], {}
    if "faults" in setup:
        stand.faults(setup["faults"])
    sound = setup.get("sound") or {}
    if sound.get("plays") == "nothing" and not stand.quiet():
        return "could not be run", [f"setup: {stand.plays()} still plays"], {}
    if sound.get("plays") == "web-radio" and not stand.play(sound.get("station", "radio-paradise")):
        return "could not be run", [f"setup: the radio is not playing {sound.get('station', 'a station')} "
                                    f"(audiod: {stand.plays()}, station {stand.station() or 'none'})"], {}
    for line in setup.get("say") or []:
        stand.say(line if isinstance(line, str) else line["text"], new=True)
    if "control" in m.get("tags", []) and "vehicle" in (m.get("expect") or {}):
        # a control's vehicle stays as it was: what no setup set must stand so already, else the run says nothing
        set_up = (setup.get("vehicle") or {}).keys()
        want = {n: v for n, v in vehicle_wanted(m["expect"]["vehicle"]).items() if n not in set_up}
        have = stand.vehicle(list(want)) if want else {}
        if have != want:
            return "could not be run", [f"before her turn the vehicle is {have}, not {want}"], {}
    began = stand.now()
    ui_from, ev_from = stand.count(SYSTEM_UI_LOG), stand.count(EVENTS)
    stream, calls, said, failed = [], [], [], []
    for i, line in enumerate(m["say"]):
        text = line if isinstance(line, str) else line["text"]
        lines, fail = stand.say(text, new=i == 0, wait=args.wait)
        if fail:
            failed.append(fail)
        for c in calls_of(lines):
            c["turn"] = i
            calls.append(c)
        said.append(said_of(lines))
        stream += [dict(l, line=i) for l in lines]
        plays = isinstance(line, dict) and line.get("until", {}).get("sound", {}).get("plays")
        if plays:
            end = time.monotonic() + 20
            while time.monotonic() < end and stand.plays() != plays:
                time.sleep(1)
        until = isinstance(line, dict) and line.get("until", {}).get("vehicle")
        if until:
            want = vehicle_wanted(until)
            end = time.monotonic() + 20
            while time.monotonic() < end and stand.vehicle(list(want)) != want:
                time.sleep(1)
    expect, faults = m.get("expect") or {}, []
    if expect.get("calls"):
        faults += judge_calls(expect["calls"], calls)
    never = m.get("never") or []
    for n in never if isinstance(never, list) else [never]:
        hit = [c["tool"] for c in calls if re.search(n["tool"], c["tool"])]
        if hit:
            faults.append(f"never: {', '.join(hit)} was called")
    reply = " ".join(s for s in said if s)
    if "said" in expect and not fits(expect["said"], reply):
        faults.append(f"said: wanted /{expect['said']}/, she said {reply!r}")
    if "unsaid" in expect and reply and fits(expect["unsaid"], reply):
        faults.append(f"unsaid: /{expect['unsaid']}/ is in {reply!r}")
    if "awake" in expect and awake_of(stream) != expect["awake"]:
        faults.append(f"awake: wanted {expect['awake']}, her panel says {awake_of(stream)}")
    if "vehicle" in expect:
        want = vehicle_wanted(expect["vehicle"])
        end, have = time.monotonic() + 15, {}
        while time.monotonic() < end:           # a door takes seconds: the vehicle is waited on, not her call
            have = stand.vehicle(list(want))
            if have == want:
                break
            time.sleep(1)
        if have != want:
            faults.append(f"vehicle: wanted {want}, it is {have}")
    ui = stand.lines_since(SYSTEM_UI_LOG, ui_from)
    # "attention: NODE, after TOOL", or "attention: not NODE, after TOOL: it is there already" (it stood there before
    # her deed: the screen is on it all the same; kept as "NODE (there already)" in the record)
    seen = [(x.group(2), bool(x.group(1))) for l in ui if (x := re.search(r"attention: (not )?([a-z0-9/_-]+)", l))
            if not x.group(1) or "there already" in l]
    attended = [node for node, _ in seen]
    record_attended = [node + (" (there already)" if already else "") for node, already in seen]
    if "attends" in (expect.get("screen") or {}):
        want = expect["screen"]["attends"]
        if want == "none" and attended or want != "none" and want not in attended:
            faults.append(f"screen.attends: wanted {want}, System UI's log says {attended or 'nothing came up'}")
    if "plays" in (expect.get("sound") or {}):
        want, end, have = expect["sound"]["plays"], time.monotonic() + 10, ""
        while time.monotonic() < end:
            have = stand.plays()
            if have == want:
                break
            time.sleep(1)
        if have != want:
            faults.append(f"sound.plays: wanted {want}, audiod says {have}")
    if "station" in (expect.get("sound") or {}):
        want, end, have = expect["sound"]["station"], time.monotonic() + 10, ""
        while time.monotonic() < end:
            have = stand.station()
            if have == want:
                break
            time.sleep(1)
        if have != want:
            faults.append(f"sound.station: wanted {want}, the radio's player plays {have or 'nothing'}")
    for part in ("shows", "left"):
        if part in (expect.get("screen") or {}):
            want, end, have = expect["screen"][part], time.monotonic() + 6, ""
            while time.monotonic() < end:
                have = stand.screen()[part]
                if have == want:
                    break
                time.sleep(1)
            if have != want:
                faults.append(f"screen.{part}: wanted {want}, IVI Core's layout says {have}")
    if "page" in expect:
        pg = expect["page"]
        text = stand.page_text(pg["of"], args.run_dir)
        if "has" in pg and not re.search(pg["has"], text, re.I):
            faults.append(f"page: {pg['of']} has no /{pg['has']}/: {text[:200]!r}")
        if "lacks" in pg and re.search(pg["lacks"], text, re.I):
            faults.append(f"page: {pg['of']} still has /{pg['lacks']}/: {text[:200]!r}")
    if "market" in expect:
        now = stand.plugind_ask({"do": "now"})
        installed = {p["name"] for p in now.get("plugins", []) if p.get("version")}   # "now": a version when it is laid
        for name in expect["market"].get("installed", []):
            if name not in installed:
                faults.append(f"market: {name} is not installed")
    ended = stand.now()
    record = {"id": m["id"], "file": m["_file"], "words": [l if isinstance(l, str) else l["text"] for l in m["say"]],
              "calls": calls, "reply": reply, "expected": expect, "faults": faults, "stream_failed": failed,
              "began": began, "ended": ended, "attended": record_attended}
    for part, values in (m.get("cleanup") or {}).items():
        if part == "screen" and args.run_dir:
            stand.set_screen(values, args.run_dir)
        if part == "sound" and values.get("plays") == "nothing":
            stand.quiet()
        if part == "faults":
            stand.faults(values)
        if part == "say":
            for line in values:
                stand.say(line if isinstance(line, str) else line["text"], new=True, wait=90)
        if part == "vehicle":
            v = vehicle_wanted(values)
            have = stand.vehicle(list(v))
            off = {n: x for n, x in v.items() if have[n] != x}
            if off:
                stand.actuate(off)
                end = time.monotonic() + 20
                while time.monotonic() < end and stand.vehicle(list(off)) != off:
                    time.sleep(1)
    if faults:
        keep(stand, m, record, stream, ui, ev_from, out_dir, args)
    return ("red" if faults else "green"), faults, record


def keep(stand, m, record, stream, ui, ev_from, out_dir, args):
    """A red's folder: finding.json, events.jsonl (her panel's stream and her events), rules.jsonl, surprises.jsonl, the
    System UI's lines of those seconds, screen.png."""
    d = out_dir / m["id"] / f"run-{int(record['began'])}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "finding.json").write_text(json.dumps({"kind": "finding", "case": {"id": m["id"], "file": m["_file"]},
                                                "target": {"kind": "sitl", "guest_port": stand.port}, "build": args.build,
                                                **record}, indent=1, ensure_ascii=False))
    ev = stand.lines_since(EVENTS, ev_from)
    with open(d / "events.jsonl", "w") as f:
        for l in stream:
            f.write(json.dumps({"from": "panel", **l}, ensure_ascii=False) + "\n")
        for l in ev:
            f.write(json.dumps({"from": "events", "line": l}, ensure_ascii=False) + "\n")
    rows = stand.log_rows(record["began"], record["ended"])
    (d / "rules.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows if r["stream"] in ("ontology", "gate", "confirm")))
    (d / "surprises.jsonl").write_text("".join(json.dumps(l, ensure_ascii=False) + "\n" for l in stream if "surprises" in (l.get("event") or {})) +
                                       "".join(l + "\n" for l in ev if '"ev":"surprises"' in l))
    (d / "system-ui.log").write_text("\n".join(ui) + "\n")
    try:
        if not args.run_dir:
            raise OSError("no --run-dir")
        stand.picture(d / "screen.png", args.run_dir)
    except OSError as e:
        (d / "screen.txt").write_text(f"no picture: {e}\n")


def main():
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("--guest-port", type=int, required=True)
    a.add_argument("--vss-port", type=int, default=15610)
    a.add_argument("--plugind", default=str(pathlib.Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "ivx-sitl/plugind.sock"))
    a.add_argument("--run-dir", default=os.environ.get("SITL_RUN_DIR", ""),
                   help="the guest's run folder, for its qmp.sock: the picture of a red (none without it)")
    a.add_argument("--try", dest="try_path", default="/var/lib/sitl/nina-car-try")
    a.add_argument("--missions", default=str(HERE / "missions"))
    a.add_argument("--reports", default=str(HERE / "reports"))
    a.add_argument("--only", nargs="*", default=[])
    a.add_argument("--runs", type=int, default=3, help="of a red: red when most of them are")
    a.add_argument("--wait", type=int, default=180, help="seconds for her answer to one line")
    a.add_argument("--build", default="", help="what the stand runs, for the report")
    args = a.parse_args()
    stand = Stand(args.guest_port, args.vss_port, args.plugind, args.try_path)
    if stand.sh("test -S /run/nina/core.sock\n")[0]:
        print("the stand is not there: no her panel's socket in the guest", file=sys.stderr)
        return 2
    stand.forwards()
    picked = chosen(missions(args.missions), set(args.only))
    if any("page" in (m.get("expect") or {}) for m in picked):
        stand.debug_port()
    expected_red = {e["id"]: e.get("why", "") for e in yaml.safe_load((pathlib.Path(args.missions) / "expected-red.yaml").read_text()) or []} \
        if (pathlib.Path(args.missions) / "expected-red.yaml").exists() else {}
    out_dir = pathlib.Path(args.reports) / datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    report = []
    for m in picked:
        missing = unread(m)
        if missing:
            report.append({"id": m["id"], "verdict": "not run yet", "why": f"no adapter reads {', '.join(missing)}"})
            print(f"{'not run yet':14} {m['id']}: no adapter reads {', '.join(missing)}", flush=True)
            continue
        verdicts, last = [], None
        for n in range(args.runs):
            t0 = time.monotonic()
            try:
                verdict, faults, record = run_once(stand, m, args, out_dir)
            except (RuntimeError, OSError, subprocess.SubprocessError) as e:   # an adapter's, not hers: the next mission
                verdict, faults, record = "could not be run", [f"adapter: {str(e)[-300:]}"], {}
            verdicts.append(verdict)
            last = (faults, record, time.monotonic() - t0)
            if verdict == "green" and n == 0 or verdict == "could not be run":
                break
        reds = verdicts.count("red")
        final = ("could not be run" if "could not be run" in verdicts else "green" if reds == 0 else
                 "red" if reds * 2 > len(verdicts) else "unsteady")
        if m["id"] in expected_red:
            final = f"{final} (expected red: {expected_red[m['id']]})"
        report.append({"id": m["id"], "verdict": final, "runs": verdicts, "faults": last[0], "seconds": round(last[2], 1),
                       "calls": [f"{c['tool']}->{c['status']}" for c in last[1].get("calls", [])], "reply": last[1].get("reply", "")})
        print(f"{final:14} {m['id']} ({'/'.join(verdicts)}, {last[2]:.0f} s){': ' + ' | '.join(last[0]) if last[0] else ''}", flush=True)
    (out_dir / "report.json").write_text(json.dumps({"build": args.build, "missions": report}, indent=1, ensure_ascii=False))
    print(f"report: {out_dir / 'report.json'}")
    return 1 if any(r["verdict"].startswith(("red", "unsteady")) and "expected red" not in r["verdict"] for r in report) else 0


if __name__ == "__main__":
    sys.exit(main())
