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
    assert vss.rows(m.entries, 7.0) == [(7.0, "Vehicle.Body.Trunk.Rear.IsOpen", True),
                                        (7.0, "Vehicle.Cabin.Door.Row1.DriverSide.Window.Position", None),
                                        (7.0, "Vehicle.Speed", 12.5)]


class _Refused(vss.grpc.RpcError):
    def code(self):
        return vss.grpc.StatusCode.UNAVAILABLE


class _Broker:
    """Actuates the doors and refuses the trunk's lock, as a broker with no provider for it would."""
    def Actuate(self, request, metadata, timeout):
        if request.signal_id.path.endswith("IsLocked"):
            raise _Refused()


def test_a_refused_actuation_is_named_by_its_code_and_the_rest_goes_on():
    vss.typed = lambda s, md, p, v: types_pb2.Value(bool=v == "true")
    done, failed = vss.actuate(_Broker(), (), ["Vehicle.Body.Trunk.Rear.IsLocked=false", "Vehicle.Body.Trunk.Rear.IsOpen=false"])
    assert done == ["Vehicle.Body.Trunk.Rear.IsOpen"]
    assert failed == {"Vehicle.Body.Trunk.Rear.IsLocked": "UNAVAILABLE"}


if __name__ == "__main__":
    test_rows_from_a_subscription_message()
    test_a_refused_actuation_is_named_by_its_code_and_the_rest_goes_on()
    print("2 passed")
