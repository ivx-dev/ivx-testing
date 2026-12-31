"""vss.py's record lines from KUKSA's own messages (no broker). kuksa is in ivxemu's Python, which has no pytest:
there run it as a script (python test_vss.py); under pytest elsewhere it is skipped."""
try:
    from kuksa.val.v2 import types_pb2, val_pb2
except ImportError:   # not ivxemu's Python
    import pytest
    pytest.skip("no kuksa here: run with ivxemu's Python as a script", allow_module_level=True)

import pathlib  # noqa: E402
import sys  # noqa: E402

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # run with -I as a script
import vss  # noqa: E402


def test_rows_from_a_subscription_message():
    m = val_pb2.SubscribeResponse()
    m.entries["Vehicle.Body.Trunk.Rear.IsOpen"].value.bool = True
    m.entries["Vehicle.Speed"].value.float = 12.5
    m.entries["Vehicle.Cabin.Door.Row1.DriverSide.Window.Position"].CopyFrom(types_pb2.Datapoint())   # no value yet
    assert vss.rows(m.entries, 7.0) == [
        {"t": 7.0, "path": "Vehicle.Body.Trunk.Rear.IsOpen", "value": True},
        {"t": 7.0, "path": "Vehicle.Cabin.Door.Row1.DriverSide.Window.Position", "value": None},
        {"t": 7.0, "path": "Vehicle.Speed", "value": 12.5}]


if __name__ == "__main__":
    test_rows_from_a_subscription_message()
    print("1 passed")
