"""run.times_in: {in N min} is the guest's clock N minutes on, as HH:MM (routines and reminders at a moment inside the
mission). CONTROL: words with no such mark are left as they are."""
import unittest

import run


class TimesIn(unittest.TestCase):
    def test_minutes_on(self):
        self.assertEqual(run.times_in("Every day at {in 3 min}, play jazz.", lambda: "08:58"), "Every day at 09:01, play jazz.")

    def test_over_midnight(self):
        self.assertEqual(run.times_in("at {in 5 min}", lambda: "23:57"), "at 00:02")

    def test_other_words_stay(self):   # CONTROL
        self.assertEqual(run.times_in("Every morning at seven.", lambda: "nonsense"), "Every morning at seven.")


if __name__ == "__main__":
    unittest.main()
