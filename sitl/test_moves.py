"""moves.py: a deed judged on the change after her words, from a record as vss.py record writes it (no guest)."""
import json
import tempfile

import moves

TRUNK, DOOR, TEMP = "Vehicle.Body.Trunk.Rear.IsOpen", "Vehicle.Cabin.Door.Row1.DriverSide.IsOpen", "Vehicle.Cabin.HVAC.AmbientAirTemperature"
DEEDS = {TRUNK, DOOR}


def rec(*rows):
    return [{"t": t, "path": p, "value": v} for t, p, v in rows]


def test_opened_after_her_words_is_hers():
    r = rec((1, TRUNK, False), (1, DOOR, False), (5, TRUNK, True))
    assert moves.judge(r, 3, {TRUNK: True}, DEEDS) == []


def test_open_already_is_not_hers():   # the CONTROL of a snapshot: a snapshot would call this green
    r = rec((1, TRUNK, True), (1, DOOR, False))
    f = moves.judge(r, 3, {TRUNK: True}, DEEDS)
    assert len(f) == 1 and "already" in f[0]


def test_opened_before_her_words_is_not_hers():
    r = rec((1, TRUNK, False), (2, TRUNK, True))
    assert "already" in moves.judge(r, 3, {TRUNK: True}, DEEDS)[0]


def test_the_same_value_sent_again_moves_nothing():   # the vehicle stand-in sends every value again every 3 s
    r = rec((1, TRUNK, False), (1, DOOR, False), (4, TRUNK, False), (4, DOOR, False), (5, TRUNK, True), (7, TRUNK, True), (7, DOOR, False))
    assert moves.judge(r, 3, {TRUNK: True}, DEEDS) == []


def test_open_already_and_sent_again_is_not_hers():
    r = rec((1, TRUNK, True), (4, TRUNK, True), (7, TRUNK, True))
    assert "already" in moves.judge(r, 3, {TRUNK: True}, DEEDS)[0]


def test_never_became_so():
    r = rec((1, TRUNK, False), (5, TRUNK, False))
    assert "did not become true" in moves.judge(r, 3, {TRUNK: True}, DEEDS)[0]


def test_what_moved_unasked_is_a_fault():
    r = rec((1, TRUNK, False), (1, DOOR, False), (5, TRUNK, True), (6, DOOR, True))
    f = moves.judge(r, 3, {TRUNK: True}, DEEDS)
    assert f == [f"vehicle: {DOOR} moved to true, not asked"]


def test_a_sensor_moving_by_itself_is_no_fault():
    r = rec((1, TRUNK, False), (1, TEMP, 20.0), (5, TRUNK, True), (6, TEMP, 21.5))
    assert moves.judge(r, 3, {TRUNK: True}, DEEDS) == []


def test_a_path_not_recorded_is_named():
    assert "not in the record" in moves.judge(rec((1, DOOR, False)), 3, {TRUNK: True}, DEEDS)[0]


def test_load_sorts_and_skips_other_lines():
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False) as f:
        f.write(json.dumps({"t": 5, "path": TRUNK, "value": True}) + "\n")
        f.write(json.dumps({"unknown": "Vehicle.No.Such"}) + "\n\n")
        f.write(json.dumps({"t": 1, "path": TRUNK, "value": False}) + "\n")
    assert [r["t"] for r in moves.load(f.name)] == [1, 5]


def test_readings_paths_as_the_car_reads_them():
    """run.py's reading of car-readings.yaml: places expanded, left_out and never_an_event (who sits where) not
    recorded. The car's own file when SITL_CAR_READINGS names it, else a small one of the same form."""
    import os
    import pathlib
    import run
    f = os.environ.get("SITL_CAR_READINGS")
    if f:
        p = run.readings_paths(f)
        assert len(p) == 23 and not any("{" in x or ".Seat." in x or x.startswith("Vehicle.Driver") for x in p)
        return
    with tempfile.TemporaryDirectory() as t:
        y = pathlib.Path(t) / "r.yaml"
        y.write_text("levels:\n  - {quality: temperature, sphere: here, path: Vehicle.Cabin.HVAC.AmbientAirTemperature}\n"
                     "going:\n  - {class: blowing, path: 'Vehicle.Cabin.HVAC.Station.{row}.{side}.FanSpeed', at: {row: [Row1, Row2], side: [Driver]}}\n"
                     "left_out: [Vehicle.Driver]\n"
                     "never_an_event:\n  - {path: 'Vehicle.Cabin.Seat.{row}.{side}.IsOccupied', why: no log}\n")
        assert run.readings_paths(y) == {"Vehicle.Cabin.HVAC.AmbientAirTemperature", "Vehicle.Cabin.HVAC.Station.Row1.Driver.FanSpeed",
                                         "Vehicle.Cabin.HVAC.Station.Row2.Driver.FanSpeed"}
