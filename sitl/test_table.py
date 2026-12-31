"""table.py's page, from report folders as run.py leaves them (no guest)."""
import json
import pathlib
import tempfile

import table


def report(out, f, missions, ran=()):
    d = out / f / "20261231-101010"
    d.mkdir(parents=True)
    (d / "report.json").write_text(json.dumps({"build": "b", "missions": missions}))
    for m in ran:
        (d / m / "run-1").mkdir(parents=True)


def test_page_counts_and_folders():
    with tempfile.TemporaryDirectory() as t:
        out = pathlib.Path(t)
        report(out, "a", [{"id": "a-1", "verdict": "green", "runs": ["green"] * 3},
                          {"id": "a-2", "verdict": "red", "runs": ["red", "red", "green"], "faults": ["calls: got no call"]},
                          {"id": "a-3", "verdict": "not run yet", "why": "no adapter reads x"}], ran=["a-2"])
        report(out, "b", [{"id": "b-1", "verdict": "unsteady (stand: model x1)", "runs": ["red", "green", "stand: model"]}],
               ran=["b-1"])
        total = table.page(out, ["a", "b", "c"], "b", {"c": "not run: load above 25"})
        text = (out / "table.md").read_text()
        assert total == {"green": 1, "unsteady": 1, "red": 1, "not run": 1}
        assert "| a | 1 | 0 | 1 | 1 |" in text and "| b | 0 | 1 | 0 | 0 |" in text
        assert "| c | – | – | – | – |   not run: load above 25" in text
        assert "  a/20261231-101010/a-2" in text and "  b/20261231-101010/b-1" in text
        assert "a-3" in text and "a/20261231-101010/a-3" not in text   # never ran: no folder named
        assert "a-1" not in text   # green missions are counted, not listed


def test_controls_must_be_red():
    with tempfile.TemporaryDirectory() as t:
        out = pathlib.Path(t)
        report(out, "a", [{"id": "a-1", "verdict": "green", "runs": ["green"] * 3}])
        report(out, "controls", [{"id": "control-x", "verdict": "red", "runs": ["red"] * 3},
                                 {"id": "control-y", "verdict": "green", "runs": ["green"] * 3}])
        total = table.page(out, ["a"], "b", {}, controls=True)
        text = (out / "table.md").read_text()
        assert total["controls not red"] == 1
        assert "- red, as it must: control-x" in text and "- NOT RED: the stand reads nothing: control-y" in text
