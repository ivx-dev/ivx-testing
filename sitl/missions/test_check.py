#!/usr/bin/env python3
"""python3 -I sitl/missions/test_check.py: check.py on made-up plugins and missions. Each fault is put into a mission that
is right, and has to be refused by its own words; the mission without it passes (the control of all of them)."""
import copy
import pathlib
import sys
import tempfile
import unittest

import yaml

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import check  # noqa: E402

LAMP = {"plugin.yaml": {"name": "lamp", "attention": {"lamp_on": {"which": {"left lamp": "lamps", "bell": "none"}}},
                        "view": {"menu": {"items": [{"id": "lamps", "items": [{"id": "left"}]}]}}},
        "nina/tools.yaml": {"state": {"request": "LampNow", "reply": "LampState"}, "tools": [
            {"name": "lamp_now", "request": "LampNow"},
            {"name": "lamp_list", "request": "LampList"},
            {"name": "lamp_on", "request": "LampOn", "fields": {"which": {}, "level": {}}, "sent": {}}]},
        "nina/rules/intent.yaml": {"verbs": [{"verb": "LAMP_ON"}]}}
HORN = {"plugin.yaml": {"name": "horn", "attention": "none"},
        "nina/tools.yaml": {"state": {"request": "HornNow"}, "tools": [{"name": "horn_blow", "request": "HornBlow"}]},
        "nina/rules/intent.yaml": {"verbs": [{"verb": "HORN_BLOW"}]}}

GOOD = {"id": "lamp-left", "say": ["Switch the left lamp on."], "setup": {"screen": {"shows": "home"}},
        "expect": {"calls": [{"tool": "lamp_on", "args": {"which": "^left lamp$"}, "status": ["done", "sent"], "times": 1}],
                   "screen": {"attends": "lamp/lamps"}, "said": r"\w"},
        "tags": ["sunny", "plugin:lamp"]}
CONTROL = {"id": "lamp-control", "say": ["I like lamps."], "expect": {"said": r"\w"}, "never": {"tool": "^lamp_"},
           "tags": ["control", "plugin:lamp"]}


class Check(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.at = pathlib.Path(self.dir.name)
        self.plugin("lamp", LAMP)
        self.plugin("horn", HORN)
        self.plugin("template", {"plugin.yaml": "name: @PACKAGE@\n"})

    def plugin(self, name, files, under="plugins"):
        for file, what in files.items():
            path = self.at / under / name / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(what if isinstance(what, str) else yaml.safe_dump(what))

    def wrong(self, *missions, text=None, plugins=("plugins",)):
        folder = self.at / "missions"
        folder.mkdir(exist_ok=True)
        (folder / "lamp.yaml").write_text(text or yaml.safe_dump(list(copy.deepcopy(missions))))
        return check.check([self.at / p for p in plugins], folder)[0]

    def refused(self, words, change, base=GOOD):
        self.assertEqual(self.wrong(base), [])            # the control: without the fault it passes
        m = copy.deepcopy(base)
        change(m)
        found = self.wrong(m)
        self.assertEqual(len(found), 1, found)
        self.assertIn(words, found[0])

    def call(self, **what):
        return lambda m: m["expect"]["calls"][0].update(what)

    def test_right_ones_pass(self):
        self.assertEqual(self.wrong(GOOD, CONTROL), [])

    def test_a_tool_that_nobody_declares(self):
        self.refused("lamp_dim: no plugin here declares", self.call(tool=["lamp_on", "lamp_dim"]))

    def test_an_argument_that_it_does_not_have(self):
        self.refused("lamp_on: it has no argument 'colour'", self.call(args={"which": "left lamp", "colour": "red"}))

    def test_an_adapter_field_that_nobody_knows(self):
        self.refused("'trunk_lid' was unexpected", lambda m: m["expect"].update(vehicle={"trunk_lid": "open"}))
        self.refused("'mirror' was unexpected", lambda m: m["expect"].update(mirror={"left": "open"}))
        self.refused("'ajar' is not one of", lambda m: m["setup"].update(vehicle={"trunk": "ajar"}))

    def test_an_id_twice(self):
        self.assertIn("this id is in lamp.yaml already", "".join(self.wrong(GOOD, GOOD)))

    def test_the_log_says_why(self):
        line = {"by": "log", "of": "lamp", "has": "on", "why": "it has no view and no state"}
        with_log = {**GOOD, "expect": {**GOOD["expect"], "log": [line]}}
        self.refused("'why' is a required property", lambda m: m["expect"]["log"][0].pop("why"), with_log)

    def test_a_never_that_nothing_can_break(self):
        self.refused("no tool has such a name", lambda m: m.update(never={"tool": "^lamb_"}), CONTROL)

    def test_a_control_without_a_never(self):
        self.refused("must never be called", lambda m: m.pop("never"), CONTROL)

    def test_expected_and_never(self):
        self.refused("expected, and never", lambda m: m.update(never={"tool": "^lamp_"}))

    def test_a_status_it_never_ends_with(self):
        self.refused("a deed never ends with ok", lambda m: m["expect"].update(
            calls=[{"tool": "lamp_on", "status": "ok"}], screen={"shows": "lamp"}))
        self.refused("may only have taken it", self.call(status="done"))
        read = {**GOOD, "expect": {"calls": [{"tool": "lamp_list", "status": "ok"}]}}
        self.refused("it only reads", self.call(status="done"), read)

    def test_a_state_that_she_is_told_anyway(self):
        now = {**GOOD, "expect": {"calls": [{"tool": "lamp_now", "status": "ok", "or_known": True}], "said": "left"}}
        self.refused("or_known: true", lambda m: m["expect"]["calls"][0].pop("or_known"), now)
        self.refused("`said` has to tell", lambda m: m["expect"].pop("said"), now)
        self.refused("not the state that she is told", self.call(tool="lamp_list"), now)

    def test_the_page_that_the_deed_brings(self):
        self.refused("the deed brings lamp/lamps", lambda m: m["expect"].pop("screen"))
        self.refused("the deed brings lamp ", lambda m: m["expect"]["calls"][0]["args"].update(which="right lamp"))
        self.refused("the deed brings none", lambda m: m["expect"]["calls"][0]["args"].update(which="bell"))
        horn = {**GOOD, "expect": {"calls": [{"tool": "horn_blow", "status": "done"}], "screen": {"attends": "none"}}}
        self.refused("the deed brings none", lambda m: m["expect"]["screen"].update(attends="horn"), horn)

    def test_of_two_deeds_either_page(self):
        both = copy.deepcopy(GOOD)
        both["expect"]["calls"].append({"tool": "horn_blow", "status": "done"})
        self.refused("the deed brings lamp/lamps", lambda m: m["expect"]["screen"].update(attends="none"), both)

    def test_a_refused_deed_brings_nothing(self):
        m = copy.deepcopy(GOOD)
        m["expect"]["calls"][0]["status"] = "refused"
        del m["expect"]["screen"]
        self.assertEqual(self.wrong(m), [])

    def test_a_view_or_a_plugin_that_is_not_there(self):
        self.refused("lamp/lights: no plugin here", lambda m: m["setup"]["screen"].update(shows="lamp/lights"))
        self.refused("radio: no plugin here", lambda m: m["expect"].update(sound={"plays": "radio"}))
        self.refused("radio: no plugin here", lambda m: m["say"].insert(0, {"text": "On.", "until": {"sound": {"plays": "radio"}}}))
        self.refused("lamp/lamps/right: no plugin here", lambda m: m["setup"]["screen"].update(shows="lamp/lamps/right"),
                     {**GOOD, "setup": {"screen": {"shows": "lamp/lamps/left"}}})
        self.refused("radio: no plugin here", lambda m: m["expect"].update(market={"installed": ["lamp", "radio"]}))
        self.refused("radio: no plugin here", lambda m: m["expect"]["screen"].update(item={"of": "radio", "text": "On"}))
        self.refused("plugin:radio: no such plugin", lambda m: m["tags"].append("plugin:radio"))

    def test_a_turn_beyond_the_last(self):
        self.refused("turn 2 of 1", self.call(turn=2))

    def test_no_regular_expression(self):
        self.refused("no regular expression", lambda m: m["expect"].update(said="(lamp"))
        self.refused("no regular expression", self.call(args={"which": "^left lamp$", "level": "(one"}))
        self.refused("no regular expression", lambda m: m.update(never={"tool": "(lamp"}), CONTROL)

    def test_a_key_twice(self):
        text = "- id: lamp-left\n  say: [On.]\n  expect: {said: a}\n  expect: {said: b}\n  tags: [sunny]\n"
        self.assertIn("'expect' stands here twice", self.wrong(text=text)[0])
        self.assertEqual(self.wrong(text=text.replace("  expect: {said: a}\n", "")), [])

    def test_what_the_plugins_declare_twice(self):
        self.plugin("lamp", LAMP, "more/plugins")
        self.assertIn("a second plugin lamp", "".join(self.wrong(GOOD, plugins=("plugins", "more"))))
        self.plugin("horn", {**HORN, "plugin.yaml": {"name": "whistle"}})
        self.plugin("horn", HORN, "third")
        self.assertIn("horn_blow: declared by whistle and by horn", "".join(self.wrong(GOOD, plugins=("plugins", "third"))))

    def test_a_folder_without_a_plugin(self):
        with self.assertRaises(FileNotFoundError):
            self.wrong(GOOD, plugins=("plugins", "missions"))

    def test_no_missions(self):
        (self.at / "none").mkdir()
        self.assertIn("no missions", check.check([self.at / "plugins"], self.at / "none")[0][0])


class AnyOf(unittest.TestCase):
    """{any_of: [sets]}: one set all there is enough (one call for all the windows, or one for each); the judge and
    the check both read every call of every set. CONTROL: a set half there is not enough."""

    def test_one_set_is_enough(self):
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
        import run
        want = {"any_of": [[{"tool": "t", "args": {"o": "^all$"}, "status": "done"}],
                           [{"tool": "t", "args": {"o": "^a$"}, "status": "done"}, {"tool": "t", "args": {"o": "^b$"}, "status": "done"}]]}
        call = lambda o: {"tool": "t", "args": {"o": o}, "status": "done", "turn": 1}
        self.assertEqual(run.judge_calls(want, [call("all")]), [])
        self.assertEqual(run.judge_calls(want, [call("a"), call("b")]), [])
        self.assertTrue(run.judge_calls(want, [call("a")]), "CONTROL: half a set")
        self.assertEqual(len(check.all_calls({"calls": want})), 3)


class Words(unittest.TestCase):
    """A model's own spaces and apostrophes match a mission's plain ones. CONTROL: other words still do not."""

    def test_model_spaces(self):
        sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
        import run
        self.assertTrue(run.fits("swiss jazz", "The radio is playing Radio\u202fSwiss\u202fJazz."))
        self.assertTrue(run.fits("it's", "It\u2019s the Swiss Jazz station."))
        self.assertFalse(run.fits("swiss jazz", "Radio Paradise"), "CONTROL")


if __name__ == "__main__":
    unittest.main()
