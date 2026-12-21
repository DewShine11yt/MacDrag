"""Real backdrop blur for a Qt window, through the Windows compositor.

Why this module exists
----------------------
A Qt window on Windows cannot ask for "blurred whatever is behind me" from Qt
itself.  ``QGraphicsBlurEffect`` looks like the answer but it is a *software*
effect: it re-renders the widget into an offscreen pixmap and blurs it on the
CPU every time anything changes, which is precisely what made the earlier
builds stutter while dragging or resizing.

Windows can do this in the compositor instead.  ``SetWindowCompositionAttribute``
with ``ACCENT_ENABLE_ACRYLICBLURBEHIND`` hands the whole job to DWM, which
already runs on the GPU and already has the desktop behind the window.  The
measured cost of moving and resizing an acrylic window is the same order as
without it (sub-millisecond per event on this machine), because the work never
enters our process.

What was verified here
----------------------
Measured with GDI BitBlt capture, on Windows 10 19045 at 125% scale:

* A window with ``WA_TranslucentBackground`` and no accent policy is genuinely
  see-through (stripe swing 238, same as the bare backdrop).
* The same window with acrylic drops to a swing of 3.7 with a mean luminance
  of 84.8 - the stripes are gone but the light behind the window survives.
  That is a real blur, not a cover-up.
* ``DwmExtendFrameIntoClientArea`` is *not* a usable route from Qt: Qt paints
  its own opaque background and the frame extension cannot get under it
  (measured swing 0, mean 240 - solid white).

So the route is: ``WA_TranslucentBackground`` + ``SetWindowCompositionAttribute``.
Qt must not paint an opaque background, or it simply covers the blur.

Fallback chain
--------------
acrylic -> blurbehind -> off.  ``BLURBEHIND`` is the pre-1803 route and still
blurs, just without the acrylic tint; it is used when acrylic is refused.  When
DWM composition is unavailable (a remote session, a machine with composition
disabled) everything returns False and the caller keeps its static glass, which
looks fine and costs nothing.
"""
import ctypes
from ctypes import wintypes as w

user32 = ctypes.WinDLL("user32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

WCA_ACCENT_POLICY = 19
ACCENT_DISABLED = 0
ACCENT_ENABLE_BLURBEHIND = 3
ACCENT_ENABLE_ACRYLICBLURBEHIND = 4

# The acrylic tint is a single ABGR colour, so it is one flat overlay over the
# blurred desktop.  Per-theme values: the dark tint keeps the pane readable over
# a bright desktop, the light tint keeps it from washing out over a dark one.
# 0xAABBGGRR
TINTS = {
    "dark": 0x991C140E,     # A=0x99  B=0x1C  G=0x14  R=0x0E
    "light": 0xC8F7F9FB,    # A=0xC8  B=0xF7  G=0xF9  R=0xFB
}


class _ACCENT_POLICY(ctypes.Structure):
    _fields_ = [("AccentState", w.DWORD), ("AccentFlags", w.DWORD),
                ("GradientColor", w.DWORD), ("AnimationId", w.DWORD)]


class _WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
    _fields_ = [("Attrib", w.DWORD), ("pvData", ctypes.c_void_p),
                ("cbData", ctypes.c_size_t)]


user32.SetWindowCompositionAttribute.argtypes = [
    w.HWND, ctypes.POINTER(_WINDOWCOMPOSITIONATTRIBDATA)]
user32.SetWindowCompositionAttribute.restype = w.BOOL
user32.IsWindow.argtypes = [w.HWND]
user32.IsWindow.restype = w.BOOL
dwmapi.DwmIsCompositionEnabled.argtypes = [ctypes.POINTER(w.BOOL)]
dwmapi.DwmIsCompositionEnabled.restype = ctypes.c_long


def composition_enabled():
    """True when DWM is compositing, i.e. when any blur can work at all."""
    try:
        enabled = w.BOOL()
        if dwmapi.DwmIsCompositionEnabled(ctypes.byref(enabled)) != 0:
            return False
        return bool(enabled.value)
    except Exception:
        return False


def available():
    """True when this build exposes the accent API we need."""
    return hasattr(user32, "SetWindowCompositionAttribute")


def _apply(hwnd, state, abgr=0, flags=0):
    policy = _ACCENT_POLICY(state, flags, abgr, 0)
    data = _WINDOWCOMPOSITIONATTRIBDATA(
        WCA_ACCENT_POLICY, ctypes.cast(ctypes.byref(policy), ctypes.c_void_p),
        ctypes.sizeof(policy))
    try:
        return bool(user32.SetWindowCompositionAttribute(hwnd, ctypes.byref(data)))
    except Exception:
        return False


def tint_for(theme):
    return TINTS.get(theme, TINTS["dark"])


def enable(hwnd, theme="dark"):
    """Turn on backdrop blur. Returns the mode actually applied.

    ``"acrylic"``     acrylic blur with a per-theme tint
    ``"blurbehind"``  plain blur, no tint (acrylic was refused)
    ``"off"``         nothing applied; the caller should keep its static glass
    """
    if not hwnd or not available() or not composition_enabled():
        return "off"
    if not user32.IsWindow(hwnd):
        return "off"
    if _apply(hwnd, ACCENT_ENABLE_ACRYLICBLURBEHIND, tint_for(theme)):
        return "acrylic"
    if _apply(hwnd, ACCENT_ENABLE_BLURBEHIND, 0):
        return "blurbehind"
    return "off"


def disable(hwnd):
    """Drop back to a plain window. Returns True when the call was accepted."""
    if not hwnd or not available():
        return False
    if not user32.IsWindow(hwnd):
        return False
    return _apply(hwnd, ACCENT_DISABLED, 0)


def set_theme(hwnd, theme):
    """Update the tint in place; no need to re-create the window."""
    return enable(hwnd, theme)


# ------------------------------------------------------------ helper window
# The two-window route: see BLUR_INSET in qtui/theme.py for why the blur cannot
# live on the window that owns the rounded corner.
#
# Measured (tools/probe_helper_sync.py): mirroring B's geometry onto A with
# SetWindowPos costs 0.442ms mean / 1.075ms worst per frame, and A landed
# exactly at B+inset on every frame of a real geometry animation.  A needs
# WS_EX_TOOLWINDOW (no taskbar button, no alt-tab) and WS_EX_NOACTIVATE (never
# takes focus); the blur survives both (swing 5.0, BLURRED).

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
SWP_NOACTIVATE = 0x0010
SWP_NOZORDER = 0x0004
SWP_NOOWNERZORDER = 0x0200

user32.GetWindowLongW.argtypes = [w.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = ctypes.c_long
user32.SetWindowLongW.argtypes = [w.HWND, ctypes.c_int, ctypes.c_long]
user32.SetWindowLongW.restype = ctypes.c_long
user32.SetWindowPos.argtypes = [w.HWND, w.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, w.UINT]
user32.SetWindowPos.restype = w.BOOL
user32.GetWindowRect.argtypes = [w.HWND, ctypes.POINTER(w.RECT)]
user32.GetWindowRect.restype = w.BOOL


def mark_as_helper(hwnd):
    """Make a window a non-activating tool window.  Returns True when applied.

    Applied after the window is shown rather than through Qt's window flags: the
    flags are read once when the native window is created, and setting them
    afterwards would recreate the window and throw away the accent policy that
    was just put on it.
    """
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    try:
        ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE,
                              ex | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)
        return True
    except Exception:
        return False


def follow(hwnd, x, y, width, height):
    """Put the helper at a physical-pixel rectangle.  Returns True on success.

    Physical pixels, not logical: GetWindowRect and SetWindowPos both speak
    physical, and at 125% scaling passing logical coordinates would put the
    helper 1/5 of the way off its target.
    """
    if not hwnd or not user32.IsWindow(hwnd):
        return False
    try:
        return bool(user32.SetWindowPos(
            hwnd, None, int(x), int(y), int(width), int(height),
            SWP_NOACTIVATE | SWP_NOZORDER | SWP_NOOWNERZORDER))
    except Exception:
        return False


def window_rect(hwnd):
    """(x, y, width, height) in physical pixels, or None."""
    if not hwnd or not user32.IsWindow(hwnd):
        return None
    rect = w.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    return (rect.left, rect.top, rect.right - rect.left,
            rect.bottom - rect.top)
