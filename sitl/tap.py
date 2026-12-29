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


def drag(qmp, x0, y0, x1, y1, width=1280, height=400, steps=12):
    """A finger from x0, y0 to x1, y1 (a row of tabs pulled along), by the same tablet."""
    sx, sy = 0x7FFF / (width - 1), 0x7FFF / (height - 1)
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(10)
        s.connect(qmp)
        f = s.makefile("rw")
        f.readline()
        _q(f, {"execute": "qmp_capabilities"})

        def at(x, y, btn=None):
            ev = [{"type": "abs", "data": {"axis": "x", "value": int(x * sx)}}, {"type": "abs", "data": {"axis": "y", "value": int(y * sy)}}]
            if btn is not None:
                ev.append({"type": "btn", "data": {"down": btn, "button": "left"}})
            _q(f, {"execute": "input-send-event", "arguments": {"events": ev}})

        at(x0, y0)
        at(x0, y0, True)
        for i in range(1, steps + 1):
            time.sleep(0.03)
            at(x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps)
        time.sleep(0.05)
        at(x1, y1, False)


if __name__ == "__main__":
    a = sys.argv[1:]
    tap(a[0], float(a[1]), float(a[2]), *(int(v) for v in a[3:5]))
