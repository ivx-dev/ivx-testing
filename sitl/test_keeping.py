"""run.keeping: held values are set again all through the block, the settle and the step's own work included."""
import time
import unittest

import run


class Keeping(unittest.TestCase):
    def test_set_again_while_the_block_works(self):
        at = []
        with run.keeping(lambda: at.append(time.monotonic()), every=0.05):
            time.sleep(0.4)                  # as the settle and then() do: no set of their own
        gaps = [b - a for a, b in zip(at, at[1:])]
        self.assertGreaterEqual(len(at), 6)
        self.assertLess(max(gaps), 0.2)      # a 3 s term with a 1 s keeper never lapses

    def test_it_stops_with_the_block(self):
        at = []
        with run.keeping(lambda: at.append(1), every=0.05):
            time.sleep(0.15)
        n = len(at)
        time.sleep(0.2)
        self.assertEqual(len(at), n)

    def test_a_failure_on_its_thread_is_said(self):
        calls = []

        def set_():
            calls.append(1)
            if len(calls) > 1:
                raise OSError("the gateway went")
        with self.assertRaises(RuntimeError):
            with run.keeping(set_, every=0.02):
                time.sleep(0.1)


if __name__ == "__main__":
    unittest.main()
