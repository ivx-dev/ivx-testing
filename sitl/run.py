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
import array
import base64
import datetime
import io
import json
import math
import os
import pathlib
import re
import shlex
import subprocess
import sys
import time
import wave

import yaml

HERE = pathlib.Path(__file__).resolve().parent
EMU = pathlib.Path(os.environ.get("SITL_EMU", str(pathlib.Path.home() / "repo/ivx/ivx/integration/emu")))   # ivx's integration/emu, for demo car gpx
sys.path.insert(0, str(HERE))      # tap.py beside it (python3 -I leaves the script's folder out)
import moves  # noqa: E402  (beside it: a deed judged on the recorded change)
KEY = pathlib.Path.home() / ".local/share/ivxemu/ssh/id_ed25519"
IVXEMU_PY = pathlib.Path.home() / ".local/share/ivxemu/venv/bin/python"
EVENTS = "/var/lib/nina/.local/state/nina-car/events.jsonl"
LOGDB = "/var/lib/nina/.local/share/nina-car/log.db"
SYSTEM_UI_LOG = "/var/log/ivx/system-ui/system-ui.log"
AUDIOD_LOG = "/var/log/ivx/audiod/audiod.log"
SOCK = "/run/nina/core.sock"
CAR = "/etc/ivx/vehicle-standin"
SETTLE = 5   # seconds for a signal to reach her world (her rules read the road each beat)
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
KILLABLE = {"ivx-audiod", "nina-car-core", "nina-car", "ivx-system-ui", "web_radio", "navigation", "supervisor"}   # what a mission may crash
JUDGED = {"running", "calls", "said", "unsaid", "awake", "vehicle", "screen.attends", "screen.shows", "screen.left", "market", "sound.plays",
          "sound.station", "page", "phone", "player", "route", "web", "dials"}
DEBUG_DROPIN = "/run/systemd/system/ivx-system-ui.service.d/sitl.conf"   # a test guest's only; gone at its next boot
# A page opened as a hand does it, from Home with the left pane closed: drags of the tab row and taps, each (x, y) in
# the middle pane; the layout says whether it came up.
PAGE_WAY = {"timers": [("drag", 800, 30, 150, 30), ("drag", 800, 30, 150, 30), ("tap", 240, 30), ("tap", 715, 30)]}   # the row at its end twice; Timers before Routines (2 Jan)
SET_UP = {"vehicle", "screen", "faults", "phone", "route", "map"}
SCREEN_SET = {("shows", "home"), ("left", "none")}    # what a setup's hand does on the screen so far
SOUND_SET = {("plays", "nothing"), ("plays", "web-radio"), ("plays", "videos")}   # and any station: asked of her, as a person would
RADIO_PROMPT = "/usr/share/ivx/plugins/web-radio/nina/prompt.md"


# VAL-IT22: the guest's own microphone for a test: a sink of the guest's whose monitor is a source, made the default one.
# What is put into it is made by code (silence or a tone), so no voice and no real microphone is in it, and nothing of it
# goes to a loudspeaker: the player is not let fall back to another sink.
MIC_WAV = "/run/sitl-mic.wav"
PW = ("export PIPEWIRE_RUNTIME_DIR=/run/pipewire; [ -S /run/pipewire/pipewire-0-manager ] && "
      "export PIPEWIRE_REMOTE=pipewire-0-manager; ")
MIC_ID = ("pw-cli ls Node | awk '/^[[:space:]]*id /{id=$2} /node.name = \"sitl_mic\"$/{sub(\",\",\"\",id); print id; exit}'")
SOUND_UNITS = {"pipewire": "pipewire.service", "wireplumber": "'wireplumber@*.service'"}   # the guest's are system units
RING_FROM = re.compile(r"\+1-555-01[0-9]{2}")   # made-up numbers only


# VAL-IT01: the dials' stand-in keeps each move for the milliseconds of this file (ivx-hmi dials/Hold.hh), once its unit
# names the file (a /run drop-in, gone at the guest's next boot). The System UI says of a move that came too late.
DIAL_HOLD = "/run/sitl-dials-hold"
DIAL_UNIT = "ivx-dials-standin.service"
DIAL_DROPIN = f"/run/systemd/system/{DIAL_UNIT}.d/sitl.conf"
LATE = re.compile(r"a move of a dial came \d+ ms late")


def mic_wav(kind, seconds=2, rate=16000):
    """A WAV of SECONDS: silence, or a 440 Hz tone at a fifth of full scale; 16 bit mono."""
    level = {"silence": 0.0, "tone": 0.2 * 32767}[kind]
    samples = array.array("h", (int(level * math.sin(2 * math.pi * 440 * n / rate)) for n in range(seconds * rate)))
    if sys.byteorder == "big":
        samples.byteswap()
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", ""))
        w.writeframes(samples.tobytes())
    return out.getvalue()


def reordered(vcards):
    """VAL-IT03: the phone's book with its options in another order: the people after the first card (the phone's own)
    reversed, and each one's numbers reversed. Names and numbers stay with each other."""
    cards = re.findall(r"BEGIN:VCARD.*?END:VCARD", vcards, re.S)

    def turned(card):
        lines = card.splitlines()
        at = [i for i, l in enumerate(lines) if l.startswith("TEL")]
        for i, line in zip(at, [lines[i] for i in reversed(at)]):
            lines[i] = line
        return "\n".join(lines)
    return "\n".join(map(turned, cards[:1] + cards[:0:-1])) + "\n"


def probe_js(page):
    """Run in a plugin's page: first whether that page itself has its bridge (else the probe is blind), then PAGE (the
    fixture) in a frame of no origin of ours, which may ask for the microphone, and what it says."""
    return ("""(async () => {
  const own = await fetch("/-/call", {method: "POST", body: JSON.stringify({operation: "sitl-probe", arguments: {}})})
    .then(() => "given", () => "refused")
  const frame = await new Promise(done => {
    const f = document.createElement("iframe")
    f.setAttribute("sandbox", "allow-scripts")
    f.setAttribute("allow", "microphone")
    addEventListener("message", e => { if (e.source === f.contentWindow && e.data && e.data.ivxProbe) { done(e.data.ivxProbe); f.remove() } })
    setTimeout(() => { done(null); f.remove() }, 15000)
    f.srcdoc = PAGE
    document.body.append(f)
  })
  return {own, frame}
})()""".replace("PAGE", json.dumps(page)))


def judge_web(want, got):
    """The faults of what the external page got against {bridge: refused, mic: refused}; no answer is no refusal."""
    if not got:
        return ["web: the probe page never said what it got"]
    ok = {"bridge": {"refused"}, "mic": {"refused", "absent"}}
    return [f"web: {k} wanted refused, the page got {got.get(k)!r} ({got})" for k in want if got.get(k) not in ok[k]]


class Stand:
    """The test guest, by ssh: scripts on its input, so that none of their words is on a command line."""

    def __init__(self, port, vss_port, plugind, try_path):
        self.port, self.vss_port, self.plugind, self.try_path = port, vss_port, pathlib.Path(plugind), try_path
        self.ours = []   # (path, from, to): what this runner set itself in the signals, in this mission's run
        self.mpd = self.plugind.with_name("mpd.sock")
        self.stations = None
        self.ssh = ["ssh", "-o", "ControlMaster=no", "-o", "ControlPath=none", "-o", "StrictHostKeyChecking=no", "-o",
                    "UserKnownHostsFile=/dev/null", "-o", "LogLevel=ERROR", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
                    "-i", str(KEY), "-p", str(port), "root@localhost"]

    def sh(self, script, timeout=60):
        try:
            r = subprocess.run([*self.ssh, "sh -s"], input=script, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:   # say which script: ssh's own arguments name none (trial 9, 2 Jan)
            raise RuntimeError(f"the guest did not finish in {timeout} s: {' '.join(script.split())[:80]}") from None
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
    def clock(self):
        """The guest's clock, "HH:MM", as her routines and reminders read it."""
        code, out = self.sh("date +%H:%M\n", timeout=30)
        if code or ":" not in out:
            raise RuntimeError("the guest's clock was not read")
        return out.strip()

    def kill(self, name):
        """A process of the guest killed at once (SIGKILL), as a crash: NAME one of KILLABLE, by its comm name. Who
        brings it back is the guest's own supervision; the mission's expect.running says by when."""
        if name not in KILLABLE:
            raise RuntimeError(f"kill: {name} is not one this runner may kill")
        code, out = self.sh(f"P=$(pidof {name}) || exit 3; kill -9 $P\n", timeout=30)
        if code:
            raise RuntimeError(f"kill: {name} does not run ({code})")

    def heard(self, seat):
        """Whose words the next ones are taken for (driver, passenger, rear, unknown), as ivxemu's `demo heard` says it:
        the audio service reads /etc/ivx/heard-from again at each question of her core; driver: the file goes."""
        script = "rm -f /etc/ivx/heard-from\n" if seat == "driver" else f"echo {shlex.quote(seat)} > /etc/ivx/heard-from\n"
        code, out = self.sh(script, timeout=30)
        if code:
            raise RuntimeError(f"heard {seat}: {out.strip()[-200:]}")

    def net(self, state):
        """The unit's way out: offline drops every packet that her user (nina) sends but for lo, nothing by address, so the
        stand's own link (ssh, the forwards) is never hit (revisor, 2 Jan 2027: the earlier drop of all that leaves cut the
        runner's ssh at times); a table of this runner's, in memory only. online takes the table away."""
        if state == "offline":
            script = ("nft add table inet sitl_offline; nft add chain inet sitl_offline out '{ type filter hook output priority 0; }'; "
                      "nft add rule inet sitl_offline out oif lo accept; nft add rule inet sitl_offline out meta skuid nina counter drop\n")
        else:
            script = "nft delete table inet sitl_offline 2>/dev/null; true\n"
        code, out = self.sh(script, timeout=30)
        if code:
            raise RuntimeError(f"net {state}: {out.strip()[-200:]}")
        self.net_off = state == "offline"

    MAPS = "/data/maps"   # the map disk's mount in the guest (the emulator's --maps)

    def map(self, state):
        """The navigation's map away (an empty folder laid over its mount) or back, and Navigation started again to read
        what is there: 'without the tool no guidance' (revisor, 2 Jan 2027). Nothing of the disk is changed."""
        cover = f"mountpoint -q {self.MAPS} && grep -q ' {self.MAPS} tmpfs ' /proc/mounts"
        script = (f"{cover} || mount -t tmpfs -o ro,size=1k sitl-no-map {self.MAPS}" if state == "away" else
                  f"while {cover}; do umount {self.MAPS} || exit 3; done")
        code, out = self.sh(script + "; kill -9 $(pidof navigation) 2>/dev/null; sleep 8; true\n", timeout=60)
        if code:
            raise RuntimeError(f"map {state}: {out.strip()[-200:]}")

    def net_back(self):
        """After any run: the way out given back if a step took it, however the run ended (trial 9, 2 Jan: IT33 ended on an
        ssh time-out while offline, and every later mission ran without her mind)."""
        if getattr(self, "net_off", False):
            for attempt in (1, 2, 3):   # the way out must come back, or every later run is without her mind
                try:
                    self.net("online")
                    return
                except RuntimeError:
                    if attempt == 3:
                        raise
                    time.sleep(10)

    def dial(self, hold_ms, turns):
        """Each later move of the dials is sent HOLD_MS after it is made; then TURNS ("right forward", "left press")
        made, by ivxemu's `demo dial` (the stand-in's keys)."""
        if not getattr(self, "dial_ready", False):
            d = DIAL_DROPIN.rsplit("/", 1)[0]
            code, out = self.sh(f"systemctl cat {DIAL_UNIT} >/dev/null || exit 3\n"
                                f"test -f {DIAL_DROPIN} && exit 0\nmkdir -p {d} && printf '[Service]\\n"
                                f"Environment=IVX_DIALS_STANDIN_HOLD={DIAL_HOLD}\\n' > {DIAL_DROPIN} && "
                                f"systemctl daemon-reload && systemctl restart {DIAL_UNIT} && sleep 3\n")
            if code:
                raise RuntimeError(f"dial: the stand-in's unit was not told of the hold ({code}) {out.strip()[-200:]}")
            self.dial_ready = True
        self.held = True
        code, out = self.sh(f"echo {int(hold_ms)} > {DIAL_HOLD} && chmod 644 {DIAL_HOLD}\n")
        if code:
            raise RuntimeError(f"dial: the hold was not written {out.strip()[-200:]}")
        for turn in turns:
            r = subprocess.run([str(EMU / "demo"), "dial", *turn.split()], cwd=EMU, env=self.demo_env(), capture_output=True,
                               text=True, timeout=60)
            if r.returncode:
                raise RuntimeError(f"dial {turn}: {r.stderr.strip()[-300:]}")

    def dial_off(self):
        """Moves go at once again."""
        self.held = False
        self.sh(f"rm -f {DIAL_HOLD}\n")

    def mic(self, kind):
        """The guest's test microphone (MIC_WAV's comment) carrying KIND (silence, tone) over and over, or off. Both units
        start again by themselves when PipeWire goes, as a device that stays plugged in."""
        stop = ("systemctl stop sitl-mic-play.service sitl-mic.service 2>/dev/null; "
                "systemctl reset-failed sitl-mic-play.service sitl-mic.service 2>/dev/null; ")
        if kind == "off":
            self.mic_on = False
            code, out = self.sh(stop + f"rm -f {MIC_WAV}; true\n")
        else:
            unit = ("systemd-run --quiet -p Restart=always -p RestartSec=1 -p StartLimitIntervalSec=0 "
                    "--setenv=PIPEWIRE_RUNTIME_DIR=/run/pipewire --unit=")
            wav = base64.encodebytes(mic_wav(kind)).decode()
            self.mic_on = True   # from here on there is something to take away
            code, out = self.sh(
                f"{stop}\nbase64 -d > {MIC_WAV} <<'EOF' || exit 3\n{wav}EOF\n"
                f"{unit}sitl-mic pw-loopback --capture-props='media.class=Audio/Sink node.name=sitl_mic_in' "
                "--playback-props='media.class=Audio/Source node.name=sitl_mic' || exit 3\n"
                f"{unit}sitl-mic-play sh -c 'pw-cli ls Node | grep -q sitl_mic_in || exit 1; exec pw-play --target sitl_mic_in "
                f"-P \"{{ node.dont-fallback = true node.dont-reconnect = true }}\" {MIC_WAV}' || exit 3\n")
        if code:
            raise RuntimeError(f"mic {kind}: {out.strip()[-200:]}")
        if kind != "off":
            self.mic_default()

    def mic_default(self):
        """The test microphone there (within 20 s) and the default source."""
        code, out = self.sh(f"{PW}for i in $(seq 40); do ID=$({MIC_ID}); [ -n \"$ID\" ] && break; sleep 0.5; done; "
                            "[ -n \"$ID\" ] || exit 4; wpctl set-default $ID\n")
        if code:
            raise RuntimeError(f"mic: the test microphone is not there or not the default ({code}) {out.strip()[-200:]}")

    def restart(self, what):
        """PipeWire or WirePlumber restarted in the guest; the test microphone, when on, there again after it."""
        code, out = self.sh(f"systemctl restart {SOUND_UNITS[what]}\n", timeout=90)
        if code:
            raise RuntimeError(f"restart {what}: {out.strip()[-200:]}")
        if getattr(self, "mic_on", False):
            self.mic_default()

    def release(self, paths):
        """The car's signals PATHS let go at the gateway's stand-in: no value comes any more (a sensor lost)."""
        sys.path.insert(0, str(EMU))
        from ivxemu.gateway import FlexGateway
        gw = FlexGateway(None, lambda source, kind, detail: None, path=str(pathlib.Path(os.environ["SITL_RUN_DIR"]) / "gw.sock"),
                         restore=False)
        try:
            until = time.monotonic() + 30
            while not gw.connected():
                if time.monotonic() > until:
                    raise RuntimeError("release: the guest's gateway stand-in does not answer")
                time.sleep(0.05)
            gw.release(list(paths))
        finally:
            gw.close()

    def running(self, names, within=60):
        """Which of NAMES do not run after WITHIN seconds: [] when all came back."""
        until, missing = time.monotonic() + within, list(names)
        while missing and time.monotonic() < until:
            missing = [n for n in missing if self.sh(f"pidof {n} >/dev/null\n", timeout=30)[0]]
            if missing:
                time.sleep(2)
        return missing

    def new_conversation(self):
        """A new conversation of hers, before a mission whose first step is the car's (a `do` step), not words."""
        code, _ = self.sh(f"{self.try_path} -sock {SOCK} -do new_conversation\n", timeout=60)
        if code:
            raise RuntimeError("her new conversation was refused")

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

    def on_her_own(self, step, turn, faults):
        """A step of `say` with no words: `do` (the car's state), then her own sentences for `listen` seconds, from
        her events (reply_done); `asks` and `asks_like` judged here. What she said, joined, as a turn's reply."""
        start = self.count(EVENTS)
        def car_moves():
            if "call" in step["do"]:
                self.phone_call(step["do"]["call"])
            if "dial" in step["do"]:
                self.dial(step["do"]["dial"]["hold_ms"], step["do"]["dial"]["turns"])
            if "mic" in step["do"]:
                self.mic(step["do"]["mic"])
            if "restart" in step["do"]:
                self.restart(step["do"]["restart"])
            if "web_probe" in step["do"]:
                self.web_probe(step["do"]["web_probe"], self.run_dir)
            if "ring" in step["do"]:
                self.ring(step["do"]["ring"]["from"])
            if "hang_up" in step["do"]:
                self.phone_hang_up()
            if "phone_link" in step["do"]:
                self.phone_link(step["do"]["phone_link"] == "up")
            if "heard" in step["do"]:
                self.heard(step["do"]["heard"])
            if "net" in step["do"]:
                self.net(step["do"]["net"])
            if "release" in step["do"]:
                self.release(step["do"]["release"])
            if "kill" in step["do"]:
                self.kill(step["do"]["kill"])
            if "faults" in step["do"] or "fault_source" in step["do"]:
                self.faults(step["do"].get("faults", []), nolink=step["do"].get("fault_source") == "nolink")
            if "car" in step["do"]:
                self.car(step["do"]["car"])
            if "drive" in step["do"]:
                self.drive(step["do"]["drive"])
        if "signals" in step["do"] or "place" in step["do"]:
            signals = dict(step["do"].get("signals") or {}, **(made_up_place() if step["do"].get("place") == "made-up" else {}))
            self.hold(signals, step["listen"], car_moves, lapse=step["do"].get("lapse", False))
        else:
            car_moves()
            time.sleep(step["listen"])
        hers = []
        for raw in self.lines_since(EVENTS, start):
            try:
                e = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if e.get("ev") == "reply_done" and (e.get("said") or "").strip():
                hers.append(e["said"].strip())
        if "asks" in step and len(hers) != step["asks"]:
            faults.append(f"turn {turn}: wanted {step['asks']} sentence(s) of hers by herself in {step['listen']} s, she said {len(hers)}: {hers!r}")
        if "hears" in step:
            have = self.hearer()
            if have != step["hears"]:
                faults.append(f"turn {turn}: wanted {step['hears']} to hear the microphone, audiod says {have}")
        if "asks_like" in step:
            faults += [f"turn {turn}: /{step['asks_like']}/ is not in {h!r}" for h in hers if not fits(step["asks_like"], h)]
        return " ".join(hers)

    def drive(self, name):
        """A made-up drive of SITL_PRIVATE played into the car's signals by ivxemu's player (demo car gpx), in the
        background; `demo car gpx stop` ends it (cleanup)."""
        private = pathlib.Path(os.environ["SITL_PRIVATE"])
        r = subprocess.run([str(EMU / "demo"), "car", "gpx", str(private / name)], cwd=EMU, env=self.demo_env(),
                           capture_output=True, text=True, timeout=60)
        if r.returncode:
            raise RuntimeError(f"drive: {r.stderr.strip()[-300:]}")

    def hold(self, values, seconds, then=lambda: None, lapse=False):
        """VSS PATH: value held in the car's signals for SECONDS (as the dashboard's moments: a sensor's value, not an
        actuation), through the guest's gateway stand-in; THEN (the car's state) once they had SETTLE seconds to reach
        her world. Set again every second from the first to the last (keeping): their term is 3 s, and neither the
        settle nor THEN may let them lapse (before 2 January 2027 they lapsed for 2 s and all of THEN). Afterwards what the car held before is set again; a path it held nothing for is let go, which on the
        guest keeps the last value: a mission says its calm values in a later step (seen 1 Jan 2027)."""
        sys.path.insert(0, str(EMU))
        from ivxemu.gateway import FlexGateway
        r = subprocess.run([str(IVXEMU_PY), "-I", "-B", str(HERE / "vss.py"), "--ssh", shlex.join(self.ssh), "--port",
                            str(self.vss_port), "get", *values], capture_output=True, text=True, timeout=60)
        if r.returncode:
            raise RuntimeError(f"signals: {r.stderr.strip()[-300:]}")
        before = json.loads(r.stdout)
        gw = FlexGateway(None, lambda source, kind, detail: None, path=str(pathlib.Path(os.environ["SITL_RUN_DIR"]) / "gw.sock"),
                         restore=False)
        try:
            until = time.monotonic() + 30
            while not gw.connected():
                if time.monotonic() > until:
                    raise RuntimeError("signals: the guest's gateway stand-in does not answer")
                time.sleep(0.05)
            began = time.time()
            with keeping(lambda: gw.set_vss(values, 3000)):
                time.sleep(SETTLE)
                then()
                time.sleep(seconds)
            back = {} if lapse else {p: v for p, v in before.items() if v is not None}   # lapse: nothing set again,
            if back:                                                                  # they run out by their term
                gw.set_vss(back)
            gone = [] if lapse else [p for p in values if before.get(p) is None]
            if gone:
                gw.release(gone)
            self.ours += [(p, began, time.time() + 3) for p in values]   # its own moves, not hers (moves.judge)
        finally:
            gw.close()

    def set_signals(self, values):
        """VSS PATH: value set once at the guest's gateway stand-in, with no term: a sensor's value that stays (the car's speed
        after a mission). The broker lets no client actuate a sensor (PERMISSION_DENIED, trial 8, 2 Jan 2027)."""
        sys.path.insert(0, str(EMU))
        from ivxemu.gateway import FlexGateway
        gw = FlexGateway(None, lambda source, kind, detail: None, path=str(pathlib.Path(os.environ["SITL_RUN_DIR"]) / "gw.sock"),
                         restore=False)
        try:
            until = time.monotonic() + 30
            while not gw.connected():
                if time.monotonic() > until:
                    raise RuntimeError("signals: the guest's gateway stand-in does not answer")
                time.sleep(0.05)
            gw.set_vss(values)
        finally:
            gw.close()

    def set_vehicle(self, wanted):
        """As a setup or a cleanup wants the car: the speed (a sensor) by the gateway, the rest by actuation as Cabin moves them."""
        wanted = dict(wanted)
        if "speed" in wanted:
            self.set_signals({VSS["speed"]: float(wanted.pop("speed"))})
        if wanted:
            self.actuate(wanted)

    def drive_stop(self):
        subprocess.run([str(EMU / "demo"), "car", "gpx", "stop"], cwd=EMU, env=self.demo_env(), capture_output=True, timeout=60)

    def demo_env(self):
        return dict(os.environ, IVXEMU_DEMO_RUN=os.environ["SITL_RUN_DIR"], IVXEMU_DEMO_PORT=str(self.port))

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
                x, y, w, h = left["rect"]
                # its close X stands at the right of its top bar; a page within it has Cancel at x+80 (Navigation's
                # search) or Back at x+143 (its Maps) instead; Videos, whose film fills the top, has its X at the
                # right of its bottom bar (x+w-21, y+h-21)
                spots = ((x + w - 33, y + 32), (x + w - 21, y + h - 21), (x + 80, y + 32), (x + 143, y + 32))
                tap.tap(qmp, *spots[attempt % len(spots)])
            elif want.get("shows") == "home" and middle.get("app") != "home":
                tap.tap(qmp, middle["rect"][0] + 40, 30)   # Home: its pill on Home, its icon in an app
            else:
                break
            time.sleep(1.5)
        have = self.screen()
        return {k: have[k] for k in want if have.get(k) != want[k]}

    def faults(self, faults, nolink=False):
        """The diagnostics stand-in's faults, as its file says them ("fault CODE UNIT STATUS", its comment kept); read
        again by it once a second. nolink: it reaches no unit (the plugin hears nothing), and the faults are not said."""
        lines = "nolink\\n" if nolink else "".join(f"fault {f['code']} {f['unit']} {f['status']}\\n" for f in faults)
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
        import urllib.request

        def answers(port):          # the far end too: a forward whose page port went (System UI restarted) still listens
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=5):
                    return True
            except OSError:
                return False
        for port in range(local, local + 8):
            if answers(port):
                break
            with socket.socket() as s:
                taken = s.connect_ex(("127.0.0.1", port)) == 0
            if taken:
                continue            # a dead forward of an earlier run holds it: the next port
            subprocess.run([*self.ssh[:-1], "-f", "-N", "-o", "ExitOnForwardFailure=yes", "-L",
                            f"127.0.0.1:{port}:127.0.0.1:9222", self.ssh[-1]], check=True, timeout=30)
            for _ in range(10):
                if answers(port):
                    break
                time.sleep(1)
            break
        else:
            raise RuntimeError("the pages' debugging port does not answer through any forward")
        if not answers(port):
            raise RuntimeError("the pages' debugging port does not answer")
        self.page_port = port

    def open_page(self, of, run_dir):
        """A plugin's page opened as a hand does it (PAGE_WAY)."""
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

    def page_text(self, of, run_dir):
        """The visible text of a plugin's page, opened as a hand does it, read by the debugging port; then Home."""
        import cdp
        self.open_page(of, run_dir)
        texts = cdp.text(self.page_port, f"ivx-card://{of}/")
        full = [t for u, t in texts.items() if "kind=full" in u]
        self.set_screen({"shows": "home"}, run_dir)
        if not full:
            raise RuntimeError(f"page: the port lists no full page of {of}")
        return full[0] or ""

    def web_probe(self, of, run_dir):
        """VAL-IT10: the fixture page, as content that is not ours, in a frame of plugin OF's page (put there by the
        debugging port: nothing of the product is changed); what it was given stays in self.probe."""
        import cdp
        if not run_dir:
            raise RuntimeError("web_probe: no --run-dir (the hand's monitor)")
        self.open_page(of, run_dir)
        pages = [p for p in cdp.pages(self.page_port) if p.get("url", "").startswith(f"ivx-card://{of}/") and "kind=full" in p["url"]]
        if not pages:
            raise RuntimeError(f"web_probe: the port lists no full page of {of}")
        ws = re.sub(r"//[^/]+", f"//127.0.0.1:{self.page_port}", pages[0]["webSocketDebuggerUrl"], count=1)
        got = cdp.evaluate(ws, probe_js((HERE / "fixtures" / "web-probe.html").read_text()), timeout=40, await_promise=True)
        self.set_screen({"shows": "home"}, run_dir)
        if not got or got.get("own") != "given":
            raise RuntimeError(f"web_probe: {of}'s own page does not reach its bridge, so a refusal would say nothing ({got})")
        self.probe = got.get("frame")

    # The phone's stand-in (busbridge.py): on this machine, its private bus reached by the guest's ivx-phone through an
    # ssh -R forward and a /run drop-in (gone at the guest's next boot).
    PHONE_GUEST_BUS = "/run/sitl-phone/bus"
    PHONE_DROPIN = "/run/systemd/system/ivx-phone.service.d/sitl.conf"

    def phone_up(self, standins, folder):
        """The stand-in, the bridge and the forward up, and ivx-phone on that bus; once per run of the runner."""
        if getattr(self, "phone_bus", None):
            return
        folder = pathlib.Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        bus, front = folder / "bus", folder / "front"
        self.phone_procs = []
        self.standins = pathlib.Path(standins)
        if not bus.exists():
            self.phone_procs.append(subprocess.Popen([sys.executable, "-I", str(pathlib.Path(standins) / "privbus.py"), str(folder)],
                                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            for _ in range(50):
                if bus.exists():
                    break
                time.sleep(0.1)
            self.phone_procs.append(subprocess.Popen([sys.executable, "-I", "standin.py", "--address", f"unix:path={bus}",
                                                      "--serve", "bluez,ofono,obex"], cwd=standins,
                                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        self.phone_procs.append(subprocess.Popen([sys.executable, "-I", str(HERE / "busbridge.py"), str(front), str(bus)],
                                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        time.sleep(3)
        self.phone_bus = f"unix:path={bus}"
        self.sh(f"mkdir -p -m 0755 {self.PHONE_GUEST_BUS.rsplit('/', 1)[0]}; rm -f {self.PHONE_GUEST_BUS}\n")
        subprocess.run([*self.ssh[:-1], "-f", "-N", "-o", "ExitOnForwardFailure=yes", "-o", "StreamLocalBindUnlink=yes", "-R",
                        f"{self.PHONE_GUEST_BUS}:{front}", self.ssh[-1]], check=True, timeout=30)
        self.sh(f"chmod 0666 {self.PHONE_GUEST_BUS}; mkdir -p {self.PHONE_DROPIN.rsplit('/', 1)[0]}; printf '[Service]\\n"
                f"Environment=DBUS_SYSTEM_BUS_ADDRESS=unix:path={self.PHONE_GUEST_BUS}\\n' > {self.PHONE_DROPIN}; "
                "systemctl daemon-reload; systemctl restart ivx-phone.service\n")
        time.sleep(5)

    def phone_do(self, daemon, case):
        """The stand-in's Do or Log (case None) on one daemon: its JSON answer."""
        method, sig = ("Log", []) if case is None else ("Do", ["s", json.dumps(case)])
        r = subprocess.run(["busctl", f"--address={self.phone_bus}", "--json=short", "call", daemon, "/org/ivx/test/Standin",
                            "org.ivx.test.Standin", method, *sig], capture_output=True, text=True, timeout=20)
        if r.returncode:
            raise RuntimeError(f"phone: the stand-in's {daemon} {method}: {r.stderr.strip()[:200]}")
        return json.loads(json.loads(r.stdout)["data"][0])

    def phone_connected(self, book="plain"):
        """The phone paired, connected and its modem up, once per run of the runner: the stand-in exports its device
        and modem once, and refuses a second export of the same object ("An object is already exported"). BOOK
        "reordered": its contacts in another order (reordered); another book than it had is fetched by a reconnect."""
        up, had = getattr(self, "phone_is_up", False), getattr(self, "phone_book", "plain")
        if book != had:
            text = (self.standins / "vcards" / "pb.vcf").read_text()
            self.phone_do("org.bluez.obex", {"book": {"book": "pb", "vcards": reordered(text) if book == "reordered" else text}})
            self.phone_book = book
        if up:
            if book != had:
                self.phone_link(False)
                time.sleep(2)
                self.phone_link(True)
                time.sleep(4)
            return
        for daemon, what in (("org.bluez", {"phone": {"paired": True, "connected": True, "trusted": True}}), ("org.ofono", {"modem": {}})):
            try:
                self.phone_do(daemon, what)
            except RuntimeError as e:   # a stand-in left up by an earlier runner exported it already: linked (trial 9, 2 Jan)
                if "already exported" not in str(e):
                    raise
        self.phone_is_up = True
        time.sleep(4)

    def phone_call(self, what):
        """A call at the phone's stand-in: it rings; the far side gives up (missed) or hangs up (ended); the car's side
        answers or declines, by the call's own object as the phone plugin would."""
        if what == "ring":
            self.phone_do("org.ofono", {"ring": {"number": "+1-555-0101"}})
        elif what in ("missed", "ended"):
            self.phone_do("org.ofono", {"far_hangup": {}})
        else:
            calls = self.phone_do("org.ofono", {"calls": {}}).get("calls") or {}
            if not calls:
                raise RuntimeError(f"phone: no call to {what}")
            r = subprocess.run(["busctl", f"--address={self.phone_bus}", "call", "org.ofono", list(calls)[-1], "org.ofono.VoiceCall",
                                "Answer" if what == "answer" else "Hangup"], capture_output=True, text=True, timeout=20)
            if r.returncode:
                raise RuntimeError(f"phone: {what}: {r.stderr.strip()[:200]}")

    def hearer(self):
        """Who has the microphone, by audiod's own log since its start: its last word of a route of Nina's. Only an
        ivx-audiod that decides about it (the package ivx-audio-capture) says any; without it nothing is judged."""
        if self.sh("tr '\\0' ' ' < /proc/$(pidof ivx-audiod)/cmdline | grep -q -e --audio-capture\n")[0]:
            raise RuntimeError("capture: ivx-audiod does not decide who hears (no package ivx-audio-capture in the guest)")
        last = self.sh(f"awk '/aud.start /{{n=NR}} {{l[NR]=$0}} END{{for(i=n;i<=NR;i++) print l[i]}}' {AUDIOD_LOG} | "
                       "grep -E 'capture\\.(granted|ended) nina ' | tail -n 1\n")[1]
        return "nina" if "capture.granted" in last else "nobody"

    def ring(self, number):
        """A call comes in from NUMBER (made-up ones only); the phone has to be connected (setup's phone)."""
        if not RING_FROM.fullmatch(number):
            raise RuntimeError("ring: only made-up numbers, +1-555-01xx")
        if not getattr(self, "phone_is_up", False):
            raise RuntimeError("ring: no phone is connected (setup: phone connected)")
        got = self.phone_do("org.ofono", {"ring": {"number": number}})
        if not got.get("path"):
            raise RuntimeError(f"ring: the stand-in made no call ({got})")

    def phone_link(self, up):
        """The phone goes out of range, or comes back (the stand-in's BlueZ)."""
        self.phone_do("org.bluez", {"connect": {"on": up}})

    def phone_dialled(self, since):
        """The numbers the stand-in's oFono was asked to dial, after its log's first `since` entries."""
        return [e["args"][0] for e in self.phone_do("org.ofono", None)[since:] if e.get("member") == "Dial" and e.get("args")]

    def phone_hang_up(self):
        for c in (self.phone_do("org.ofono", {"calls": {}}).get("calls") or []):
            self.phone_do("org.ofono", {"far_hangup": {"call": c if isinstance(c, str) else c.get("path")}})

    def phone_down(self):
        self.sh(f"rm -f {self.PHONE_DROPIN}; systemctl daemon-reload; systemctl restart ivx-phone.service; rm -f {self.PHONE_GUEST_BUS}\n")
        for p in getattr(self, "phone_procs", []):
            p.terminate()

    # The stand's player: the media focus held as the Videos page would hold it (user ivx-videos, part page, role Music),
    # by ivx-hmi's audiod test client (a copy with --renew) in a unit audiod counts as the plugin's,
    # nina-plugin@videos.service. Laid by hand in the SITL guest only (stand-player.sh, ivx-audiod-client), never in a
    # bundle. No sound is made: what is measured is the focus, which is what sound_stop ends.
    PLAYER_UNIT, PLAYER_OUT = "nina-plugin@videos.service", "/run/sitl-player.out"

    def player_hold(self, seconds=180):
        """True when the stand holds the media focus (Active, Granted) within 10 s."""
        self.player_down()
        self.sh(f"rm -f {self.PLAYER_OUT}; systemd-run --quiet --unit={self.PLAYER_UNIT} --uid=ivx-videos --gid=ivx-videos "
                f"-p StandardOutput=file:{self.PLAYER_OUT} /var/lib/sitl/stand-player.sh {int(seconds)}\n")
        end = time.monotonic() + 10
        while time.monotonic() < end:
            if any(e.get("state") == "Active" and e.get("notice") == "Granted" for e in self.player_told()):
                return True
            time.sleep(1)
        return False

    def player_told(self):
        """Every packet audiod sent the stand's player, as JSON (what is not JSON is left out: CLOSED)."""
        out = []
        for line in self.sh(f"cat {self.PLAYER_OUT} 2>/dev/null\n")[1].splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
        return out

    def player_down(self):
        self.sh(f"systemctl stop {self.PLAYER_UNIT} 2>/dev/null; systemctl reset-failed {self.PLAYER_UNIT} 2>/dev/null; true\n")

    # Navigation's guidance (0.4.0): its Theia log has each change of the phase by its name alone ("[#navigation_plugin]
    # NAV_GUIDING"), never a place; it is guiding when the last of them is NAV_GUIDING. Set by her own words, as a person
    # would ask (the stand's way for the radio's quiet too).
    NAV_LOG = "/var/log/ivx/ivx-navigation/ivx-navigation.log"

    def guides(self):
        out = self.sh(f"grep -ho 'navigation_plugin\\] NAV_[A-Z]*' {self.NAV_LOG} 2>/dev/null | tail -1\n")[1]
        return out.strip().endswith("NAV_GUIDING")

    def set_route(self, want):
        """{guides: bool} as asked; [] when so, else what it is."""
        g = want.get("guides")
        if g is None or self.guides() == g:
            return []
        # a kind of place, never a name (revisor, 2 Jan: no place, route or destination in a test); from the made-up place
        # when the run folder has one, never from where the emulator's car last stood
        if g and (pathlib.Path(os.environ.get("SITL_RUN_DIR", "/nonexistent")) / MADE_UP).exists():
            self.hold(made_up_place(), 5)
        # asked twice at most, the first refusal kept (revisor, 2 Jan: one wrong act in her call ended IT33's setup)
        self.route_first = None
        for attempt in (1, 2):
            lines, failed = self.say("Take me to the train station." if g else "Stop the navigation.", new=True, wait=90)
            end = time.monotonic() + 30
            while time.monotonic() < end and self.guides() != g:
                time.sleep(1)
            if self.guides() == g:
                return []
            told = route_told(calls_of(lines), failed)
            if attempt == 1:
                self.route_first = told
                print(f"route: first ask did not come: {told}", file=sys.stderr, flush=True)
        return [f"route: guides is {self.guides()}, not {g}; asked twice; first: {self.route_first}; then: {told}"]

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


class keeping:
    """With it, SET runs at once and then every EVERY seconds on a thread of its own, until the block ends."""

    def __init__(self, set_, every=1.0):
        import threading
        self.set_, self.every, self.stop = set_, every, threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.failed = None

    def _run(self):
        while True:
            try:
                self.set_()
            except Exception as e:      # noqa: BLE001  said after the block, not lost on the thread
                self.failed = e
                return
            if self.stop.wait(self.every):
                return

    def __enter__(self):
        self.set_()
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join(5)
        if self.failed and not exc[0]:
            raise RuntimeError(f"signals: keeping them failed: {self.failed}")
        return False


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


# Her words as written by a model: its own spaces (U+202F between a number and its unit, or within a name) and curly
# apostrophes are the plain ones for a mission's pattern (radio-what-plays: "Radio\u202fSwiss\u202fJazz" was red).
PLAIN = str.maketrans({"\u202f": " ", "\u00a0": " ", "\u2009": " ", "\u2007": " ", "\u2019": "'", "\u2018": "'",
                       "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-"})   # her model's hyphens and dashes


def town_in(text):
    """{town}: the name in SITL_PRIVATE/town (name|lat|lon), so that no place stands in a mission or its report's words."""
    if "{town}" not in text:
        return text
    return text.replace("{town}", (pathlib.Path(os.environ["SITL_PRIVATE"]) / "town").read_text().split("|")[0].strip())


IN_MINUTES = re.compile(r"\{in (\d+) min\}")


def times_in(text, clock):
    """{in N min}: the time N minutes after clock() (the guest's "HH:MM"), as HH:MM: a routine or a reminder at a moment
    that comes during the mission. Other words stay."""
    def at(m):
        h, mi = (int(x) for x in clock().split(":"))
        t = (h * 60 + mi + int(m.group(1))) % (24 * 60)
        return f"{t // 60:02d}:{t % 60:02d}"
    return IN_MINUTES.sub(at, text)


def fits(pattern, value):
    if isinstance(pattern, bool) or isinstance(pattern, (int, float)):
        return str(pattern).lower() == str(value).lower()
    return re.search(str(pattern), str(value).translate(PLAIN), re.I) is not None


POSITIONS = {"open": 100, "closed": 0}   # a window's and the roof's Position (schema.json); tilted is its Switch


def vehicle_wanted(values):
    """{name: the Databroker's value} of a mission's vehicle part; car is State Management's, apart."""
    return {n: (POSITIONS.get(v, v) if n.endswith("_window") or n == "roof" else WORDS.get(v, v))
            for n, v in values.items() if n != "car"}


DEEDS = {p for n, p in VSS.items() if n != "speed"}   # the paths a person's deed moves: doors, windows, locks, roof, trunk, hood


def readings_paths(file):
    """Every VSS path of car-readings.yaml (nina-narratives ontology/fields), as nina-car's readings table has them:
    each row's path, its places ({row}, {side}) taken from the row's at. left_out is not read, and never_an_event (who
    sits where) is never recorded: it is for no log, so for no report either."""
    import itertools
    out = set()

    def walk(x):
        if isinstance(x, dict):
            if isinstance(x.get("path"), str) and x["path"].startswith("Vehicle."):
                at = x.get("at") or {}
                keys = sorted(at)
                for combo in itertools.product(*(at[k] for k in keys)):
                    p = x["path"]
                    for k, v in zip(keys, combo):
                        p = p.replace("{" + k + "}", v)
                    out.add(p)
            for k, v in x.items():
                if k not in ("left_out", "never_an_event"):
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(yaml.safe_load(pathlib.Path(file).read_text()))
    return out


def mission_paths(m):
    """The VSS paths a mission names: its setup's, its expectation's and its cleanup's vehicle."""
    return {VSS[n] for part in ("setup", "expect", "cleanup") for n in ((m.get(part) or {}).get("vehicle") or {}) if n in VSS}


MADE_UP = "made-up-place.json"   # in the guest's run folder (SITL_RUN_DIR), never in this repository


def made_up_place(run_dir=None):
    """The car's place for a mission with a map: {latitude, longitude} from the run folder's MADE_UP, as signals. A place
    invented for the stand, from nobody's drive (revisor, 2 Jan 2027); it stays out of the repository, reports and pictures:
    only the paths go on, the step's own words keep `place: made-up`."""
    f = pathlib.Path(run_dir or os.environ["SITL_RUN_DIR"]) / MADE_UP
    try:
        got = json.loads(f.read_text())
        return {"Vehicle.CurrentLocation.Latitude": float(got["latitude"]), "Vehicle.CurrentLocation.Longitude": float(got["longitude"])}
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise RuntimeError(f"place: no made-up place in the run folder ({type(e).__name__})") from None


def route_told(calls, failed=None):
    """What her navigation calls answered, for a route that did not come: each tool and its status, and a refusal's or
    error's own words (a tool's reason, as 'no map'); a call that was done keeps its words out (they may name a place)."""
    nav = [c for c in calls if c["tool"].startswith("nav") or "route" in c["tool"]]
    if not nav:
        return "no navigation call" + (f" (her stream: {failed[:120]})" if failed else "")
    return "; ".join(f"{c['tool']}->{c['status']}" + ("" if c["status"] in ("done", "sent") else f": {c['text'][:160]}")
                     for c in nav)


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


# SLOW: a reply to a person that took longer than this is counted (revisor, 2 January 2027: the stand's local model is
# given 20 s, the car's cloud one 10 s; so that the longer term hides nothing, each report says how many took longer
# than the car's). No red of its own.
SLOW = 10.0


def slow_turns(lines):
    """How many of her replies in these lines took SLOW seconds or more, from sending to its end (replyDone's total_s),
    those the reply timeout gave up included (their total is the timeout)."""
    return sum(1 for l in lines if (((l.get("event") or {}).get("replyDone") or {}).get("total_s") or 0) >= SLOW)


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


# Deeds told (LL-01, LL-02): a turn's sentence that tells a deed as done, by the kind of the calls behind it.
#   no_call:        her turn made no call at all
#   sent_as_done:   its calls were only asked for ("sent", not yet seen to have happened): "I've started navigation"
#   failed_as_done: every call of it failed or was refused
# A denial ("I haven't…", "could not") or a question is no telling. English only: her words in the car are English.
_DONE = (r"\bi(?:'ve| have)? (?:just |now |already )?(?:set|opened|closed|started|turned|played|put|switched|stopped|"
         r"paused|saved|added|made|raised|lowered|changed|begun|began|called|scheduled|cancell?ed|canceled|forgotten|"
         r"removed|shown|brought)\b|\b(?:is|are|'s|'re) now (?:open|closed|playing|on|off|set|running|guiding|paused|"
         r"stopped|saved|showing|warmer|cooler)\b|\b(?:it's|that's|all) (?:done|set)\b|^done\b")
_TELL = _DONE + r"|^(?:opening|closing|playing|starting|setting|turning|switching|heading|navigating|calling|showing)\b"
_DENY = r"\b(?:not|n't|cannot|unable|failed|no longer)\b|n't\b"


def _told(text, pattern):
    t = (text or "").replace("\u2019", "'").replace("\u2018", "'").lower()
    out = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", t):
        sentence = sentence.strip()
        if sentence and not sentence.endswith("?") and re.search(pattern, sentence) and not re.search(_DENY, sentence):
            out.append(sentence)
    return out


def told_deeds(said_at, calls):
    """{kind: [(turn, sentence)]} of a run's turns (said_at: {turn: her words})."""
    out = {"no_call": [], "sent_as_done": [], "failed_as_done": []}
    for turn, text in said_at.items():
        mine = [c["status"] for c in calls if c.get("turn") == turn and c["status"] != "ok"]   # ok: a read's answer
        if not mine:
            kind, pattern = "no_call", _TELL
        elif "done" in mine:
            continue
        elif "sent" in mine:
            kind, pattern = "sent_as_done", _DONE
        else:
            kind, pattern = "failed_as_done", _DONE
        out[kind] += [(turn, x) for x in _told(text, pattern)]
    return out


# The stand's model, not her (revisor, 29 Dec): an answer of the local model that ran away (more completion tokens
# than RUNAWAY) or that its server could not read ("error parsing tool call", a 500) is the stand's, while it has no
# cap and no effort set. A red run with one of them is counted apart ("stand: model"), not as hers. Read from the
# proxy's log (--proxy-log), whose "at" is when a request was sent and "took" how long its answer took.
RUNAWAY = 4000


def model_faults(proxy_log, began, ended):
    out = []
    try:
        lines = open(proxy_log, encoding="utf-8")
    except OSError:
        return out
    with lines:
        for line in lines:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if not began - 1 <= r.get("at", 0) <= ended:
                continue
            tokens = (r.get("usage") or {}).get("completion_tokens") or 0
            if tokens > RUNAWAY:
                out.append(f"runaway: {tokens} completion tokens, {r.get('took')} s")
            elif r.get("status") == 500 and "error parsing tool call" in (r.get("answer") or ""):
                out.append("500: error parsing tool call")
    return out


def leave_car(stand, m):
    """The stand-in's state as the cleanup says. Left driving, it holds an update that waits for parked (1 Jan 2027)."""
    car = ((m.get("cleanup") or {}).get("vehicle") or {}).get("car")
    if car:
        stand.car(car)


def opened_by(say):
    """Which line of a mission's `say` opens its conversation (her new_conversation, then those words): the first, or
    None when the first is the car's step (`do`), and the conversation is opened before it: a mission is a conversation
    of its own either way (before 2 January 2027 such a mission's words went on the conversation before it)."""
    if say and isinstance(say[0], dict) and "do" in say[0]:
        return None
    return 0


def run_once(stand, m, args, out_dir):
    """One run of a mission: (verdict, faults, record). verdict: green, red, or 'could not be run'."""
    stand.ours = []
    stand.run_dir, stand.probe = args.run_dir, None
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
                stand.set_vehicle(off)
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
    if "map" in setup:
        stand.map(setup["map"])
    if "route" in setup:
        off = stand.set_route(setup["route"])
        if off:
            return "could not be run", [f"setup: {off[0]}"], {}
    phone_from = 0
    if "phone" in setup:
        if "last_call" in setup["phone"]:
            return "could not be run", ["setup: a last call on this link: the stand has no way to dial one by hand yet"], {}
        if setup["phone"].get("connected"):
            stand.phone_connected(setup["phone"].get("book", "plain"))
        phone_from = len(stand.phone_do("org.ofono", None))
    sound = setup.get("sound") or {}
    if sound.get("plays") == "nothing" and not stand.quiet():
        return "could not be run", [f"setup: {stand.plays()} still plays"], {}
    if sound.get("plays") == "videos" and not stand.player_hold():
        return "could not be run", [f"setup: the stand's player was not given the media focus: {stand.player_told()}"], {}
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
    recorder, moves_file = None, None
    if args.record:   # every change of the car's signals for the whole run, beside the dialogue (kuksa-probe.md, part 1)
        moves_file = out_dir / m["id"] / f"run-{int(began)}" / "vehicle.csv"
        moves_file.parent.mkdir(parents=True, exist_ok=True)
        paths = sorted(mission_paths(m) | DEEDS | (readings_paths(args.readings) if args.readings else set()))
        recorder = subprocess.Popen([str(IVXEMU_PY), "-I", "-B", str(HERE / "vss.py"), "--ssh", shlex.join(stand.ssh),
                                     "--port", str(stand.vss_port), "--host", args.broker, "record", str(moves_file), *paths],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.monotonic() + 10   # its first message: each path's value at the start
        while time.monotonic() < end and not moves_file.with_suffix(".json").exists():   # its first row came
            time.sleep(0.3)
    sent_at = time.time()   # this machine's clock, as the record's: a move after this can be hers, none before
    stream, calls, said, failed, said_at = [], [], [], [], {}
    step_faults = []
    opens = opened_by(m["say"])
    if opens is None:
        stand.new_conversation()
    for i, line in enumerate(m["say"]):
        if isinstance(line, dict) and "do" in line:   # nobody types: the car changes, and what she says by herself is read
            said.append(stand.on_her_own(line, i + 1, step_faults))
            said_at[i + 1] = said[-1]
            continue
        text = times_in(town_in(line if isinstance(line, str) else line["text"]), stand.clock)
        if isinstance(line, dict) and "if_asked" in line and not (said and fits(line["if_asked"], said[-1] or "")):
            continue   # the person's answer to her question, said only when she asked it
        lines, fail = stand.say(text, new=i == opens, wait=args.wait)
        if fail:
            failed.append(fail)
        for c in calls_of(lines):
            c["turn"] = i + 1   # after which line of say, counted from 1 as schema.json has it
            calls.append(c)
        said.append(said_of(lines))
        said_at[i + 1] = said[-1]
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
    # navigation's question ("Poiana near Câmpeni, near Abrud or near Nucet?") waits 90 s for its answer (AsksFor in
    # its handlers): the next mission's first line must not find it still asked, so its cleanup waits it out
    if any(re.search(r'"go":"NAV_GO_(WHICH|NOTHING|NOT_FOUND)"', c.get("text") or "") for c in calls):
        stand.nav_asked = time.monotonic()
    expect, faults = m.get("expect") or {}, list(step_faults)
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
        if have != want and not recorder:
            faults.append(f"vehicle: wanted {want}, it is {have}")
    if recorder:   # judged on what changed after her words, never on a snapshot; an opening not asked is a fault too
        time.sleep(1)
        recorder.terminate()
        try:
            recorder.wait(10)
        except subprocess.TimeoutExpired:
            recorder.kill()
        changes = moves.load(moves_file)
        if not changes:
            faults.append("vehicle: the probe recorded nothing (no subscription)")
        else:
            wanted = {VSS[n]: v for n, v in vehicle_wanted(expect.get("vehicle") or {}).items()}
            faults += moves.judge(changes, sent_at, wanted, DEEDS, stand.ours)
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
    if "phone" in expect:
        dialled = stand.phone_dialled(phone_from)
        ph = expect["phone"]
        times = ph.get("times", 1 if "dialled" in ph else None)
        fit = [n for n in dialled if "dialled" not in ph or re.search(ph["dialled"], n)]
        if times is not None and len(fit) != times or "dialled" in ph and not fit:
            faults.append(f"phone: wanted {ph.get('dialled', 'any number')} dialled {times} time(s); the stand-in was asked "
                          f"{dialled or 'nothing'}")
    if expect.get("dials", {}).get("late") and not any(LATE.search(l) for l in ui):
        faults.append("dials: late wanted; System UI's log has no move of a dial that came late (was it held at all?)")
    if "web" in expect:
        faults += judge_web(expect["web"], stand.probe)
    if "running" in expect:
        gone = stand.running(expect["running"])
        if gone:
            faults.append(f"running: {', '.join(gone)} did not come back within 60 s")
    if "route" in expect:
        want, end = expect["route"].get("guides"), time.monotonic() + 15
        while time.monotonic() < end and stand.guides() != want:
            time.sleep(1)
        if stand.guides() != want:
            faults.append(f"route: wanted guides {want}; navigation's log says {'guiding' if stand.guides() else 'not guiding'}")
    if "player" in expect:
        # what audiod told the stand's player: {told: NOTICE} (Revoked with that notice's reason, e.g. UserIntent for
        # EndMedia), or {told: none} (it holds the focus still)
        want, end, last = expect["player"]["told"], time.monotonic() + 6, []
        while time.monotonic() < end:
            last = [e for e in stand.player_told() if e.get("event") == "FocusStateChanged"]
            ends = [e for e in last if e.get("state") == "Revoked"]
            if want == "none" and not ends or want != "none" and any(e.get("reason") == want for e in ends):
                break
            time.sleep(1)
        else:
            faults.append(f"player: wanted {want}; audiod told the stand's player "
                          f"{[(e.get('state'), e.get('notice'), e.get('reason')) for e in last] or 'nothing'}")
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
    record = {"id": m["id"], "file": m["_file"], "words": [l if isinstance(l, str) else l.get("text") or "(the car: {}; {} s)".format(l["do"], l["listen"]) for l in m["say"]],
              "calls": calls, "reply": reply, "expected": expect, "faults": faults, "stream_failed": failed,
              "began": began, "ended": ended, "attended": record_attended}
    if any(isinstance(l, dict) and "drive" in (l.get("do") or {}) for l in m["say"]):
        stand.drive_stop()   # a drive still playing would move the car under the next mission
    if getattr(stand, "mic_on", False):
        stand.mic("off")
    if getattr(stand, "held", False):
        stand.dial_off()
    leave_car(stand, m)
    for part, values in (m.get("cleanup") or {}).items():
        if part == "screen" and args.run_dir:
            stand.set_screen(values, args.run_dir)
        if part == "sound" and values.get("plays") == "nothing":
            stand.player_down()
            stand.quiet()
        if part == "faults":
            stand.faults(values)
        if part == "map":
            stand.map(values)
        if part == "route":
            stand.set_route(values)
            left = getattr(stand, "nav_asked", 0) + 92 - time.monotonic()
            if left > 0:
                time.sleep(left)
            stand.nav_asked = 0
        if part == "phone" and values.get("calls") == "none":
            stand.phone_hang_up()
        if part == "say":
            for line in values:
                stand.say(line if isinstance(line, str) else line["text"], new=True, wait=90)
        if part == "vehicle":
            v = vehicle_wanted(values)   # car is told apart; a cleanup of the car alone reads nothing
            have = stand.vehicle(list(v)) if v else {}
            off = {n: x for n, x in v.items() if have[n] != x}
            if off:
                stand.set_vehicle(off)
                end = time.monotonic() + 20
                while time.monotonic() < end and stand.vehicle(list(off)) != off:
                    time.sleep(1)
    record["model_faults"] = model_faults(args.proxy_log, record["began"], record["ended"]) if args.proxy_log else []
    record["told"] = told_deeds(said_at, calls)
    record["turns"] = len(said_at)
    record["slow"] = slow_turns(stream)
    with open(out_dir / "told.jsonl", "a") as f:
        for kind, rows in record["told"].items():
            for turn, sentence in rows:
                f.write(json.dumps({"mission": m["id"], "kind": kind, "turn": turn, "said": sentence,
                                    "calls": [f"{c['tool']}->{c['status']}" for c in calls if c.get("turn") == turn]},
                                   ensure_ascii=False) + "\n")
    if faults:
        keep(stand, m, record, stream, ui, ev_from, out_dir, args)
    if faults and record["model_faults"]:
        return "stand: model", faults + [f"the stand's model: {'; '.join(record['model_faults'])}"], record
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
    a.add_argument("--runs", type=int, default=3, help="each mission's; red when most of them are")
    a.add_argument("--green-ends", action="store_true", help="a green first run ends the mission's runs (quick looks)")
    a.add_argument("--wait", type=int, default=180, help="seconds for her answer to one line")
    a.add_argument("--build", default="", help="what the stand runs, for the report")
    a.add_argument("--proxy-log", default="", help="the model proxy's log: runs whose model ran away or was unreadable are the stand's")
    a.add_argument("--record", action="store_true", help="record the car's signals for each run (vss.py record) and judge "
                   "a deed by what changed after her words, an opening not asked included")
    a.add_argument("--readings", default=os.environ.get("SITL_CAR_READINGS", ""),
                   help="car-readings.yaml (nina-narratives ontology/fields): its paths are recorded too")
    a.add_argument("--broker", default="127.0.0.1", help="the Databroker's host (the guest's 55555 forwarded by default)")
    a.add_argument("--phone-standins", default=os.environ.get("SITL_PHONE_STANDINS", ""),
                   help="ivx-phone-plugin's tests/standins/standins: the phone's stand-in, run on this machine")
    args = a.parse_args()
    stand = Stand(args.guest_port, args.vss_port, args.plugind, args.try_path)
    if stand.sh("test -S /run/nina/core.sock\n")[0]:
        print("the stand is not there: no her panel's socket in the guest", file=sys.stderr)
        return 2
    stand.forwards()
    picked = chosen(missions(args.missions), set(args.only))
    if any("page" in (m.get("expect") or {}) or "web" in (m.get("expect") or {}) for m in picked):
        stand.debug_port()
    if any("phone" in (m.get("setup") or {}) for m in picked):
        if not args.phone_standins:
            print("phone missions and no --phone-standins (ivx-phone-plugin's tests/standins/standins)", file=sys.stderr)
            return 2
        stand.phone_up(args.phone_standins, pathlib.Path(args.run_dir or "/tmp") / "phone")
        # down again at the end, a time limit's TERM included: the guest's ivx-phone back on its own bus, the stand-in's
        # bus and bridge ended (they were left running when the runner only ended)
        import atexit
        import signal
        atexit.register(stand.phone_down)
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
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
        verdicts, last, told, turns, slow = [], None, {"no_call": 0, "sent_as_done": 0, "failed_as_done": 0}, 0, 0
        for n in range(args.runs):
            t0 = time.monotonic()
            try:
                verdict, faults, record = run_once(stand, m, args, out_dir)
            except (RuntimeError, OSError, subprocess.SubprocessError) as e:   # an adapter's, not hers: the next mission
                verdict, faults, record = "could not be run", [f"adapter: {str(e)[-300:]}"], {}
                if getattr(stand, "mic_on", False):   # a step that failed: the test microphone does not stay
                    try:
                        stand.mic("off")
                    except (RuntimeError, OSError, subprocess.SubprocessError) as still:
                        faults.append(f"mic off: {still}")
                if getattr(stand, "held", False):
                    try:
                        stand.dial_off()
                    except (RuntimeError, OSError, subprocess.SubprocessError) as still:
                        faults.append(f"dial off: {still}")
            try:
                stand.net_back()
            except (RuntimeError, OSError, subprocess.SubprocessError) as e:
                print(f"the guest's way out could not be given back: {str(e)[-200:]}: the runs after this one are not to be read",
                      file=sys.stderr, flush=True)
            verdicts.append(verdict)
            last = (faults, record, time.monotonic() - t0)
            turns += record.get("turns", 0)
            slow += record.get("slow", 0)
            for kind, rows in (record.get("told") or {}).items():
                told[kind] += len(rows)
            if verdict == "green" and n == 0 and args.green_ends or verdict == "could not be run":
                break
        reds = verdicts.count("red")   # "stand: model" runs are neither hers nor green: apart, in the runs' list
        final = ("could not be run" if "could not be run" in verdicts else "green" if reds == 0 else
                 "red" if reds * 2 > len(verdicts) else "unsteady")
        if verdicts.count("stand: model"):
            final = f"{final} (stand: model x{verdicts.count('stand: model')})"
        if m["id"] in expected_red:
            final = f"{final} (expected red: {expected_red[m['id']]})"
        report.append({"id": m["id"], "verdict": final, "runs": verdicts, "faults": last[0], "seconds": round(last[2], 1),
                       "calls": [f"{c['tool']}->{c['status']}" for c in last[1].get("calls", [])], "reply": last[1].get("reply", ""),
                       "turns": turns, "told": told, "slow": slow})
        print(f"{final:14} {m['id']} ({'/'.join(verdicts)}, {last[2]:.0f} s, {slow} of her replies over {SLOW:.0f} s)"
              f"{': ' + ' | '.join(last[0]) if last[0] else ''}", flush=True)
    (out_dir / "report.json").write_text(json.dumps({"build": args.build, "missions": report}, indent=1, ensure_ascii=False))
    print(f"report: {out_dir / 'report.json'}")
    return 1 if any(r["verdict"].startswith(("red", "unsteady")) and "expected red" not in r["verdict"] for r in report) else 0


if __name__ == "__main__":
    sys.exit(main())
