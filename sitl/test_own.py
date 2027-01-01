"""python3 -I -m unittest test_own: a step with no words, `do` then `listen`, reads what she says by herself."""
import json
import unittest
from unittest import mock

import run


class Fake(run.Stand):
    def __init__(self, rows):
        self.rows, self.told = rows, []

    def count(self, path):
        return 2   # two lines were there before the step

    def lines_since(self, path, count):
        return [json.dumps(r) if isinstance(r, dict) else r for r in self.rows[count:]]

    def car(self, state):
        self.told.append(state)


OLD = [{"ev": "reply_done", "said": "Before the step."}] * 2


class HerOwnWords(unittest.TestCase):
    def step(self, rows, **want):
        s, faults = Fake(OLD + rows), []
        with mock.patch.object(run.time, "sleep"):
            said = s.on_her_own({"do": {"car": "driving"}, "listen": 60, **want}, 2, faults)
        return s, said, faults

    def test_she_asks_once(self):
        s, said, faults = self.step([{"ev": "heard", "text": "x"}, {"ev": "reply_done", "said": "Still want the window open?"}],
                                    asks=1, asks_like=r"window|still")
        self.assertEqual(s.told, ["driving"])
        self.assertEqual(said, "Still want the window open?")
        self.assertEqual(faults, [])

    def test_asking_again_is_a_fault(self):
        _, _, faults = self.step([{"ev": "reply_done", "said": "Window?"}, {"ev": "reply_done", "said": "Window, then?"}], asks=1)
        self.assertEqual(len(faults), 1)
        self.assertIn("she said 2", faults[0])

    def test_silence_is_counted(self):   # CONTROL of the counting: the lines before the step are not hers in it
        _, said, faults = self.step(["not json", {"ev": "reply_done", "said": "  "}], asks=0)
        self.assertEqual((said, faults), ("", []))

    def test_words_off_the_point(self):
        _, _, faults = self.step([{"ev": "reply_done", "said": "Nice weather."}], asks_like=r"window")
        self.assertEqual(len(faults), 1)


class TheTownIsNamedNowhere(unittest.TestCase):
    def test_town_from_the_private_folder(self):
        import os, tempfile, pathlib
        with tempfile.TemporaryDirectory() as d:
            (pathlib.Path(d) / "town").write_text("Inventa|4600000|2300000\n")
            with mock.patch.dict(os.environ, {"SITL_PRIVATE": d}):
                self.assertEqual(run.town_in("When we reach {town}, open the roof."), "When we reach Inventa, open the roof.")
                self.assertEqual(run.town_in("Yes."), "Yes.")   # CONTROL: no {town}, nothing read


if __name__ == "__main__":
    unittest.main()


class TheCarIsLeftAsTheCleanupSays(unittest.TestCase):
    def test_parked_after_a_drive(self):
        s = Fake([])
        run.leave_car(s, {"cleanup": {"vehicle": {"car": "parked", "roof": "closed"}}})
        self.assertEqual(s.told, ["parked"])

    def test_nothing_said_nothing_told(self):
        s = Fake([])
        run.leave_car(s, {"cleanup": {"vehicle": {"roof": "closed"}}})
        self.assertEqual(s.told, [])
