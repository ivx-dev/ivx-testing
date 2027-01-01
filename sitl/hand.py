"""Eyes and a hand on the car's screen, for level 3's scripted cases and level 4's tester: as a person sees and taps.

Eyes: a page's words. A QML page (most of the car's) is read by OCR: its own rectangle (IVI Core's layout) cut out of
the screen's picture, enlarged, grey, read by tesseract; each word keeps its box, in the screen's places. A web page
(weather, agenda, videos, timers, settings) can be read exactly by the debugging port (run.Stand.page_text) as well.
Matching is by words: case, accents' look-alikes and punctuation left out, so "21.5 °C" matches "21.5 C".
Hand: tap a word's middle, tap or drag at a place within a page's rectangle.

    python3 hand.py PICTURE.png [X Y W H]         the words OCR reads there, a line each with its box
"""
import pathlib
import re
import subprocess
import sys
import unicodedata

SCALE = 3          # enlarged before OCR: the car's letters are 12 to 16 px high
SCREEN = (0, 0, 1280, 400)


def norm(text):
    """Lower case, accents off, anything not a letter, digit, point, minus or plus made a space, a lone dash or point too."""
    t = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    t = re.sub(r"[^a-z0-9.\-+]+", " ", t)              # "+" stays: a button's one word
    t = re.sub(r"(?<!\S)[-.]+(?!\S)", " ", t)          # a lone dash or point: a separator the eyes read ("·" is "-")
    t = re.sub(r"\.(?=\s|$)", "", t)                    # a sentence's point; 21.5 keeps its own
    return re.sub(r"\s+", " ", t).strip(" .")


def words(picture, rect=SCREEN):
    """[(word, x, y, w, h)] in the screen's places, reading order, from the picture's rectangle rect (x, y, w, h)."""
    from PIL import Image, ImageOps
    x0, y0, w, h = (int(v) for v in rect)
    img = Image.open(picture).convert("L").crop((x0, y0, x0 + w, y0 + h))
    img = img.resize((w * SCALE, h * SCALE), Image.LANCZOS)
    if sum(img.resize((1, 1)).getdata()) < 128:      # light letters on dark: turned, tesseract reads dark on light
        img = ImageOps.invert(img)
    img = ImageOps.autocontrast(img)
    tmp = pathlib.Path(picture).with_suffix(".ocr.png")
    img.save(tmp)
    try:
        tsv = subprocess.run(["tesseract", str(tmp), "-", "--psm", "11", "tsv"], capture_output=True, text=True,
                             timeout=60, check=True).stdout
    finally:
        tmp.unlink()
    out = []
    for line in tsv.splitlines()[1:]:
        f = line.split("\t")
        if len(f) < 12 or not f[11].strip() or float(f[10]) < 30:
            continue
        bx, by, bw, bh = (int(v) / SCALE for v in f[6:10])
        out.append((f[11].strip(), x0 + bx, y0 + by, bw, bh))
    return rows(out)


def rows(ws):
    """Reading order: a word joins the row whose middle is within 0.6 of its height of its own; rows top down, each
    left to right (a word's top moves with its letters, its middle does not)."""
    out = []
    for w in sorted(ws, key=lambda t: t[2] + t[4] / 2):
        mid = w[2] + w[4] / 2
        if out and abs(mid - out[-1][0]) < 0.6 * max(w[4], 1):
            out[-1][1].append(w)
        else:
            out.append([mid, [w]])
    return [w for _, row in out for w in sorted(row, key=lambda t: t[1])]


def text(ws):
    return norm(" ".join(w for w, *_ in ws))


def has(ws, phrase):
    """Whether the words hold phrase, as whole words in that order."""
    p = norm(phrase)
    return bool(p) and f" {p} " in f" {text(ws)} "


def find(ws, phrase):
    """Where phrase's LAST word stands (x, y, its middle), or None: its words one after the other within one row; the
    words before it say which one ("21.0 +": the plus beside that temperature, "Tilt Open": the roof's Open)."""
    p = norm(phrase).split()
    toks = [(norm(w), x, y, bw, bh) for w, x, y, bw, bh in ws]
    toks = [t for t in toks if t[0]]
    for i in range(len(toks) - len(p) + 1):
        run = toks[i:i + len(p)]
        if [t[0] for t in run] == p and max(t[2] for t in run) - min(t[2] for t in run) < 10:
            last = run[-1]
            return last[1] + last[3] / 2, last[2] + last[4] / 2
    return None


def rect_of(layout, app):
    """The rectangle (x, y, w, h) in which app stands (left or middle), or None."""
    for pane in ("left", "middle"):
        p = layout.get(pane) or {}
        if p.get("app") == app and p.get("rect"):
            return tuple(p["rect"])
    return None


class Hand:
    """On one guest: its stand (run.Stand), its run folder (qmp.sock), where each page's tab is (level 3's walk)."""

    def __init__(self, stand, run_dir, places, pictures):
        import tap
        self.stand, self.run_dir, self.places, self.pictures = stand, str(run_dir), places, pathlib.Path(pictures)
        self.qmp = str(pathlib.Path(run_dir) / "qmp.sock")
        self.tap_ = tap
        self.shot = 0

    def home(self):
        return self.stand.set_screen({"shows": "home", "left": "none"}, self.run_dir)

    def open(self, app, bar_y=30):
        """As a hand does it: Home, the top bar dragged as often as the walk needed, its tab tapped; whether it stands.
        A second try when the first did not bring it (a tap during Home's own move is lost)."""
        return self._open(app, bar_y) or self._open(app, bar_y)

    def _open(self, app, bar_y):
        import time
        if app == "home":
            return not self.home() and bool(rect_of(self.stand.layout(), "home"))
        if app not in self.places:
            return False
        self.home()
        x, drags = self.places[app]
        for _ in range(drags):
            self.tap_.drag(self.qmp, 850, bar_y, 350, bar_y)
            time.sleep(0.6)
        self.tap_.tap(self.qmp, x, bar_y)
        for _ in range(8):
            time.sleep(0.5)
            if rect_of(self.stand.layout(), app):
                time.sleep(1.0)     # its first paint
                return True
        return False

    def picture(self, name):
        self.shot += 1
        return self.stand.picture(self.pictures / f"{self.shot:02d}-{name}.png", self.run_dir)

    def look(self, app, name=None):
        """The words of app's page as they stand now (OCR of its rectangle); [] when it does not stand."""
        r = rect_of(self.stand.layout(), app)
        if not r:
            return []
        return words(self.picture(name or app), r)

    def tap_words(self, app, phrase, ws=None):
        """Tap phrase where it stands on app's page; whether it was found."""
        import time
        ws = ws if ws is not None else self.look(app, f"{app}-before-tap")
        at = find(ws, phrase)
        if not at:                      # a second look: OCR over a busy picture misses a word now and then
            time.sleep(1)
            at = find(self.look(app, f"{app}-before-tap"), phrase)
        if at:
            self.tap_.tap(self.qmp, *at)
        return bool(at)

    def tap_at(self, app, dx, dy):
        """Tap at dx, dy within app's page (from its rectangle's top left); whether it stands."""
        r = rect_of(self.stand.layout(), app)
        if r:
            self.tap_.tap(self.qmp, r[0] + dx, r[1] + dy)
        return bool(r)


if __name__ == "__main__":
    rect = tuple(int(v) for v in sys.argv[2:6]) if len(sys.argv) >= 6 else SCREEN
    for w, x, y, bw, bh in words(sys.argv[1], rect):
        print(f"{x:6.0f} {y:5.0f} {bw:4.0f}x{bh:<3.0f} {w}")
