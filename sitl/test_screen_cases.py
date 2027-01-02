"""Level 3's and level 4's judging, without a guest: a fact that held before is not caused; a control must be red; the
tester's own word is not read; the cases and missions on file are well formed."""
import pathlib
import unittest

import hand
import screen_cases
import agent_missions as tester

HERE = pathlib.Path(__file__).resolve().parent
WS = [("Front", 0, 0, 30, 10), ("left", 35, 0, 20, 10), ("-", 60, 0, 5, 10), ("100", 70, 0, 20, 10)]


class Judge(unittest.TestCase):
    def case(self, **kw):
        return {"id": "t", "page": "p", **kw}

    def test_caused_holds_after_and_not_before(self):
        c = self.case(expect={"page": ["Front left 100"]})
        before = {"expect": {"page has 'Front left 100'": False}, "stands": {}}
        after = {"expect": {"page has 'Front left 100'": True}, "stands": {}}
        self.assertTrue(screen_cases.judge(c, before, after)[0])

    def test_what_held_before_is_not_caused(self):        # the control of every case
        before = {"expect": {"x": True}, "stands": {}}
        after = {"expect": {"x": True}, "stands": {}}
        self.assertFalse(screen_cases.judge(self.case(), before, after)[0])

    def test_standing_must_hold_in_both(self):
        self.assertTrue(screen_cases.judge(self.case(), {"expect": {}, "stands": {"y": True}}, {"expect": {}, "stands": {"y": True}})[0])
        self.assertFalse(screen_cases.judge(self.case(), {"expect": {}, "stands": {"y": False}}, {"expect": {}, "stands": {"y": True}})[0])

    def test_nothing_judged_is_not_green(self):
        self.assertFalse(screen_cases.judge(self.case(), {"expect": {}, "stands": {}}, {"expect": {}, "stands": {}})[0])

    def test_facts_of_words_values_and_sound(self):
        f = screen_cases.facts({"page": ["front left 100"], "page_not": ["closed"], "vehicle": {"V.T": ">21"},
                                "sound": {"radio": "playing"}}, WS, {"V.T": 21.5, "sound.radio": "playing"})
        self.assertEqual(set(f.values()), {True})
        f = screen_cases.facts({"vehicle": {"V.T": ">21"}, "sound": {"film": "playing"}}, WS, {"V.T": 21, "sound.film": "paused"})
        self.assertEqual(set(f.values()), {False})

    def test_a_value_not_read_does_not_fit(self):
        self.assertFalse(screen_cases.facts({"vehicle": {"V.T": 0}}, [], {})["V.T = 0"])

    def test_value_fits(self):
        self.assertTrue(screen_cases.value_fits(">30", 45))
        self.assertFalse(screen_cases.value_fits(">30", 30))
        self.assertTrue(screen_cases.value_fits("<50", 0))
        self.assertFalse(screen_cases.value_fits("<50", None))
        self.assertTrue(screen_cases.value_fits(21.5, 21.5))
        self.assertTrue(screen_cases.value_fits(True, "true"))


class Tester(unittest.TestCase):
    def mission(self, **judge):
        return {"id": "m", "wish": "w", "judge": judge}

    def test_the_testers_word_is_not_read(self):
        m = self.mission(shown="feeds")
        steps = [{"did": "look", "shown": [], "seen": {}, "calls": []}]
        green, f = tester.Mission.judge(None, m, steps, {})
        self.assertFalse(green)          # it never tapped: whatever it says at the end

    def test_shown_only_after_its_own_tap(self):
        m = self.mission(shown="feeds")
        steps = [{"did": "tap_tab", "shown": ["feeds"], "seen": {}, "calls": []}]
        self.assertTrue(tester.Mission.judge(None, m, steps, {})[0])

    def test_seen_needs_the_words_in_a_look(self):
        m = self.mission(seen=["diagnostics", "X0202"])
        self.assertTrue(tester.Mission.judge(None, m, [{"did": "look", "shown": [], "seen": {"diagnostics": "fault x0202 brakes"}, "calls": []}], {})[0])
        self.assertFalse(tester.Mission.judge(None, m, [{"did": "look", "shown": [], "seen": {"diagnostics": "no fault"}, "calls": []}], {})[0])

    def test_any_of(self):
        m = {**self.mission(shown="agenda", called="agenda"), "any_of": True}
        steps = [{"did": "say_to_nina", "shown": [], "seen": {}, "calls": [{"tool": "agenda_list"}]}]
        self.assertTrue(tester.Mission.judge(None, m, steps, {})[0])
        self.assertFalse(tester.Mission.judge(None, {**m, "any_of": False}, steps, {})[0])

    def test_her_words_judged(self):
        m = self.mission(said="window .*open")
        self.assertTrue(tester.Mission.judge(None, m, [{"did": "say_to_nina", "got": "Nina: Yes, the driver's window is open.", "shown": [], "seen": {}, "calls": []}], {})[0])
        self.assertFalse(tester.Mission.judge(None, m, [{"did": "say_to_nina", "got": "Nina: All closed.", "shown": [], "seen": {}, "calls": []}], {})[0])

    def test_which_missions_need_a_hand(self):
        self.assertTrue(tester.needs_a_hand(self.mission(shown="x")))
        self.assertTrue(tester.needs_a_hand(self.mission(sound={"film": "playing"})))
        self.assertFalse(tester.needs_a_hand(self.mission(called="hvac", vehicle={"V": 1})))


class OnFile(unittest.TestCase):
    KEYS = {"id", "page", "ids", "car", "setup", "faults", "actuate", "hold", "do", "expect", "stands", "reset", "undo", "red",
            "opens", "file", "net", "say", "area", "settle", "after"}

    def test_every_case_is_well_formed(self):
        cs = screen_cases.cases(HERE / "screens")
        self.assertGreaterEqual(len(cs), 30)
        self.assertEqual(len({c["id"] for c in cs}), len(cs))
        for c in cs:
            self.assertLessEqual(set(c), self.KEYS, c["id"])
            self.assertTrue(c.get("expect") or c.get("stands") or c.get("opens") is False, c["id"])
        self.assertTrue(any(c.get("red") for c in cs), "no control")

    def test_a_run_takes_the_cases_of_its_network(self):
        on, off = screen_cases.cases(HERE / "screens"), screen_cases.cases(HERE / "screens", net="offline")
        ids_on, ids_off = {c["id"] for c in on}, {c["id"] for c in off}
        self.assertIn("feeds-the-newest-stories", ids_on - ids_off)          # needs the internet
        self.assertIn("offline-feeds-say-no-publisher-can-be-reached", ids_off - ids_on)
        self.assertIn("climate-driver-warmer-by-plus", ids_on & ids_off)      # no net: both
        self.assertGreaterEqual(len(off), 30)
        for c in on + off:
            self.assertIn(c.get("net", "online"), ("online", "offline"), c["id"])

    def test_after_is_judged_after_only(self):
        c = {"after": {"page": ["No internet"]}}
        held = {"expect": {}, "stands": {}, "after": {"page has 'No internet'": True}}
        gone = {"expect": {}, "stands": {}, "after": {"page has 'No internet'": False}}
        self.assertTrue(screen_cases.judge(c, held, held)[0])       # it stood before: no matter
        self.assertFalse(screen_cases.judge(c, held, gone)[0])      # CONTROL: not after

    def test_her_turn_is_read_from_its_stream(self):
        lines = [{"event": {"seq": 1, "ev": "status", "status": {"mind": False, "unreachable_why": "network"}}},
                 {"event": {"seq": 2, "ev": "reply_done", "said": "I can't reach the internet right now."}}]
        got = screen_cases.turn_read(lines)
        self.assertEqual(got["turn.status.unreachable_why"], "network")
        self.assertEqual(got["turn.status.mind"], "false")
        part = {"said": "reach the internet", "status": {"unreachable_why": "network", "mind": "false"}}
        self.assertTrue(all(screen_cases.facts(part, [], got).values()))
        self.assertFalse(all(screen_cases.facts(part, [], {}).values()))          # CONTROL: no turn, nothing holds
        self.assertFalse(all(screen_cases.facts({"status": {"unreachable_why": "network"}}, [],
                                                {"turn.status.unreachable_why": ""}).values()))

    def test_her_panel_is_a_page(self):
        lay = {"middle": {"app": "home", "rect": [0, 62, 960, 338]}, "nina": {"open": True, "rect": [960, 0, 320, 400]}}
        self.assertEqual(hand.rect_of(lay, "nina"), (960, 0, 320, 400))
        self.assertIsNone(hand.rect_of({**lay, "nina": {"open": False, "rect": [960, 0, 320, 400]}}, "nina"))
        self.assertEqual(hand.rect_of(lay, "home"), (0, 62, 960, 338))

    def test_every_mission_is_well_formed(self):
        ms = tester.missions(HERE / "tester")
        self.assertEqual(len({m["id"] for m in ms}), len(ms))
        for m in ms:
            self.assertTrue(m["wish"] and m["judge"], m["id"])
            self.assertLessEqual(set(m["judge"]), {"shown", "seen", "called", "said", "vehicle", "sound"}, m["id"])
        self.assertGreaterEqual(len({m["plugin"] for m in ms}), 11)


if __name__ == "__main__":
    unittest.main()
