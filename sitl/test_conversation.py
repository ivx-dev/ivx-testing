"""run.opened_by: every mission is a conversation of its own, also one that begins with the car's step (2 January 2027:
the driving missions began with a `do` step, and their words went on the conversation before them)."""
import unittest

import run

DRIVE = {"do": {"car": "driving"}, "listen": 5}


class OpenedBy(unittest.TestCase):
    def test_words_first_open_it_with_the_first_line(self):
        self.assertEqual(run.opened_by(["Open the roof.", "Yes."]), 0)

    def test_the_car_first_opens_it_before_the_car_moves(self):
        say = [DRIVE, "Open the roof."]
        opens = run.opened_by(say)
        self.assertIsNone(opens)
        # no line of say is sent as the conversation's first: it was opened before
        self.assertNotIn(opens, range(len(say)))

    def test_a_later_car_step_changes_nothing(self):
        self.assertEqual(run.opened_by(["Open the hood.", DRIVE, "Open my window."]), 0)


if __name__ == "__main__":
    unittest.main()
