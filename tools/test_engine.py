"""Offline test of the gesture state machine (no hardware needed)."""
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))

import win32api as wa            # noqa: E402
import settings as cfg           # noqa: E402
from engine import Engine        # noqa: E402
from app import Backend          # noqa: E402

CALLS = []
CURSOR = [500, 400]


def fake_flags(flags, dx=0, dy=0, data=0):
    CALLS.append(("flags", flags))


def fake_move(x, y):
    CALLS.append(("move", x, y))


def fake_get_cursor():
    return (CURSOR[0], CURSOR[1])


def fake_click(btn):
    CALLS.append(("click", btn))


wa.mouse_flags = fake_flags
wa.move_absolute = fake_move
wa.get_cursor = fake_get_cursor
wa.click = fake_click
wa.user32.GetAsyncKeyState = lambda _vk: 0
wa.virtual_screen = lambda: (0, 0, 1920, 1080)
wa.MOUSEEVENTF_LEFTDOWN = 2
wa.MOUSEEVENTF_LEFTUP = 4

import engine as engine_mod       # noqa: E402
engine_mod.wa = wa

s = dict(cfg.DEFAULTS)
s.update({"fingers": 3, "threshold": 4, "speed": 1.6, "speed_y": 1.3,
          "smoothing": 1.0, "drag_lock": False})


class Log(object):
    verbose = True

    def t(self, key, *args):
        return key.format(*args) if args else key

    def write(self, m, level="info"):
        pass

    def debug(self, m):
        pass


def report(e, points, count=None):
    e.on_report(points, len(points) if count is None else count)


def fresh():
    CALLS[:] = []
    e = Engine(s, Log())
    e.set_pad_ranges((0, 3217), (0, 2097))
    return e


def check(name, cond, extra=""):
    print("%-42s %s %s" % (name, "OK " if cond else "FAIL", extra))
    return cond


ok = True

# ---- 1. three fingers, tiny move: must not start a drag
e = fresh()
report(e, [(1000, 1000), (1100, 1000), (1200, 1000)])
ok &= check("3 fingers -> armed", e.state == "armed", e.state)
report(e, [(1001, 1000), (1101, 1000), (1201, 1000)])
ok &= check("tiny move -> still armed", e.state == "armed", e.state)
ok &= check("no button yet", not any(c[0] == "flags" for c in CALLS))

# ---- 2. move past threshold: drag starts
report(e, [(1040, 1000), (1140, 1000), (1240, 1000)])
ok &= check("move past threshold -> dragging", e.state == "dragging", e.state)
ok &= check("left button down sent", ("flags", 2) in CALLS)
first_moves = [c for c in CALLS if c[0] == "move"]
ok &= check("no move before drag start", len(first_moves) == 0, str(len(first_moves)))

# ---- 3. further movement moves the cursor right
report(e, [(1140, 1000), (1240, 1000), (1340, 1000)])
moves = [c for c in CALLS if c[0] == "move"]
ok &= check("cursor moved", len(moves) > 0, str(moves[-3:]))
if moves:
    ok &= check("moved to the right", moves[-1][1] > CURSOR[0], str(moves[-1]))

# ---- 4. lift fingers -> release
before = len([c for c in CALLS if c[0] == "flags"])
report(e, [], 0)
flags = [c for c in CALLS if c[0] == "flags"]
ok &= check("release sends left up", flags and flags[-1] == ("flags", 4), str(flags[-2:]))
ok &= check("state back to idle", e.state == "idle", e.state)
ok &= check("drag counter incremented", e.drag_count == 1, str(e.drag_count))

# ---- 5. drag lock keeps the button down
e = fresh()
s["drag_lock"] = True
report(e, [(1000, 1000), (1100, 1000), (1200, 1000)])
report(e, [(1050, 1000), (1150, 1000), (1250, 1000)])
report(e, [], 0)
ok &= check("lock: stays dragging", e.state == "locked", e.state)
ok &= check("lock: button still down", e._button_down)
report(e, [(1000, 1000), (1100, 1000), (1200, 1000)])
report(e, [], 0)
ok &= check("lock: tap releases", not e._button_down and e.state == "idle",
            "%s down=%s" % (e.state, e._button_down))
s["drag_lock"] = False

# ---- 6. vertical movement maps upward correctly
e = fresh()
report(e, [(1000, 1000), (1100, 1000), (1200, 1000)])
report(e, [(1000, 1100), (1100, 1100), (1200, 1100)])
report(e, [(1000, 1160), (1100, 1160), (1200, 1160)])
moves = [c for c in CALLS if c[0] == "move"]
ok &= check("drag down -> cursor down", bool(moves) and moves[-1][2] > CURSOR[1], str(moves[-1:]))

# ---- 7. tap without movement triggers the tap action
s["tap_action"] = "middle"
e = fresh()
report(e, [(1000, 1000), (1100, 1000), (1200, 1000)])
report(e, [], 0)
ok &= check("3-finger tap -> middle click", ("click", "middle") in CALLS, str(CALLS))
s["tap_action"] = "none"

# ---- 8. stale reports release the drag (safety net)
e = fresh()
s["report_timeout"] = 0.05
report(e, [(1000, 1000), (1100, 1000), (1200, 1000)])
report(e, [(1050, 1000), (1150, 1000), (1250, 1000)])
time.sleep(0.09)
e.tick()
ok &= check("timeout releases drag", e.state == "idle" and not e._button_down, e.state)
s["report_timeout"] = 0.28

# ---- 9. backend merge logic (one contact per report)
class StubEngine(object):
    def __init__(self):
        self.calls = []

    def on_report(self, pts, count):
        self.calls.append((list(pts), count))


b = Backend.__new__(Backend)
b.engine = StubEngine()
b._frame = b._frame_source = b._done_scan = None
b._last_count = -1
b.log = Log()
a = (1, 100, 100, True)
c = (2, 200, 100, True)
d = (3, 300, 100, True)
b._accumulate([a], 2, 65535)
b._accumulate([c], 0, 65535)
ok &= check("two fingers across packets", b.engine.calls == [([(100, 100), (200, 100)], 2)])
b._accumulate([a], 3, 0)
b._accumulate([c], 0, 0)
ok &= check("incomplete three-finger scan is not published", len(b.engine.calls) == 1)
b._accumulate([d], 0, 0)
ok &= check("three fingers across packets", b.engine.calls[-1] == ([(100, 100), (200, 100), (300, 100)], 3))
b._accumulate([a], 2, 1)
b._accumulate([c], 0, 2)
ok &= check("stale continuation is not published", len(b.engine.calls) == 2)
b._accumulate([a], 2, 3)
b._accumulate([(2, 200, 100, False)], 0, 3)
ok &= check("lifted continuation counts toward frame but not gesture", b.engine.calls[-1] == ([(100, 100)], 1))
b._accumulate([], 0, 4)
ok &= check("empty scan clears contacts", b.engine.calls[-1] == ([], 0))

# ---- 10. hardware that declares more contacts than it sends packets for
b2 = Backend.__new__(Backend)
b2.engine = StubEngine()
b2._frame = b2._frame_source = b2._done_scan = None
b2._last_count = -1
b2.log = Log()
# Real capture: three fingers arrive as one packet per scan carrying count=3.
b2._accumulate([(0, 2567, 909, True)], 3, 28378)
b2._accumulate([(0, 2567, 909, True)], 3, 28458)
ok &= check("single-packet three-finger scan is published",
            len(b2.engine.calls) >= 1, str(b2.engine.calls))
ok &= check("declared finger count is kept",
            b2.engine.calls[-1][1] == 3, str(b2.engine.calls[-1]))
ok &= check("one coordinate is still reported",
            b2.engine.calls[-1][0] == [(2567, 909)], str(b2.engine.calls[-1][0]))
b2._accumulate([(0, 0, 0, False)], 0, 28538)
ok &= check("lift after single-packet frame clears contacts",
            b2.engine.calls[-1] == ([], 0), str(b2.engine.calls[-1]))

# A frame must not be lost if no further packet ever arrives.
b3 = Backend.__new__(Backend)
b3.engine = StubEngine()
b3._frame = b3._frame_source = b3._done_scan = None
b3._last_count = -1
b3.log = Log()
b3._accumulate([(0, 2567, 909, True)], 3, 28378)
import time as _t
_t.sleep(0.02)
b3.flush_stale()
ok &= check("stalled frame is flushed on timeout",
            b3.engine.calls and b3.engine.calls[-1][1] == 3, str(b3.engine.calls))

# ---- 11. the same single-packet hardware still drives a real drag
e = fresh()
e.on_report([(2567, 909)], 3)
ok &= check("single-packet 3 fingers -> armed", e.state == "armed", e.state)
e.on_report([(2700, 909)], 3)
ok &= check("single-packet move -> dragging", e.state == "dragging", e.state)
e.on_report([], 0)
ok &= check("single-packet lift -> released", e.state == "idle" and not e._button_down,
            "%s down=%s" % (e.state, e._button_down))

# ---- 12. drag-lock resume must not snap back to the original start
e = fresh()
s["drag_lock"] = True
report(e, [(1000, 1000), (1100, 1000), (1200, 1000)])
report(e, [(1500, 1000), (1600, 1000), (1700, 1000)])
report(e, [(1600, 1000), (1700, 1000), (1800, 1000)])
locked_x = e._pos[0]
report(e, [], 0)
ok &= check("lock resume: locked far from start", e.state == "locked" and locked_x > CURSOR[0] + 50,
            "%s x=%s" % (e.state, locked_x))
report(e, [(1000, 1000), (1100, 1000), (1200, 1000)])
report(e, [(1050, 1000), (1150, 1000), (1250, 1000)])
report(e, [(1060, 1000), (1160, 1000), (1260, 1000)])
moves = [c for c in CALLS if c[0] == "move"]
ok &= check("lock resume: cursor stays near locked spot",
            bool(moves) and moves[-1][1] > locked_x - 50, str(moves[-1:]))
report(e, [], 0)
report(e, [(1000, 1000), (1100, 1000), (1200, 1000)])
report(e, [], 0)
s["drag_lock"] = False

# ---- 13. disabling mid-arm clears stale state
e = fresh()
report(e, [(1000, 1000), (1100, 1000), (1200, 1000)])
s["enabled"] = False
report(e, [(1000, 1000), (1100, 1000), (1200, 1000)])
ok &= check("disable while armed -> idle", e.state == "idle", e.state)
s["enabled"] = True

# ---- 14. padding slot must not overwrite a pressed contact with same id
b4 = Backend.__new__(Backend)
b4.engine = StubEngine()
b4._frame = b4._frame_source = b4._done_scan = None
b4._last_count = -1
b4.log = Log()
b4._accumulate([(0, 100, 100, True), (0, 0, 0, False), (1, 200, 100, True)], 2, 7)
ok &= check("padding slot does not erase pressed contact",
            b4.engine.calls[-1] == ([(100, 100), (200, 100)], 2), str(b4.engine.calls))

# ---- 15. settings validation
ok &= check("settings: fingers=true rejected", cfg._clean("fingers", True) == cfg.DEFAULTS["fingers"])
ok &= check("settings: speed=0 clamped", cfg._clean("speed", 0) > 0)
ok &= check("settings: speed=NaN rejected", cfg._clean("speed", float("nan")) == cfg.DEFAULTS["speed"])
ok &= check("settings: int accepted for float", cfg._clean("speed", 2) == 2.0)
ok &= check("settings: bad enum rejected", cfg._clean("theme", "purple") == cfg.DEFAULTS["theme"])

print("\nRESULT:", "ALL PASS" if ok else "SOME FAILED")
sys.exit(0 if ok else 1)
