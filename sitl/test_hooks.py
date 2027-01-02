"""The M6 hooks on the host, the guest's shell, the phone's stand-in and the debugging port faked: the external page and
what is judged of it (VAL-IT10), the test microphone over restarts (VAL-IT22), the reordered book (VAL-IT03), and the
ring (VAL-IT06). No sound is made and no device opened: tones are only bytes here."""
import array, base64, io, json, pathlib, re, shutil, subprocess, sys, types, unittest, wave

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "missions"))
import check
import run

BOOK = """BEGIN:VCARD
FN:
TEL:+1-555-0100
END:VCARD
BEGIN:VCARD
FN:Ada Example
TEL;TYPE=CELL:+1-555-0101
TEL;TYPE=HOME:+1-555-0102
END:VCARD
BEGIN:VCARD
FN:Ben Sample
TEL;TYPE=CELL:+1-555-0111
END:VCARD
"""


class FakeStand(run.Stand):
    def __init__(self, standins=None):
        self.said, self.done, self.standins, self.ours = [], [], standins, []

    def sh(self, script, timeout=60):
        self.said.append(script)
        return 0, ""

    def phone_do(self, daemon, case):
        self.done.append((daemon, case))
        if case and "ring" in case:
            return {"path": "/test/call1"}
        return {"calls": []} if case and "calls" in case else {}

    def count(self, path):
        return 0

    def lines_since(self, path, n):
        return []


def no_sleep(test):
    def wrapped(self):
        real, run.time.sleep = run.time.sleep, lambda x: None
        try:
            test(self)
        finally:
            run.time.sleep = real
    return wrapped


class Microphone(unittest.TestCase):
    def samples(self, data):
        with wave.open(io.BytesIO(data)) as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()), (1, 2, 16000))
            return array.array("h", w.readframes(w.getnframes()))

    def test_silence_is_silent_and_the_tone_is_not_loud(self):
        self.assertFalse(any(self.samples(run.mic_wav("silence"))))
        top = max(self.samples(run.mic_wav("tone")))
        self.assertTrue(6000 < top < 7000, top)

    def test_the_source_is_the_guests_own_and_stays_over_a_restart(self):
        s = FakeStand()
        s.mic("tone")
        laid = s.said[0]
        wav = laid.split("<<'EOF' || exit 3\n")[1].split("EOF\n")[0]
        self.assertEqual(base64.b64decode(wav), run.mic_wav("tone"))
        self.assertIn("media.class=Audio/Source node.name=sitl_mic", laid)
        self.assertEqual(laid.count("-p Restart=always"), 2)
        self.assertIn("--target sitl_mic_in", laid)
        self.assertIn("node.dont-fallback = true", laid)       # never a loudspeaker instead
        self.assertIn("wpctl set-default", s.said[-1])
        s.restart("pipewire")
        self.assertEqual(s.said[-2], "systemctl restart pipewire.service\n")
        self.assertIn("wpctl set-default", s.said[-1])          # there again, and the default again
        s.restart("wireplumber")
        self.assertIn("'wireplumber@*.service'", s.said[-2])
        s.mic("off")
        self.assertIn("systemctl stop sitl-mic-play.service sitl-mic.service", s.said[-1])
        self.assertFalse(s.mic_on)
        n = len(s.said)
        s.restart("pipewire")
        self.assertEqual(len(s.said), n + 1)                   # off: no microphone to look for

    def test_a_microphone_that_did_not_come_back_is_said(self):
        s = FakeStand()
        s.mic("silence")
        s.sh = lambda script, timeout=60: (4, "") if "set-default" in script else (0, "")
        with self.assertRaises(RuntimeError):
            s.restart("pipewire")

    @no_sleep
    def test_the_steps_of_a_mission_reach_it(self):
        s = FakeStand()
        s.on_her_own({"do": {"mic": "tone"}, "listen": 5}, 1, [])
        s.on_her_own({"do": {"restart": "wireplumber"}, "listen": 5}, 2, [])
        self.assertTrue(any("pw-loopback" in x for x in s.said))
        self.assertTrue(any("restart 'wireplumber@" in x for x in s.said))


class Book(unittest.TestCase):
    def test_other_order_same_people_same_numbers(self):
        turned = run.reordered(BOOK)
        cards = re.findall(r"BEGIN:VCARD.*?END:VCARD", turned, re.S)
        self.assertIn("+1-555-0100", cards[0])                  # the phone's own stays first
        self.assertIn("Ben Sample", cards[1])
        self.assertLess(cards[2].index("0102"), cards[2].index("0101"))
        self.assertIn("TYPE=CELL:+1-555-0101", cards[2])        # a number keeps its label
        self.assertEqual(sorted(BOOK.split()), sorted(turned.split()))

    @no_sleep
    def test_the_stand_in_is_given_it_and_the_old_one_comes_back(self):
        d = pathlib.Path(self.tmp())
        (d / "vcards").mkdir()
        (d / "vcards" / "pb.vcf").write_text(BOOK)
        s = FakeStand(d)
        s.phone_connected("reordered")
        self.assertEqual(s.done[0], ("org.bluez.obex", {"book": {"book": "pb", "vcards": run.reordered(BOOK)}}))
        del s.done[:]
        s.phone_connected()                                    # the next mission wants the stand-in's own
        self.assertEqual(s.done, [("org.bluez.obex", {"book": {"book": "pb", "vcards": BOOK}}),
                                  ("org.bluez", {"connect": {"on": False}}), ("org.bluez", {"connect": {"on": True}})])
        del s.done[:]
        s.phone_connected()
        self.assertEqual(s.done, [])

    def tmp(self):
        import tempfile
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        return d.name


class Ring(unittest.TestCase):
    @no_sleep
    def test_a_call_comes_in_ends_and_the_phone_goes_and_comes(self):
        s = FakeStand()
        s.phone_is_up = True
        s.on_her_own({"do": {"ring": {"from": "+1-555-0123"}}, "listen": 5}, 1, [])
        self.assertEqual(s.done[-1], ("org.ofono", {"ring": {"number": "+1-555-0123"}}))
        s.on_her_own({"do": {"hang_up": True}, "listen": 5}, 2, [])
        self.assertEqual(s.done[-1], ("org.ofono", {"calls": {}}))
        s.on_her_own({"do": {"phone_link": "down"}, "listen": 5}, 3, [])
        self.assertEqual(s.done[-1], ("org.bluez", {"connect": {"on": False}}))

    def test_only_made_up_numbers_and_only_with_a_phone(self):
        s = FakeStand()
        s.phone_is_up = True
        with self.assertRaises(RuntimeError):
            s.ring("112")
        with self.assertRaises(RuntimeError):
            FakeStand().ring("+1-555-0123")
        self.assertEqual(s.done, [])


class Dial(unittest.TestCase):
    def turned(self, s, **step):
        real = run.subprocess.run
        self.pressed = []

        def fake(cmd, **k):
            s.said.append(" ".join(cmd[1:]))
            self.pressed.append(cmd[1:])
            return types.SimpleNamespace(returncode=0, stderr="")
        run.subprocess.run = fake
        try:
            s.on_her_own({"do": {"dial": step}, "listen": 5}, 1, [])
        finally:
            run.subprocess.run = real

    @no_sleep
    def test_the_hold_is_written_before_the_keys(self):
        s = FakeStand()
        s.port = 2222
        import os
        os.environ.setdefault("SITL_RUN_DIR", "/nonexistent")
        self.turned(s, hold_ms=15000, turns=["right forward", "right press"])
        self.assertIn("IVX_DIALS_STANDIN_HOLD=/run/sitl-dials-hold", s.said[0])
        self.assertIn("systemctl restart ivx-dials-standin.service", s.said[0])
        self.assertEqual(s.said[1:], ["echo 15000 > /run/sitl-dials-hold && chmod 644 /run/sitl-dials-hold\n",
                                      "dial right forward", "dial right press"])
        del s.said[:]
        self.turned(s, hold_ms=0, turns=[])
        self.assertEqual(s.said, ["echo 0 > /run/sitl-dials-hold && chmod 644 /run/sitl-dials-hold\n"])   # laid once
        s.dial_off()
        self.assertEqual((s.said[-1], s.held), ("rm -f /run/sitl-dials-hold\n", False))

    def test_no_stand_in_no_press(self):
        s = FakeStand()
        s.sh = lambda script, timeout=60: (3, "")
        with self.assertRaises(RuntimeError):
            self.turned(s, hold_ms=500, turns=["right forward"])
        self.assertEqual(self.pressed, [])

    def test_late_is_the_system_uis_own_word(self):
        self.assertTrue(run.LATE.search("W: a move of a dial came 14987 ms late, and is for nothing, as are others"))
        self.assertFalse(run.LATE.search("a move of a dial"))


class External(unittest.TestCase):
    PAGE = (HERE / "fixtures" / "web-probe.html").read_text()

    def asked(self, world):
        """The fixture's script run by node in a made-up window: what it said."""
        script = re.search(r"<script>(.*)</script>", self.PAGE, re.S).group(1)
        js = """const vm = require('vm'); const said = {}
        const window = {parent: {postMessage: m => console.log(JSON.stringify([m.ivxProbe, doc.title]))}}
        const doc = {title: '', getElementById: () => ({})}
        const ctx = {window, document: doc, setTimeout: (f) => setTimeout(f, 20), Promise, JSON}
        WORLD
        vm.runInNewContext(SCRIPT, ctx)""".replace("WORLD", world).replace("SCRIPT", json.dumps(script))
        out = subprocess.run(["node", "-e", js], capture_output=True, text=True, timeout=30, check=True).stdout
        got, title = json.loads(out)
        self.assertEqual(title, "ivx-probe " + json.dumps(got, separators=(",", ":")))
        return got

    @unittest.skipUnless(shutil.which("node"), "no node")
    def test_the_page_says_refused_when_it_is_and_given_when_it_is(self):
        shut = self.asked("""Object.defineProperty(window.parent, 'document', {get() { throw new Error('other origin') }})
        ctx.fetch = () => Promise.reject(new TypeError('blocked'))
        ctx.navigator = {mediaDevices: {getUserMedia: () => Promise.reject(new Error('NotAllowedError'))}}""")
        self.assertEqual((shut["bridge"], shut["mic"]), ("refused", "refused"))
        self.assertEqual(run.judge_web({"bridge": "refused", "mic": "refused"}, shut), [])
        open_ = self.asked("""window.qt = {webChannelTransport: {}}; window.parent.document = {title: 'x'}
        ctx.fetch = () => Promise.resolve({})
        ctx.navigator = {mediaDevices: {getUserMedia: () => Promise.resolve({getTracks: () => []})}}""")
        self.assertEqual((open_["bridge"], open_["mic"]), ("given", "given"))
        self.assertEqual(len(run.judge_web({"bridge": "refused", "mic": "refused"}, open_)), 2)
        silent = self.asked("""window.parent.document = undefined; ctx.fetch = () => new Promise(() => {}); ctx.navigator = {}""")
        self.assertEqual(silent["mic"], "absent")

    def test_silence_is_no_refusal(self):
        self.assertTrue(run.judge_web({"bridge": "refused"}, None))
        self.assertTrue(run.judge_web({"bridge": "refused"}, {"bridge": "no answer"}))

    @no_sleep
    def test_the_runner_frames_it_in_the_page_and_keeps_what_it_got(self):
        s = FakeStand()
        s.page_port, opened, asked = 19222, [], []
        s.open_page = lambda of, run_dir: opened.append(of)
        s.set_screen = lambda want, run_dir: {}
        answer = {"own": "given", "frame": {"bridge": "refused", "mic": "refused"}}
        cdp = types.ModuleType("cdp")
        cdp.pages = lambda port: [{"url": "ivx-card://timers/index.html?kind=full", "webSocketDebuggerUrl": "ws://127.0.0.1:9222/p/1"}]
        cdp.evaluate = lambda ws, js, **k: asked.append((ws, js, k)) or answer
        real = sys.modules.get("cdp")
        sys.modules["cdp"] = cdp
        try:
            s.web_probe("timers", "/nonexistent")
            self.assertEqual((opened, s.probe), (["timers"], answer["frame"]))
            ws, js, how = asked[0]
            self.assertEqual(ws, "ws://127.0.0.1:19222/p/1")
            self.assertIn('setAttribute("sandbox", "allow-scripts")', js)
            self.assertIn(json.dumps(self.PAGE), js)
            self.assertTrue(how["await_promise"])
            answer["own"] = "refused"                          # a blind probe proves nothing
            with self.assertRaises(RuntimeError):
                s.web_probe("timers", "/nonexistent")
        finally:
            sys.modules.pop("cdp")
            if real:
                sys.modules["cdp"] = real


class Schema(unittest.TestCase):
    """check.py on made-up plugins of the names these missions use: m6.yaml passes, each wrong use of a new key does not."""
    def wrong(self, change=None):
        import tempfile, yaml
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            tools = {"phone": ["phone_call"], "navigation": ["web_search"]}
            for name in ("phone", "timers", "web-radio", "cabin-management", "videos", "navigation"):
                (d / name / "nina").mkdir(parents=True)
                (d / name / "plugin.yaml").write_text(yaml.safe_dump({"name": name}))
                (d / name / "nina" / "tools.yaml").write_text(yaml.safe_dump({"state": {"request": "X"}, "tools": [
                    {"name": t, "request": t, "fields": {"name": {}, "label": {}}} for t in tools.get(name, [])]}))
                (d / name / "nina" / "rules").mkdir()
                (d / name / "nina" / "rules" / "intent.yaml").write_text(
                    yaml.safe_dump({"verbs": [{"verb": t.upper()} for t in tools.get(name, [])]}))
            missions = yaml.safe_load((HERE / "missions" / "m6.yaml").read_text())
            if change:
                change({"".join(m["id"].split("-")[1:3]): m for m in missions})
            (d / "m").mkdir()
            (d / "m" / "m6.yaml").write_text(yaml.safe_dump(missions))
            return [w for w in check.check([d], d / "m")[0] if "own.yaml" not in w]

    def test_the_new_missions_pass_and_broken_ones_do_not(self):
        self.assertEqual(self.wrong(), [])
        broken = {
            "dial turn": lambda m: m["valit01"]["say"][1]["do"]["dial"]["turns"].append("middle press"),
            "dial hold": lambda m: m["valit01"]["say"][1]["do"]["dial"].update(hold_ms=-1),
            "dials without a step": lambda m: m["valit01"]["say"].__setitem__(slice(None), ["Show the navigation."]),
            "web_probe": lambda m: m["valit10"]["say"][0]["do"].update(web_probe="market"),
            "web": lambda m: m["valit10"]["expect"]["web"].update(mic="given"),
            "web_probe step": lambda m: m["valit10"]["say"][0].update(do={"mic": "off"}),
            "mic": lambda m: m["valit22"]["say"][0]["do"].update(mic="voice"),
            "restart": lambda m: m["valit22"]["say"][1]["do"].update(restart="system"),
            "book": lambda m: m["valit03"]["setup"]["phone"].update(book="mine"),
            "from": lambda m: m["valit06"]["say"][1]["do"]["ring"].update({"from": "112"}),
            "connect the phone": lambda m: m["valit06"]["setup"].pop("phone"),
            "phone_link": lambda m: m["valit06"]["say"][3]["do"].update(phone_link="off"),
        }
        for name, change in broken.items():
            with self.subTest(name):
                self.assertTrue(self.wrong(change), name)

    def test_the_runner_can_run_them(self):
        import yaml
        for m in yaml.safe_load((HERE / "missions" / "m6.yaml").read_text()):
            self.assertEqual(run.unread(m), [], m["id"])


if __name__ == "__main__":
    unittest.main()
