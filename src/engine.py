"""The gesture state machine: 3-finger touch -> synthetic mouse drag."""
import ctypes
import math
import threading
import time

import win32api as wa

LEFTDOWN = wa.MOUSEEVENTF_LEFTDOWN
LEFTUP = wa.MOUSEEVENTF_LEFTUP

IDLE = "idle"
ARMED = "armed"          # enough fingers down, drag not started yet
DRAGGING = "dragging"
LOCKED = "locked"        # drag_lock: button held, waiting for the next tap
LOCK_ARM = "lock_arm"    # drag_lock: fingers down again


class Engine(object):
    def __init__(self, settings, log):
        self.s = settings
        self.log = log
        self.lock = threading.RLock()
        self.state = IDLE
        self.contacts = []
        self.count = 0
        self.last_report = 0.0
        self.drag_count = 0
        self.started_at = time.time()
        self.x_range = (0, 1)
        self.y_range = (0, 1)
        self.scale = (1.0, 1.0)
        self.dragging = False
        self.last_move_error = ""
        self._anchor = None
        self._cursor_start = None
        self._pos = None
        self._armed_at = 0.0
        self._lock_arm_at = 0.0
        self._moved = 0.0
        self._button_down = False
        self._refresh_scales()

    # ------------------------------------------------------------- geometry
    def set_pad_ranges(self, x_range, y_range):
        with self.lock:
            self.x_range = x_range if x_range[1] > x_range[0] else (0, 1)
            self.y_range = y_range if y_range[1] > y_range[0] else (0, 1)
            self._refresh_scales()

    def _refresh_scales(self):
        vx, vy, vw, vh = wa.virtual_screen()
        xr = max(1, self.x_range[1] - self.x_range[0])
        yr = max(1, self.y_range[1] - self.y_range[0])
        self.scale = (
            (vw / float(xr)) * float(self.s.get("speed", 1.6)),
            (vh / float(yr)) * float(self.s.get("speed_y", 1.3)),
        )

    # ----------------------------------------------------------------- input
    def on_report(self, contacts, count):
        now = time.time()
        s = self.s
        with self.lock:
            self.contacts = contacts
            self.count = count
            self.last_report = now
            if not s.get("enabled", True) or s.get("paused", False):
                # Always reset, not just when the button is down: an ARMED
                # state left over from before disabling would otherwise
                # resume with a stale anchor/timestamp on re-enable.
                if self.state != IDLE or self._button_down:
                    self._release()
                return
            need = int(s.get("fingers", 3))
            n = count
            if self.state == IDLE:
                if n >= need:
                    if s.get("ignore_when_pressed", True) and self._hardware_button_down():
                        return
                    self._refresh_scales()
                    self.state = ARMED
                    self._armed_at = now
                    self._anchor = self._centroid()
                    self._moved = 0.0
            elif self.state == ARMED:
                if n < need:
                    dur = now - self._armed_at
                    self.state = IDLE
                    self._maybe_tap(dur)
                else:
                    c = self._centroid()
                    if c and self._anchor:
                        # _moved is compared against a px threshold in
                        # _maybe_tap, so track screen px, not raw pad units.
                        self._moved = max(self._moved, self._screen_delta(c))
                        if self._screen_delta(c) >= float(s.get("threshold", 4)):
                            self._begin_drag(c)
            elif self.state == DRAGGING:
                if n < need:
                    if s.get("drag_lock", False):
                        self.state = LOCKED
                        self.log.debug(self.log.t("拖拽已锁定"))
                    else:
                        self._release()
                else:
                    self._apply_move()
            elif self.state == LOCKED:
                if n >= need:
                    self.state = LOCK_ARM
                    self._lock_arm_at = now
                    self._anchor = self._centroid()
            elif self.state == LOCK_ARM:
                if n < need:
                    dur = now - self._lock_arm_at
                    if dur < 0.45:
                        self._release()
                    else:
                        self.state = LOCKED
                else:
                    c = self._centroid()
                    if c and self._anchor and self._screen_delta(c) >= float(s.get("threshold", 4)):
                        # Re-base at the locked position; without this the
                        # cursor snaps back to the original drag start.
                        if self._pos is not None:
                            self._cursor_start = (self._pos[0], self._pos[1])
                        self._anchor = c
                        self.state = DRAGGING

    def _screen_delta(self, c):
        if not self._anchor:
            return 0.0
        dx = (c[0] - self._anchor[0]) * self.scale[0]
        dy = (c[1] - self._anchor[1]) * self.scale[1]
        return math.hypot(dx, dy)

    def _centroid(self):
        if not self.contacts:
            return None
        sx = sum(p[0] for p in self.contacts) / float(len(self.contacts))
        sy = sum(p[1] for p in self.contacts) / float(len(self.contacts))
        return (sx, sy)

    def _hardware_button_down(self):
        # 0x01 = VK_LBUTTON, 0x02 = VK_RBUTTON
        for vk in (0x01, 0x02):
            if wa.user32.GetAsyncKeyState(vk) & 0x8000:
                return True
        return False

    # ------------------------------------------------------------------ drag
    def _begin_drag(self, centroid):
        self._cursor_start = wa.get_cursor()
        self._pos = [float(self._cursor_start[0]), float(self._cursor_start[1])]
        self._anchor = centroid
        wa.mouse_flags(LEFTDOWN)
        self._button_down = True
        self.dragging = True
        self.state = DRAGGING
        self.drag_count += 1
        self.log.debug(self.log.t("拖动开始于 {0}", self._cursor_start))

    def _apply_move(self):
        c = self._centroid()
        if not c or not self._anchor or not self._pos:
            return
        vx, vy, vw, vh = wa.virtual_screen()
        sx = -self.scale[0] if self.s.get("invert_x") else self.scale[0]
        sy = -self.scale[1] if self.s.get("invert_y") else self.scale[1]
        tx = self._cursor_start[0] + (c[0] - self._anchor[0]) * sx
        ty = self._cursor_start[1] + (c[1] - self._anchor[1]) * sy
        # stay glued to the edge without losing travel: re-base the anchor
        if tx < vx:
            self._anchor = (self._anchor[0] - (vx - tx) / sx, self._anchor[1])
            tx = vx
        elif tx > vx + vw - 1:
            self._anchor = (self._anchor[0] + (tx - (vx + vw - 1)) / sx, self._anchor[1])
            tx = vx + vw - 1
        if ty < vy:
            self._anchor = (self._anchor[0], self._anchor[1] - (vy - ty) / sy)
            ty = vy
        elif ty > vy + vh - 1:
            self._anchor = (self._anchor[0], self._anchor[1] + (ty - (vy + vh - 1)) / sy)
            ty = vy + vh - 1
        alpha = max(0.12, min(1.0, float(self.s.get("smoothing", 0.55))))
        self._pos[0] += (tx - self._pos[0]) * alpha
        self._pos[1] += (ty - self._pos[1]) * alpha
        wa.move_absolute(int(round(self._pos[0])), int(round(self._pos[1])))

    def _release(self):
        if self._button_down:
            wa.mouse_flags(LEFTUP)
            self._button_down = False
            self.log.debug(self.log.t("拖动结束"))
        self.dragging = False
        self.state = IDLE
        self._anchor = None
        self._pos = None

    def _maybe_tap(self, duration):
        if duration > 0.4 or self._moved > float(self.s.get("threshold", 4)) * 1.5:
            return
        action = self.s.get("tap_action", "none")
        if action in ("middle", "right", "left"):
            wa.click(action)
            self.log.debug(self.log.t("轻触动作: {0}", action))

    # ------------------------------------------------------------- lifecycle
    def tick(self):
        with self.lock:
            now = time.time()
            timeout = float(self.s.get("report_timeout", 0.28))
            if self.contacts and now - self.last_report > timeout:
                self.contacts = []
                self.count = 0
                # LOCKED is meant to hold the button after fingers lift;
                # a lost lift packet must not kill it after 0.28s.
                if self.state in (ARMED, DRAGGING, LOCK_ARM):
                    self._release()
            if (not self.s.get("enabled", True) or self.s.get("paused", False)) and self.state != IDLE:
                self.contacts = []
                self.count = 0
                self._release()

    def force_release(self):
        with self.lock:
            self._release()

    def snapshot(self):
        with self.lock:
            return {
                "state": self.state,
                "contacts": list(self.contacts),
                "count": self.count,
                "drag_count": self.drag_count,
                "button_down": self._button_down,
                "x_range": self.x_range,
                "y_range": self.y_range,
                "scale": self.scale,
                "pos": list(self._pos) if self._pos else None,
                "uptime": time.time() - self.started_at,
                "enabled": bool(self.s.get("enabled", True)) and not self.s.get("paused", False),
            }
