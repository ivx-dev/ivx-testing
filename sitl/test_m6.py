"""The runner's steps for M6's cases: a crash (kill), the network cut (net), a sensor that runs out (lapse), and
what must run again (running); on the host, with the guest's shell and the gateway's stand-in faked."""
import json, os, sys, types, unittest, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).parent))
import run


class FakeStand(run.Stand):
    def __init__(self, pids=None):
        self.said, self.pids, self.ours = [], dict(pids or {}), []
    def sh(self, script, timeout=60):
        self.said.append(script)
        if script.startswith("P=$(pidof"):
            name = script.split("pidof ")[1].split(")")[0]
            return (0, "") if self.pids.get(name) else (3, "")
        if script.startswith("pidof"):
            name = script.split()[1]
            return (0, "") if self.pids.get(name) else (1, "")
        return 0, ""


class Gw:
    made = []
    def __init__(self, *a, **k):
        self.sets, self.released = [], []
        Gw.made.append(self)
    def connected(self): return True
    def set_vss(self, values, term=None): self.sets.append((dict(values), term))
    def release(self, paths): self.released.append(list(paths))
    def close(self): pass


class Steps(unittest.TestCase):
    def test_kill_only_what_it_may(self):
        s = FakeStand({"nina-car-core": True})
        s.kill("nina-car-core")
        self.assertIn("kill -9 $P", s.said[-1])
        with self.assertRaises(RuntimeError):
            s.kill("sshd")                      # not a crash a mission may cause
        with self.assertRaises(RuntimeError):
            FakeStand({}).kill("web_radio")     # what does not run cannot crash

    def test_net_cuts_and_gives_back(self):
        s = FakeStand()
        s.net("offline")
        self.assertIn("counter drop", s.said[-1])
        self.assertIn("oif lo accept", s.said[-1])
        s.net("online")
        self.assertIn("nft delete table inet sitl_offline", s.said[-1])

    def test_heard_places_the_next_words(self):
        s = FakeStand()
        s.heard("rear")
        self.assertEqual(s.said[-1], "echo rear > /etc/ivx/heard-from\n")
        s.heard("driver")
        self.assertEqual(s.said[-1], "rm -f /etc/ivx/heard-from\n")

    def test_running_names_what_did_not_come_back(self):
        s = FakeStand({"ivx-system-ui": True})
        self.assertEqual(s.running(["ivx-system-ui", "nina-car-core"], within=0.01), ["nina-car-core"])
        self.assertEqual(s.running(["ivx-system-ui"], within=0.01), [])

    def hold(self, lapse):
        s = FakeStand()
        s.ssh, s.vss_port = ["true"], 0
        before = {"Vehicle.Speed": 0.0, "Vehicle.IsMoving": None}
        real_run, real_sleep = run.subprocess.run, run.time.sleep
        run.subprocess.run = lambda *a, **k: types.SimpleNamespace(returncode=0, stdout=json.dumps(before), stderr="")
        run.time.sleep = lambda x: None
        fake = types.ModuleType("ivxemu.gateway"); fake.FlexGateway = Gw
        sys.modules["ivxemu.gateway"] = fake
        os.environ.setdefault("SITL_RUN_DIR", "/nonexistent")
        Gw.made.clear()
        try:
            s.hold({"Vehicle.Speed": 50, "Vehicle.IsMoving": True}, 0, lapse=lapse)
        finally:
            run.subprocess.run, run.time.sleep = real_run, real_sleep
        return Gw.made[-1]

    def test_lapse_sets_nothing_again(self):
        gw = self.hold(lapse=True)
        self.assertFalse([v for v, term in gw.sets if term is None], "nothing of before is set again")
        self.assertEqual(gw.released, [])

    def test_without_lapse_the_car_is_put_back(self):
        gw = self.hold(lapse=False)
        self.assertIn(({"Vehicle.Speed": 0.0}, None), gw.sets)
        self.assertEqual(gw.released, [["Vehicle.IsMoving"]])


if __name__ == "__main__":
    unittest.main()


def test_a_route_that_did_not_come_says_what_navigation_answered():
    told = run.route_told([{"tool": "radio_play", "status": "done", "text": ""},
                           {"tool": "nav_start", "status": "error", "text": "no route: the map has no roads here"}])
    assert told == "nav_start->error: no route: the map has no roads here"
    assert run.route_told([{"tool": "nav_start", "status": "done", "text": "Guiding to a named place"}]) == "nav_start->done"
    assert run.route_told([], "stream ended") == "no navigation call (her stream: stream ended)"


def test_the_made_up_place_comes_from_the_run_folder_and_nowhere_else():
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        try:
            run.made_up_place(d)
            raise AssertionError("no file, and a place came")
        except RuntimeError as e:
            assert "no made-up place" in str(e) and d not in str(e)
        pathlib.Path(d, run.MADE_UP).write_text(json.dumps({"latitude": 1.25, "longitude": -2.5}))
        assert run.made_up_place(d) == {"Vehicle.CurrentLocation.Latitude": 1.25, "Vehicle.CurrentLocation.Longitude": -2.5}


def test_a_route_starts_at_the_made_up_place_when_the_run_folder_has_one(monkeypatch):
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        monkeypatch.setenv("SITL_RUN_DIR", d)
        st = object.__new__(run.Stand)
        done, now = [], {"guides": False}
        st.hold = lambda values, seconds, *a, **k: done.append(("hold", sorted(values)))
        st.say = lambda line, new, wait=0: (done.append(("say",)), now.update(guides=True), ([], None))[-1]
        st.guides = lambda: now["guides"]
        assert st.set_route({"guides": True}) == [] and done == [("say",)]        # no place file: asked from where it is
        pathlib.Path(d, run.MADE_UP).write_text(json.dumps({"latitude": 1.0, "longitude": 2.0}))
        done.clear(); now["guides"] = False
        assert st.set_route({"guides": True}) == []
        assert done[0] == ("hold", ["Vehicle.CurrentLocation.Latitude", "Vehicle.CurrentLocation.Longitude"]) and done[1] == ("say",)


def test_the_speed_goes_by_the_gateway_and_the_rest_by_actuation():
    st = object.__new__(run.Stand)
    done = []
    st.set_signals = lambda values: done.append(("gateway", values))
    st.actuate = lambda values: done.append(("actuate", values))
    st.set_vehicle({"speed": 0, "trunk": "closed"})
    assert done == [("gateway", {"Vehicle.Speed": 0.0}), ("actuate", {"trunk": "closed"})]
    done.clear()
    st.set_vehicle({"speed": 0})
    assert done == [("gateway", {"Vehicle.Speed": 0.0})]


def test_a_phone_exported_by_an_earlier_runner_counts_as_linked(monkeypatch):
    monkeypatch.setattr(run.time, "sleep", lambda s: None)
    st = object.__new__(run.Stand)
    asked = []
    def phone_do(daemon, what):
        asked.append(daemon)
        raise RuntimeError(f"phone: the stand-in's {daemon} Do: Call failed: An object is already exported for the interface")
    st.phone_do = phone_do
    st.phone_connected()
    assert asked == ["org.bluez", "org.ofono"] and st.phone_is_up
    st2 = object.__new__(run.Stand)
    st2.phone_do = lambda daemon, what: (_ for _ in ()).throw(RuntimeError("phone: the stand-in does not answer"))
    try:
        st2.phone_connected()
        raise AssertionError("another failure passed")
    except RuntimeError as e:
        assert "does not answer" in str(e)


def test_a_route_is_asked_twice_and_the_first_refusal_is_kept(monkeypatch):
    monkeypatch.delenv("SITL_RUN_DIR", raising=False)
    monkeypatch.setattr(run.time, "sleep", lambda s: None)
    clock = iter(range(0, 10000, 20))
    monkeypatch.setattr(run.time, "monotonic", lambda: next(clock))
    st = object.__new__(run.Stand)
    asked, now = [], {"guides": False}
    refusal = {"event": {"tool": {"name": "navigation_go", "result": {"status": "refused", "text": "the act given is none of them"}}}}
    def say(line, new, wait=0):
        asked.append(line)
        if len(asked) == 2:
            now["guides"] = True
        return [refusal] if len(asked) == 1 else [], None
    st.say, st.guides = say, lambda: now["guides"]
    assert st.set_route({"guides": True}) == [] and len(asked) == 2
    assert "navigation_go->refused: the act given is none of them" in st.route_first


def test_the_way_out_is_given_back_after_a_run_that_took_it():
    st = object.__new__(run.Stand)
    sent = []
    st.sh = lambda script, timeout=0: (sent.append(script.split()[1]), (0, ""))[1]
    st.net_back()
    assert sent == []                      # nothing taken, nothing given back
    st.net("offline")
    st.net_back()
    assert sent[-1] == "delete" and st.net_off is False


def test_a_guest_that_does_not_finish_is_named_by_its_script_and_the_way_out_is_tried_again(monkeypatch):
    monkeypatch.setattr(run.time, "sleep", lambda s: None)
    st = object.__new__(run.Stand)
    st.ssh = ["ssh", "root@localhost"]
    def slow(*a, **k):
        raise run.subprocess.TimeoutExpired(a[0], k.get("timeout"))
    monkeypatch.setattr(run.subprocess, "run", slow)
    try:
        st.sh("nft delete table inet sitl_offline 2>/dev/null; true\n", timeout=30)
        raise AssertionError("no error")
    except RuntimeError as e:
        assert "in 30 s: nft delete table" in str(e)
    st2 = object.__new__(run.Stand)
    tries = []
    def net(state):
        tries.append(state)
        if len(tries) < 3:
            raise RuntimeError("the guest did not finish")
        st2.net_off = False
    st2.net, st2.net_off = net, True
    st2.net_back()
    assert tries == ["online"] * 3


def test_offline_drops_only_what_her_user_sends():
    st = object.__new__(run.Stand)
    sent = []
    st.sh = lambda script, timeout=0: (sent.append(script), (0, ""))[1]
    st.net("offline")
    rules = [r for r in sent[0].split(";") if "add rule" in r]
    assert [r.split("out", 1)[1].strip() for r in rules] == ["oif lo accept", "meta skuid nina counter drop"]


def test_the_map_is_covered_and_uncovered_and_navigation_started_again():
    st = object.__new__(run.Stand)
    sent = []
    st.sh = lambda script, timeout=0: (sent.append(script), (0, ""))[1]
    st.map("away")
    assert "mount -t tmpfs -o ro,size=1k sitl-no-map /data/maps" in sent[0] and "kill -9 $(pidof navigation)" in sent[0]
    st.map("back")
    assert "umount /data/maps" in sent[1] and "kill -9 $(pidof navigation)" in sent[1] and "mount -t tmpfs" not in sent[1]
