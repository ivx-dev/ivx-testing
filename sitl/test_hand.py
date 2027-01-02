"""The eyes' own tests, on pages cut from a test guest's screen (made-up values only): what stands there is read, what
does not is not, and a word is found where it stands. Needs tesseract and Pillow (the SITL's machine has both)."""
import pathlib
import shutil
import tempfile
import unittest

import hand

DATA = pathlib.Path(__file__).resolve().parent / "testdata"
PAGE = (0, 0, 910, 340)


def read(name):
    with tempfile.TemporaryDirectory() as d:          # words() writes its enlarged copy beside the picture
        p = pathlib.Path(d) / name
        shutil.copy(DATA / name, p)
        return hand.words(p, PAGE)


@unittest.skipUnless(shutil.which("tesseract"), "no tesseract on this machine")
class Eyes(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.diag, cls.cabin = read("diagnostics-page.png"), read("cabin-page.png")

    def test_a_phrase_with_no_word_stands_nowhere(self):
        ws = [("6", 10, 10, 8, 12), ("Radio", 30, 10, 40, 12)]
        self.assertIsNone(hand.find(ws, "·"))                         # was: max() of nothing
        self.assertIsNone(hand.find(ws, ""))
        self.assertIsNotNone(hand.find(ws, "Radio"))                  # CONTROL: a word is found

    def test_a_sentence_is_read_in_its_order(self):
        self.assertTrue(hand.has(self.diag, "The car has reported no fault"))
        self.assertTrue(hand.has(self.diag, "Stand-in: these faults are made up"))

    def test_white_words_on_a_coloured_line_over_a_photo(self):
        # the radio's "No sound from…", red over its photo: read by its least colour channel. CONTROL: by light alone
        # it is not read (why the second reading is there)
        from PIL import Image
        pic = str(DATA / "radio-no-sound.png")
        self.assertTrue(hand.has(hand.words(pic, (0, 0, 480, 400)), "No sound from SomaFM"))
        light = hand.rows(hand._read(Image.open(pic).convert("L"), pic, 0, 0))
        self.assertFalse(hand.has(light, "No sound from SomaFM"))
        self.assertTrue(hand.find(hand.words(pic, (0, 0, 480, 400)), "Groove Salad"))

    def test_what_is_not_there_is_not_read(self):          # the control: a fault that is not on the page
        self.assertFalse(hand.has(self.diag, "The car has reported a fault"))
        self.assertFalse(hand.has(self.cabin, "Front left - open"))

    def test_the_cabin_pages_doors(self):
        for door in ("Front left - closed", "Rear left - closed", "Front right - closed", "Rear right - closed"):
            self.assertTrue(hand.has(self.cabin, door), door)

    def test_a_word_is_found_where_it_stands(self):
        x, y = hand.find(self.cabin, "Roof")
        self.assertTrue(0 < x < 910 and 0 < y < 340)
        self.assertIsNone(hand.find(self.cabin, "Sunroof"))


class Words(unittest.TestCase):
    def test_norm_leaves_out_case_accents_and_signs(self):
        self.assertEqual(hand.norm("21.5 °C, Front-left!"), "21.5 c front-left")
        self.assertEqual(hand.norm("Café…"), "cafe")
        self.assertEqual(hand.norm("Front left - 100 %"), "front left 100")     # "·" as the eyes read it
        self.assertEqual(hand.norm("2026-12-31 11:46."), "2026-12-31 11 46")
        self.assertEqual(hand.norm("two days. Without 21.5"), "two days without 21.5")

    def test_has_takes_whole_words_only(self):
        ws = [("Headrest", 0, 0, 40, 10), ("sides", 45, 0, 20, 10)]
        self.assertTrue(hand.has(ws, "headrest sides"))
        self.assertFalse(hand.has(ws, "rest"))

    def test_rows_by_their_middles(self):
        ws = [("no", 50, 4, 10, 8), ("car", 20, 1, 15, 12), ("next", 0, 30, 20, 10)]
        self.assertEqual([w for w, *_ in hand.rows(ws)], ["car", "no", "next"])

    def test_find_taps_the_last_word(self):
        ws = [("+", 10, 0, 10, 10), ("21.0", 40, 20, 30, 10), ("+", 80, 20, 10, 10)]
        self.assertEqual(hand.find(ws, "21.0 +"), (85, 25))       # the plus beside the temperature, not the first plus
        self.assertEqual(hand.find(ws, "+"), (15, 5))

    def test_find_keeps_a_phrase_within_one_row(self):
        ws = [("Front", 0, 0, 30, 10), ("left", 35, 40, 20, 10)]
        self.assertIsNone(hand.find(ws, "front left"))

    def test_rect_of_either_pane(self):
        l = {"left": {"app": "navigation", "rect": [0, 60, 455, 340]}, "middle": {"app": "hvac", "rect": [455, 60, 455, 340]}}
        self.assertEqual(hand.rect_of(l, "hvac"), (455, 60, 455, 340))
        self.assertIsNone(hand.rect_of(l, "feeds"))


if __name__ == "__main__":
    unittest.main()
