"""Settings persistence (JSON in %APPDATA%\\MacDrag)."""
import json
import math
import os
import sys

APP_NAME = "MacDrag"
APP_DIR = os.path.join(os.environ.get("APPDATA", os.path.expanduser("~")), APP_NAME)
SETTINGS_PATH = os.path.join(APP_DIR, "settings.json")
LOG_PATH = os.path.join(APP_DIR, "log.txt")

DEFAULTS = {
    "enabled": True,
    "fingers": 3,              # how many fingers start a drag
    "speed": 1.6,              # horizontal multiplier
    "speed_y": 1.3,            # vertical multiplier
    "smoothing": 0.55,         # 0.15 = very smooth, 1.0 = raw
    "threshold": 4,            # screen px of travel before the drag starts
    "drag_lock": False,        # keep dragging after fingers lift
    "tap_action": "none",      # none / middle / right
    "report_timeout": 0.28,    # seconds without reports => fingers lifted
    "ignore_when_pressed": True,   # do nothing while a hardware button is down
    "invert_x": False,
    "invert_y": False,
    "startup": False,
    "paused": False,
    "window_size_dip": "",
    "language": "zh-CN",
    "theme": "dark",             # dark / light / system
    "backdrop_blur": True,       # real DWM blur behind the window
    # How much of the blurred desktop is allowed to show, 0.0-1.0.  Not a blur
    # radius: the accent policy has no such field, and its GradientColor was
    # measured to be ignored outright on this build (tools/probe_tint_bytes.py).
    # What this does control is how much of our own page is painted over the
    # blur, which is what the eye reads as blur strength.
    "backdrop_strength": 0.6,
    "glass_material": "clear",
    "reduced_motion": False,
    "disable_refraction": False,
}


def ensure_dir():
    os.makedirs(APP_DIR, exist_ok=True)


_RANGES = {
    "fingers": (2, 5),
    "speed": (0.1, 10.0),
    "speed_y": (0.1, 10.0),
    "smoothing": (0.01, 1.0),
    "threshold": (0, 200),
    "report_timeout": (0.05, 5.0),
    "backdrop_strength": (0.0, 1.0),
}
_ENUMS = {
    "tap_action": ("none", "middle", "right", "left"),
    "theme": ("dark", "light", "system"),
}


def _clean(key, value):
    default = DEFAULTS[key]
    if isinstance(default, bool):
        return value if isinstance(value, bool) else default
    if isinstance(default, (int, float)):
        # bool is an int subclass: fingers=true must not become 1.
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return default
        if not math.isfinite(value):
            return default
        lo, hi = _RANGES.get(key, (None, None))
        if lo is not None:
            value = min(hi, max(lo, value))
        return int(value) if isinstance(default, int) else float(value)
    if isinstance(default, str):
        if not isinstance(value, str):
            return default
        allowed = _ENUMS.get(key)
        if allowed is not None and value not in allowed:
            return default
        return value
    return value if isinstance(value, type(default)) else default


def _reject_constant(name):
    raise ValueError("non-standard JSON constant: %s" % name)


def load():
    ensure_dir()
    data = dict(DEFAULTS)
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8-sig") as f:
            stored = json.load(f, parse_constant=_reject_constant)
        if isinstance(stored, dict):
            for k in DEFAULTS:
                if k in stored:
                    data[k] = _clean(k, stored[k])
    except Exception:
        pass
    return data


def save(data):
    ensure_dir()
    tmp = SETTINGS_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False, allow_nan=False)
        os.replace(tmp, SETTINGS_PATH)
    except Exception:
        pass


class Logger(object):
    def __init__(self, path=LOG_PATH, verbose=False, language="zh-CN"):
        ensure_dir()
        self.path = path
        self.verbose = verbose
        self.language = language
        self.lines = []
        self._trim()

    def _trim(self):
        try:
            if os.path.getsize(self.path) > 512 * 1024:
                with open(self.path, "r", encoding="utf-8", errors="ignore") as f:
                    tail = f.readlines()[-500:]
                with open(self.path, "w", encoding="utf-8") as f:
                    f.writelines(tail)
        except Exception:
            pass

    def set_language(self, language):
        """Log lines follow the language the user picked."""
        self.language = language

    def t(self, key, *args):
        """Translate a log message into the current language."""
        from i18n import tr
        return tr(self.language, key, *args)

    def write(self, msg, level="info"):
        import time
        line = "[%s] %-5s %s" % (time.strftime("%H:%M:%S"), level.upper(), msg)
        self.lines.append(line)
        if len(self.lines) > 400:
            del self.lines[:100]
        try:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass

    def debug(self, msg):
        if self.verbose:
            self.write(msg, "debug")
