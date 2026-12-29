"""A hand on the guest's screen: a tap at x, y of its framebuffer, by QEMU's own monitor (its HID tablet, absolute).

    python3 tap.py QMP_SOCK X Y [WIDTH HEIGHT]        (default 1280 400: the car's screen)

run.py uses tap() for a setup's screen (Home, as a person presses it).
"""
import json
import socket
import sys
import time


def _q(f, cmd):
    f.write(json.dumps(cmd) + "\n")
    f.flush()
    while True:
        line = f.readline()
        if not line:
            raise OSError("the monitor closed")
        if line.strip():
            d = json.loads(line)
            if "return" in d or "error" in d:
                if "error" in d:
                    raise OSError(d["error"].get("desc", "qmp"))
                return d["return"]


def tap(qmp, x, y, width=1280, height=400):
    ax, ay = int(x * 0x7FFF / (width - 1)), int(y * 0x7FFF / (height - 1))
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(10)
        s.connect(qmp)
        f = s.makefile("rw")
        f.readline()
        _q(f, {"execute": "qmp_capabilities"})
        move = [{"type": "abs", "data": {"axis": "x", "value": ax}}, {"type": "abs", "data": {"axis": "y", "value": ay}}]
        _q(f, {"execute": "input-send-event", "arguments": {"events": move}})
        for down in (True, False):
            time.sleep(0.08)
            _q(f, {"execute": "input-send-event",
                   "arguments": {"events": move + [{"type": "btn", "data": {"down": down, "button": "left"}}]}})


if __name__ == "__main__":
    a = sys.argv[1:]
    tap(a[0], float(a[1]), float(a[2]), *(int(v) for v in a[3:5]))
