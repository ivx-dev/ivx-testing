"""run.slow_turns: her replies to a person that took 10 s or more are counted beside the greens (revisor, 2 January
2027: the stand's model gets 20 s, so that the longer term hides nothing). CONTROL: a reply of 9.9 s is not counted."""
import unittest

import run


def reply(total):
    return {"from": "panel", "event": {"replyDone": {"said": "", "total_s": total}}}


class SlowTurns(unittest.TestCase):
    def test_the_slow_and_the_given_up_are_counted(self):
        lines = [reply(1.2), reply(10.02), {"event": {"said": {"text": "x"}}}, reply(17.9), {"event": {}}]
        self.assertEqual(run.slow_turns(lines), 2)

    def test_under_the_car_s_term_is_not(self):   # CONTROL
        self.assertEqual(run.slow_turns([reply(9.9), reply(0.4)]), 0)

    def test_nothing_is_nothing(self):
        self.assertEqual(run.slow_turns([]), 0)


if __name__ == "__main__":
    unittest.main()
