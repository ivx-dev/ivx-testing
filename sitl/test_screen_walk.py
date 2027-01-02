"""screen_walk.walk over a made-up top bar (no guest): a tab that one long drag hides under the pinned Home is still reached."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import screen_walk  # noqa: E402


class Bar:
    """As trial 8 showed it: Home pinned at x 0-120 with its fade to 175, the clock from 900; tabs by (app, left, width) at rest; any drag flings
    the bar to its end (SHIFT px), where the tab at the rest's right edge stands under Home."""
    SHIFT = 760

    def __init__(self, tabs):
        self.tabs, self.shift, self.open = tabs, 0, None

    def tab_at(self, x):
        if x < 175 or x >= 900:   # Home and its fade take the taps to 175 (trial 8: "leos" showed there and did not open)
            return None
        for app, left, width in self.tabs:
            if left - self.shift <= x < left - self.shift + width:
                return app
        return None


class Stand:
    def __init__(self, bar):
        self.bar = bar

    def set_screen(self, want, run_dir):
        self.bar.shift, self.bar.open = 0, None

    def layout(self):
        return {"left": {"app": self.bar.open}, "middle": {"app": "home"}}

    def picture(self, path, run_dir):
        pass


def walked(apps, monkeypatch):
    bar = Bar(apps)
    def drag(q, x1, y1, x2, y2):
        bar.shift = Bar.SHIFT
    def tap(q, x, y):
        bar.open = bar.tab_at(x) or bar.open
    monkeypatch.setattr(screen_walk.tap, "drag", drag)
    monkeypatch.setattr(screen_walk.tap, "tap", tap)
    monkeypatch.setattr(screen_walk.time, "sleep", lambda s: None)
    return screen_walk.walk(Stand(bar), pathlib.Path("/nonexistent/qmp.sock"), pathlib.Path("/nonexistent"))


TABS = [("navigation", 130, 110), ("web-radio", 250, 100), ("weather", 360, 120), ("hvac", 490, 110), ("cabin", 610, 110),
        ("feeds", 730, 105), ("videos", 845, 100), ("agenda", 955, 110), ("car-manual", 1075, 100), ("diagnostics", 1185, 120),
        ("narration", 1315, 150), ("settings", 1475, 120)]


def test_every_tab_of_a_long_bar_is_reached(monkeypatch):
    assert sorted(walked(TABS, monkeypatch)) == sorted(t[0] for t in TABS)


class PhonelessStand:
    """A stand that was never given a phone: as run.Stand, phone_connected needs phone_up first."""
    def __init__(self):
        self.calls = []

    def phone_up(self, standins, folder):
        self.calls.append("up")
        self.phone_bus = "unix:path=/nonexistent"

    def phone_connected(self):
        self.phone_bus          # AttributeError without phone_up, as on 2 Jan
        self.calls.append("connected")


def test_the_phone_is_brought_up_before_it_is_linked_and_not_tried_without_its_stand_ins():
    s = PhonelessStand()
    assert screen_walk.link_phone(s, "", pathlib.Path("/nonexistent")).startswith("not linked")
    assert s.calls == []
    assert screen_walk.link_phone(s, "/nonexistent/standins", pathlib.Path("/nonexistent")) == "the stand's phone linked first"
    assert s.calls == ["up", "connected"]
