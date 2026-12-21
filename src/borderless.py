"""Native borderless frame for a Qt top-level window.

Qt answers ``WM_NCHITTEST`` internally and never passes it to a window
subclass or to ``nativeEvent``, so hit-testing cannot be borrowed from Win32.
Instead this uses Qt's own supported route for frameless windows:

* ``startSystemMove()``   - hands the drag to the OS move loop, so Aero snap,
  shake and the maximized-drag behaviour all keep working.
* ``startSystemResize()`` - same for the borders and corners.

``WM_NCCALCSIZE`` *is* delivered to ``nativeEvent``, so the non-client area is
forced to zero there, and ``WM_GETMINMAXINFO`` keeps a maximized window inside
the monitor work area.
"""
import ctypes
from ctypes import POINTER, byref, cast, sizeof
from ctypes import wintypes as w

from PySide6.QtCore import QEvent, QObject, QPoint, Qt
from PySide6.QtWidgets import QApplication

user32 = ctypes.WinDLL("user32", use_last_error=True)

WM_NCCALCSIZE = 0x0083
WM_NCHITTEST = 0x0084
WM_NCPAINT = 0x0085
WM_NCACTIVATE = 0x0086
WM_NCUAHDRAWCAPTION = 0x00AE
WM_NCUAHDRAWFRAME = 0x00AF
WM_GETMINMAXINFO = 0x0024

GWL_STYLE = -16
WS_CAPTION = 0x00C00000
WS_THICKFRAME = 0x00040000

HTCLIENT = 1
HTCAPTION = 2
HTLEFT = 10
HTRIGHT = 11
HTTOP = 12
HTTOPLEFT = 13
HTTOPRIGHT = 14
HTBOTTOM = 15
HTBOTTOMLEFT = 16
HTBOTTOMRIGHT = 17

MONITOR_DEFAULTTONEAREST = 2

user32.IsWindow.argtypes = [w.HWND]
user32.IsWindow.restype = w.BOOL
user32.IsZoomed.argtypes = [w.HWND]
user32.IsZoomed.restype = w.BOOL
user32.MonitorFromWindow.argtypes = [w.HWND, ctypes.c_uint]
user32.MonitorFromWindow.restype = w.HANDLE
user32.GetWindowRect.argtypes = [w.HWND, POINTER(w.RECT)]
user32.GetWindowRect.restype = w.BOOL
user32.GetCursorPos.argtypes = [POINTER(w.POINT)]
user32.GetCursorPos.restype = w.BOOL
user32.GetWindowLongW.argtypes = [w.HWND, ctypes.c_int]
user32.GetWindowLongW.restype = ctypes.c_long
user32.SetWindowLongW.argtypes = [w.HWND, ctypes.c_int, ctypes.c_long]
user32.SetWindowLongW.restype = ctypes.c_long
user32.SetWindowPos.argtypes = [w.HWND, w.HWND, ctypes.c_int, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_uint]


class MONITORINFO(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("rcMonitor", w.RECT),
        ("rcWork", w.RECT),
        ("dwFlags", ctypes.c_uint),
    ]


class MINMAXINFO(ctypes.Structure):
    _fields_ = [
        ("ptReserved", w.POINT),
        ("ptMaxSize", w.POINT),
        ("ptMaxPosition", w.POINT),
        ("ptMinTrackSize", w.POINT),
        ("ptMaxTrackSize", w.POINT),
    ]


user32.GetMonitorInfoW.argtypes = [w.HANDLE, POINTER(MONITORINFO)]
user32.GetMonitorInfoW.restype = w.BOOL


class _PressFilter(QObject):
    """Turns a press inside the frame strips into a system move or resize."""

    PRESS_TYPES = (
        QEvent.Type.MouseButtonPress,
        QEvent.Type.NonClientAreaMouseButtonPress,
        QEvent.Type.MouseButtonDblClick,
        QEvent.Type.NonClientAreaMouseButtonDblClick,
    )

    def __init__(self, frame):
        super().__init__(frame.widget)
        self.frame = frame
        self._armed = False

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind not in self.PRESS_TYPES:
            return False
        if event.button() != Qt.MouseButton.LeftButton:
            return False
        frame = self.frame
        widget = frame.widget
        if not widget.isVisible() or widget.isMaximized():
            return False
        try:
            global_pos = event.globalPosition().toPoint()
        except AttributeError:
            return False
        if not widget.frameGeometry().contains(global_pos):
            return False
        local = widget.mapFromGlobal(global_pos)
        edges = frame._edges(local)
        if edges is not None:
            return bool(widget.startSystemResize(edges))
        if local.y() < frame.title_height and not frame._interactive_at(local):
            return bool(widget.startSystemMove())
        return False


class Borderless(object):
    """Attach the borderless frame to a Qt top-level ``QWidget``.

    ``title_height``  height (logical px) of the strip that drags the window.
    ``border``        thickness (logical px) of the invisible resize grips.
    ``is_interactive``  ``callable(QPoint) -> bool`` in window-local logical
                       coordinates; ``True`` means "a real control lives here,
                       let the click through instead of starting a drag".
    """

    def __init__(self, widget, title_height=52, border=6, is_interactive=None):
        self.widget = widget
        self.title_height = int(title_height)
        self.border = int(border)
        self.is_interactive = is_interactive
        self._native = widget.nativeEvent
        self._detached = False
        self.hwnd = 0

        # Everything below changes how the window presents itself, and a failure
        # part-way through used to leave it in a half-configured state: the
        # frameless flag set but nothing answering WM_NCCALCSIZE, which is
        # exactly the "the native title bar came back" report.  So the flag is
        # only kept once the whole frame is known to work, and any failure puts
        # the window back the way it was.
        try:
            widget.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
            widget.show()
            self.hwnd = int(widget.winId())
            if not self.hwnd:
                raise OSError("window handle unavailable")
            widget.nativeEvent = self._on_native_event

            style = user32.GetWindowLongW(self.hwnd, GWL_STYLE)
            user32.SetWindowLongW(self.hwnd, GWL_STYLE, style | WS_THICKFRAME)
            # SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED
            user32.SetWindowPos(self.hwnd, None, 0, 0, 0, 0, 0x0037)

            self._filter = _PressFilter(self)
            app = QApplication.instance()
            if app is not None:
                app.installEventFilter(self._filter)
        except Exception:
            self._restore_native_frame()
            raise

    def _restore_native_frame(self):
        """Undo a half-built frame so the window is never left frameless-but-broken."""
        widget = self.widget
        try:
            widget.nativeEvent = self._native
        except Exception:
            pass
        app = QApplication.instance()
        if app is not None and getattr(self, "_filter", None) is not None:
            try:
                app.removeEventFilter(self._filter)
            except Exception:
                pass
        try:
            widget.setWindowFlag(Qt.WindowType.FramelessWindowHint, False)
            widget.show()
        except Exception:
            pass
        self.hwnd = 0

    def caption_is_removed(self):
        """True when Windows will not draw a title bar for this window.

        The whole point of the class, so it is worth being able to ask rather
        than assume.  Two things decide it: the WS_CAPTION style bit, and
        whether the client area still starts below the window top - a caption
        strip is what makes those differ.
        """
        hwnd = self.hwnd
        if not hwnd or not user32.IsWindow(hwnd):
            return False
        if user32.GetWindowLongW(hwnd, GWL_STYLE) & WS_CAPTION:
            return False
        outer = w.RECT()
        client = w.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(outer)):
            return False
        if not user32.GetClientRect(hwnd, ctypes.byref(client)):
            return False
        return ((client.right - client.left) == (outer.right - outer.left)
                and (client.bottom - client.top) == (outer.bottom - outer.top))

    # ------------------------------------------------------------ geometry
    def _edges(self, local):
        """Qt.Edges for a press on a resize grip, else None."""
        if self.widget.isMaximized():
            return None
        b = self.border
        width, height = self.widget.width(), self.widget.height()
        x, y = local.x(), local.y()
        edges = Qt.Edge(0)
        if x < b:
            edges |= Qt.Edge.LeftEdge
        elif x >= width - b:
            edges |= Qt.Edge.RightEdge
        if y < b:
            edges |= Qt.Edge.TopEdge
        elif y >= height - b:
            edges |= Qt.Edge.BottomEdge
        return edges if edges else None

    def _interactive_at(self, local):
        if self.is_interactive is None:
            return False
        try:
            return bool(self.is_interactive(local))
        except Exception:
            return True

    # ------------------------------------------------------------ messages
    def _on_native_event(self, event_type, message):
        """Qt hands us (eventType, MSG*). Return (handled, result)."""
        if event_type not in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
            return self._native(event_type, message)
        try:
            msg = cast(int(message), POINTER(w.MSG)).contents
        except Exception:
            return self._native(event_type, message)
        code = msg.message
        if code == WM_NCCALCSIZE:
            # Zero non-client area: the client rect becomes the whole window.
            return True, 0
        if code == WM_NCACTIVATE:
            return True, 1
        if code in (WM_NCPAINT, WM_NCUAHDRAWCAPTION, WM_NCUAHDRAWFRAME):
            return True, 0
        if code == WM_GETMINMAXINFO:
            self._max_info(self.hwnd, msg.lParam)
            return True, 0
        if code == WM_NCHITTEST:
            return True, self._hit_test(self.hwnd, msg.lParam)
        return self._native(event_type, message)

    def _max_info(self, hwnd, lparam):
        if not lparam:
            return
        info = cast(lparam, POINTER(MINMAXINFO)).contents
        hmon = user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        if not hmon:
            return
        mi = MONITORINFO()
        mi.cbSize = sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(hmon, byref(mi)):
            return
        work, monitor = mi.rcWork, mi.rcMonitor
        info.ptMaxPosition.x = work.left - monitor.left
        info.ptMaxPosition.y = work.top - monitor.top
        info.ptMaxSize.x = work.right - work.left
        info.ptMaxSize.y = work.bottom - work.top
        # ptMinTrackSize is in PHYSICAL pixels; Qt's setMinimumSize is in
        # LOGICAL ones.  At 125% the window asks Qt for 720x480 logical, which
        # is 900x600 physical, while this used to answer 640x420 - so Win32
        # happily let the window be dragged smaller than the layout can survive
        # and Qt's own minimum never got a say, because this message is answered
        # before Qt's layout runs.  Measured at every scale Windows offers
        # (tools/audit_dpi_refresh.py): squeezed at 100% through 200%.
        #
        # So the floor is taken from the widget and scaled, and whichever of the
        # two is larger wins - a hardcoded physical number can only ever be
        # right at one scale factor.
        try:
            ratio = float(self.widget.devicePixelRatioF())
        except Exception:
            ratio = 1.0
        if ratio <= 0:
            ratio = 1.0
        hint = self.widget.minimumSize()
        want_w = int(round(hint.width() * ratio))
        want_h = int(round(hint.height() * ratio))
        info.ptMinTrackSize.x = max(info.ptMinTrackSize.x, want_w)
        info.ptMinTrackSize.y = max(info.ptMinTrackSize.y, want_h)

    # ------------------------------------------------------------ hit test
    def _hit_test(self, hwnd, lparam=0):
        """Win32 hit-test code for a physical screen point (kept for tools)."""
        if not user32.IsWindow(hwnd) or user32.IsZoomed(hwnd):
            return HTCLIENT
        rect = w.RECT()
        if not user32.GetWindowRect(hwnd, byref(rect)):
            return HTCLIENT
        if lparam:
            sx = ctypes.c_short(lparam & 0xffff).value
            sy = ctypes.c_short((lparam >> 16) & 0xffff).value
        else:
            point = w.POINT()
            user32.GetCursorPos(byref(point))
            sx, sy = point.x, point.y
        try:
            ratio = float(self.widget.devicePixelRatioF())
        except Exception:
            ratio = 1.0
        if ratio <= 0:
            ratio = 1.0
        border = self.border * ratio
        title = self.title_height * ratio
        x = sx - rect.left
        y = sy - rect.top
        width = rect.right - rect.left
        height = rect.bottom - rect.top
        if x < 0 or y < 0 or x >= width or y >= height:
            return HTCLIENT
        left, right = x < border, x >= width - border
        top, bottom = y < border, y >= height - border
        if top and left:
            return HTTOPLEFT
        if top and right:
            return HTTOPRIGHT
        if bottom and left:
            return HTBOTTOMLEFT
        if bottom and right:
            return HTBOTTOMRIGHT
        if left:
            return HTLEFT
        if right:
            return HTRIGHT
        if top:
            return HTTOP
        if bottom:
            return HTBOTTOM
        if y < title:
            if self._interactive_at(QPoint(int(x / ratio), int(y / ratio))):
                return HTCLIENT
            return HTCAPTION
        return HTCLIENT

    # ------------------------------------------------------------ lifecycle
    def detach(self):
        if self._detached:
            return
        self._detached = True
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self._filter)
        try:
            self.widget.nativeEvent = self._native
        except Exception:
            pass
        self.hwnd = 0
