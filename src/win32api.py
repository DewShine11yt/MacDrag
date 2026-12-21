"""Minimal Win32 bindings used by MacDrag.

Covers: Raw Input (precision touchpad HID reports), HID preparsed-data
queries (hid.dll), synthetic mouse input, a hidden message window and a
tray icon.  Pure ctypes, no third-party packages.
"""
import ctypes
from ctypes import (
    WINFUNCTYPE, Structure, Union, POINTER, byref, sizeof, cast, addressof, memmove,
    c_void_p, c_char, c_ubyte, c_int, c_uint, c_long, c_ulong, c_ushort, c_ssize_t,
)
from ctypes import wintypes as w

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
hid = ctypes.WinDLL("hid", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

LRESULT = c_ssize_t
ULONG_PTR = ctypes.c_ulonglong if sizeof(c_void_p) == 8 else ctypes.c_ulong
WNDPROC = WINFUNCTYPE(LRESULT, w.HWND, c_uint, w.WPARAM, w.LPARAM)

# ---------------------------------------------------------------- constants
WM_INPUT = 0x00FF
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_TIMER = 0x0113
WM_APP = 0x8000
WM_TRAY = WM_APP + 1
WM_NULL = 0x0000
WM_RBUTTONUP = 0x0205
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203

RID_INPUT = 0x10000003
RIDI_DEVICENAME = 0x20000007
RIDEV_INPUTSINK = 0x00000100
RIM_TYPEHID = 2

HIDP_INPUT = 0
HIDP_STATUS_SUCCESS = 0x00110000

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_VIRTUALDESK = 0x4000

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010
NIIF_INFO = 0x00000001

MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800
MF_CHECKED = 0x00000008
TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100
TPM_NONOTIFY = 0x0080

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
LR_DEFAULTSIZE = 0x00000040


# ---------------------------------------------------------------- structures
class WNDCLASSEXW(Structure):
    _fields_ = [
        ("cbSize", c_uint), ("style", c_uint), ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", c_int), ("cbWndExtra", c_int), ("hInstance", w.HINSTANCE),
        ("hIcon", w.HICON), ("hCursor", w.HANDLE), ("hbrBackground", w.HBRUSH),
        ("lpszMenuName", w.LPCWSTR), ("lpszClassName", w.LPCWSTR), ("hIconSm", w.HICON),
    ]


class RAWINPUTDEVICE(Structure):
    _fields_ = [
        ("usUsagePage", c_ushort), ("usUsage", c_ushort),
        ("dwFlags", c_uint), ("hwndTarget", w.HWND),
    ]


class RAWINPUTHEADER(Structure):
    _fields_ = [
        ("dwType", c_uint), ("dwSize", c_uint),
        ("hDevice", w.HANDLE), ("wParam", w.WPARAM),
    ]


class MOUSEINPUT(Structure):
    _fields_ = [
        ("dx", c_long), ("dy", c_long), ("mouseData", c_uint),
        ("dwFlags", c_uint), ("time", c_uint), ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(Structure):
    _fields_ = [
        ("wVk", c_ushort), ("wScan", c_ushort), ("dwFlags", c_uint),
        ("time", c_uint), ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(Structure):
    _fields_ = [("uMsg", c_uint), ("wParamL", c_ushort), ("wParamH", c_ushort)]


class _INPUTUNION(Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", c_uint), ("u", _INPUTUNION)]


class POINT(Structure):
    _fields_ = [("x", c_long), ("y", c_long)]


class GUID(Structure):
    _fields_ = [
        ("Data1", c_uint), ("Data2", c_ushort), ("Data3", c_ushort),
        ("Data4", c_ubyte * 8),
    ]


class NOTIFYICONDATAW(Structure):
    _fields_ = [
        ("cbSize", c_uint), ("hWnd", w.HWND), ("uID", c_uint), ("uFlags", c_uint),
        ("uCallbackMessage", c_uint), ("hIcon", w.HICON), ("szTip", ctypes.c_wchar * 128),
        ("dwState", c_uint), ("dwStateMask", c_uint), ("szInfo", ctypes.c_wchar * 256),
        ("uVersion", c_uint), ("szInfoTitle", ctypes.c_wchar * 64),
        ("dwInfoFlags", c_uint), ("guidItem", GUID), ("hBalloonIcon", w.HICON),
    ]


class HIDP_CAPS(Structure):
    _fields_ = [
        ("Usage", c_ushort), ("UsagePage", c_ushort),
        ("InputReportByteLength", c_ushort), ("OutputReportByteLength", c_ushort),
        ("FeatureReportByteLength", c_ushort), ("Reserved", c_ushort * 17),
        ("NumberLinkCollectionNodes", c_ushort), ("NumberInputButtonCaps", c_ushort),
        ("NumberInputValueCaps", c_ushort), ("NumberInputDataIndices", c_ushort),
        ("NumberOutputButtonCaps", c_ushort), ("NumberOutputValueCaps", c_ushort),
        ("NumberOutputDataIndices", c_ushort), ("NumberFeatureButtonCaps", c_ushort),
        ("NumberFeatureValueCaps", c_ushort), ("NumberFeatureDataIndices", c_ushort),
    ]


class _VC_RANGE(Structure):
    _fields_ = [
        ("UsageMin", c_ushort), ("UsageMax", c_ushort),
        ("StringMin", c_ushort), ("StringMax", c_ushort),
        ("DesignatorMin", c_ushort), ("DesignatorMax", c_ushort),
        ("DataIndexMin", c_ushort), ("DataIndexMax", c_ushort),
    ]


class _VC_NOTRANGE(Structure):
    _fields_ = [
        ("Usage", c_ushort), ("Reserved1", c_ushort),
        ("StringIndex", c_ushort), ("Reserved2", c_ushort),
        ("DesignatorIndex", c_ushort), ("Reserved3", c_ushort),
        ("DataIndex", c_ushort), ("Reserved4", c_ushort),
    ]


class _VC_UNION(Union):
    _fields_ = [("Range", _VC_RANGE), ("NotRange", _VC_NOTRANGE)]


class HIDP_VALUE_CAPS(Structure):
    _fields_ = [
        ("UsagePage", c_ushort), ("ReportID", c_ubyte), ("IsAlias", c_ubyte),
        ("BitField", c_ushort), ("LinkCollection", c_ushort),
        ("LinkUsage", c_ushort), ("LinkUsagePage", c_ushort),
        ("IsRange", c_ubyte), ("IsStringRange", c_ubyte),
        ("IsDesignatorRange", c_ubyte), ("IsAbsolute", c_ubyte),
        ("HasNull", c_ubyte), ("Reserved", c_ubyte),
        ("BitSize", c_ushort), ("ReportCount", c_ushort),
        ("Reserved2", c_ushort * 5),
        ("UnitsExp", c_uint), ("Units", c_uint),
        ("LogicalMin", c_long), ("LogicalMax", c_long),
        ("PhysicalMin", c_long), ("PhysicalMax", c_long),
        ("u", _VC_UNION),
    ]


class HIDP_BUTTON_CAPS(Structure):
    _fields_ = [
        ("UsagePage", c_ushort), ("ReportID", c_ubyte), ("IsAlias", c_ubyte),
        ("BitField", c_ushort), ("LinkCollection", c_ushort),
        ("LinkUsage", c_ushort), ("LinkUsagePage", c_ushort),
        ("IsRange", c_ubyte), ("IsStringRange", c_ubyte),
        ("IsDesignatorRange", c_ubyte), ("IsAbsolute", c_ubyte),
        ("Reserved", c_uint * 10),
        ("u", _VC_UNION),
    ]


class HIDP_LINK_COLLECTION_NODE(Structure):
    _fields_ = [
        ("LinkUsage", c_ushort), ("LinkUsagePage", c_ushort),
        ("Parent", c_ushort), ("NumberOfChildren", c_ushort),
        ("NextSibling", c_ushort), ("FirstChild", c_ushort),
        ("CollectionType", c_uint),   # bitfield packed into ULONG
        ("UserContext", c_void_p),
    ]


# ---------------------------------------------------------------- prototypes
user32.DefWindowProcW.restype = LRESULT
user32.DefWindowProcW.argtypes = [w.HWND, c_uint, w.WPARAM, w.LPARAM]
user32.RegisterClassExW.restype = c_ushort
user32.CreateWindowExW.restype = w.HWND
user32.CreateWindowExW.argtypes = [
    c_uint, w.LPCWSTR, w.LPCWSTR, c_uint, c_int, c_int, c_int, c_int,
    w.HWND, w.HMENU, w.HINSTANCE, c_void_p,
]
user32.GetMessageW.argtypes = [POINTER(w.MSG), w.HWND, c_uint, c_uint]
user32.DispatchMessageW.argtypes = [POINTER(w.MSG)]
user32.PostQuitMessage.argtypes = [c_int]
user32.SetTimer.argtypes = [w.HWND, ULONG_PTR, c_uint, c_void_p]
user32.SetTimer.restype = ULONG_PTR
user32.KillTimer.argtypes = [w.HWND, ULONG_PTR]
user32.KillTimer.restype = c_int
user32.SendInput.argtypes = [c_uint, POINTER(INPUT), c_int]
user32.SendInput.restype = c_uint
user32.GetCursorPos.argtypes = [POINTER(POINT)]
user32.GetCursorPos.restype = c_int
user32.GetSystemMetrics.argtypes = [c_int]
user32.GetSystemMetrics.restype = c_int
user32.GetRawInputData.argtypes = [w.HANDLE, c_uint, c_void_p, POINTER(c_uint), c_uint]
user32.GetRawInputData.restype = c_uint
user32.GetRawInputDeviceInfoW.argtypes = [w.HANDLE, c_uint, c_void_p, POINTER(c_uint)]
user32.GetRawInputDeviceInfoW.restype = c_uint
user32.RegisterRawInputDevices.argtypes = [POINTER(RAWINPUTDEVICE), c_uint, c_uint]
user32.RegisterRawInputDevices.restype = c_int
user32.LoadImageW.restype = w.HANDLE
user32.LoadImageW.argtypes = [w.HINSTANCE, w.LPCWSTR, c_uint, c_int, c_int, c_uint]
user32.LoadIconW.restype = w.HICON
user32.LoadIconW.argtypes = [w.HINSTANCE, c_void_p]
user32.LoadCursorW.restype = w.HANDLE
user32.LoadCursorW.argtypes = [w.HINSTANCE, c_void_p]
user32.CreatePopupMenu.restype = w.HMENU
user32.AppendMenuW.restype = c_int
user32.AppendMenuW.argtypes = [w.HMENU, c_uint, ULONG_PTR, w.LPCWSTR]
user32.TrackPopupMenu.restype = c_int
user32.TrackPopupMenu.argtypes = [w.HMENU, c_uint, c_int, c_int, c_int, w.HWND, c_void_p]
user32.DestroyMenu.argtypes = [w.HMENU]
user32.SetForegroundWindow.argtypes = [w.HWND]
user32.PostMessageW.argtypes = [w.HWND, c_uint, w.WPARAM, w.LPARAM]
user32.PostMessageW.restype = c_int
user32.FindWindowW.restype = w.HWND
user32.FindWindowW.argtypes = [w.LPCWSTR, w.LPCWSTR]
user32.SetCursorPos.argtypes = [c_int, c_int]
user32.SetCursorPos.restype = c_int

kernel32.CreateFileW.restype = w.HANDLE
kernel32.CreateFileW.argtypes = [
    w.LPCWSTR, c_uint, c_uint, c_void_p, c_uint, c_uint, w.HANDLE,
]
kernel32.CloseHandle.argtypes = [w.HANDLE]
kernel32.GetModuleHandleW.restype = w.HINSTANCE
kernel32.CreateMutexW.restype = w.HANDLE
kernel32.CreateMutexW.argtypes = [c_void_p, c_int, w.LPCWSTR]
kernel32.GetLastError.restype = c_uint

hid.HidD_GetPreparsedData.argtypes = [w.HANDLE, POINTER(c_void_p)]
hid.HidD_GetPreparsedData.restype = c_ubyte
hid.HidD_FreePreparsedData.argtypes = [c_void_p]
hid.HidP_GetCaps.argtypes = [c_void_p, POINTER(HIDP_CAPS)]
hid.HidP_GetCaps.restype = c_int
hid.HidP_GetValueCaps.argtypes = [c_int, POINTER(HIDP_VALUE_CAPS), POINTER(c_ulong), c_void_p]
hid.HidP_GetValueCaps.restype = c_int
hid.HidP_GetButtonCaps.argtypes = [c_int, POINTER(HIDP_BUTTON_CAPS), POINTER(c_ulong), c_void_p]
hid.HidP_GetButtonCaps.restype = c_int
hid.HidP_GetLinkCollectionNodes.argtypes = [POINTER(HIDP_LINK_COLLECTION_NODE), POINTER(c_ulong), c_void_p]
hid.HidP_GetLinkCollectionNodes.restype = c_int
hid.HidP_GetUsageValue.argtypes = [
    c_int, c_ushort, c_ushort, c_ushort, POINTER(c_ulong), c_void_p, c_void_p, c_ulong,
]
hid.HidP_GetUsageValue.restype = c_int
hid.HidP_GetUsages.argtypes = [
    c_int, c_ushort, c_ushort, POINTER(c_ushort), POINTER(c_ulong),
    c_void_p, c_void_p, c_ulong,
]
hid.HidP_GetUsages.restype = c_int

shell32.Shell_NotifyIconW.argtypes = [c_uint, POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = c_int

dwmapi = ctypes.WinDLL("dwmapi")


def set_dark_titlebar(hwnd):
    """Ask DWM for the dark caption on Windows 10 1809+."""
    value = c_int(1)
    for attr in (20, 19):
        try:
            if dwmapi.DwmSetWindowAttribute(
                    hwnd, attr, byref(value), sizeof(c_int)) == 0:
                return True
        except Exception:
            pass
    return False


# ---------------------------------------------------------------- helpers
def mouse_flags(flags, dx=0, dy=0, data=0):
    inp = INPUT()
    inp.type = INPUT_MOUSE
    inp.mi = MOUSEINPUT(dx, dy, data, flags, 0, 0)
    user32.SendInput(1, byref(inp), sizeof(INPUT))


def get_cursor():
    p = POINT()
    user32.GetCursorPos(byref(p))
    return p.x, p.y


def virtual_screen():
    x = user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    y = user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    cx = user32.GetSystemMetrics(SM_CXVIRTUALSCREEN) or 1920
    cy = user32.GetSystemMetrics(SM_CYVIRTUALSCREEN) or 1080
    return x, y, cx, cy


def move_absolute(x, y):
    """Move the cursor to virtual-desktop coordinates (bypasses acceleration)."""
    vx, vy, vw, vh = virtual_screen()
    x = max(vx, min(vx + vw - 1, x))
    y = max(vy, min(vy + vh - 1, y))
    nx = int(round((x - vx) * 65535.0 / max(1, vw - 1)))
    ny = int(round((y - vy) * 65535.0 / max(1, vh - 1)))
    mouse_flags(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK, nx, ny)


def click(button="middle"):
    down, up = {
        "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP),
        "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP),
        "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP),
    }[button]
    mouse_flags(down)
    mouse_flags(up)


def single_instance(name):
    """Create a named mutex; returns (handle, already_running)."""
    h = kernel32.CreateMutexW(None, 1, name)
    return h, (kernel32.GetLastError() == 183)


# ---------------------------------------------------------------- window
class MessageWindow(object):
    """A hidden top-level window with a pythonic window-proc dispatch."""

    _classes = set()

    def __init__(self, class_name, on_message):
        self.on_message = on_message
        self._proc = WNDPROC(self._wndproc)  # keep a strong reference
        hinst = kernel32.GetModuleHandleW(None)
        if class_name not in MessageWindow._classes:
            wc = WNDCLASSEXW()
            wc.cbSize = sizeof(WNDCLASSEXW)
            wc.style = 0
            wc.lpfnWndProc = self._proc
            wc.hInstance = hinst
            wc.hCursor = user32.LoadCursorW(None, 32512)
            wc.lpszClassName = class_name
            user32.RegisterClassExW(byref(wc))
            MessageWindow._classes.add(class_name)
        else:
            wc = WNDCLASSEXW()
            wc.cbSize = sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = self._proc
            wc.hInstance = hinst
            wc.lpszClassName = class_name
        self.hwnd = user32.CreateWindowExW(
            0x00000080,  # WS_EX_TOOLWINDOW
            class_name, class_name, 0x80000000,  # WS_POPUP
            0, 0, 0, 0, None, None, hinst, None,
        )
        if not self.hwnd:
            raise OSError("CreateWindowExW failed")

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            rv = self.on_message(hwnd, msg, wparam, lparam)
            if rv is not None:
                return rv
        except Exception:
            import traceback
            traceback.print_exc()
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def run_loop(self):
        msg = w.MSG()
        while True:
            r = user32.GetMessageW(byref(msg), None, 0, 0)
            if r == 0 or r == -1:
                break
            user32.TranslateMessage(byref(msg))
            user32.DispatchMessageW(byref(msg))


def register_touchpad(hwnd):
    dev = RAWINPUTDEVICE()
    dev.usUsagePage = 0x0D   # Digitizer
    dev.usUsage = 0x05       # Touch Pad
    dev.dwFlags = RIDEV_INPUTSINK
    dev.hwndTarget = hwnd
    return bool(user32.RegisterRawInputDevices(byref(dev), 1, sizeof(RAWINPUTDEVICE)))


def read_raw_input(lparam):
    """Return (device_handle, report_bytes_list) for a WM_INPUT message."""
    size = c_uint(0)
    user32.GetRawInputData(lparam, RID_INPUT, None, byref(size), sizeof(RAWINPUTHEADER))
    if size.value == 0:
        return None, []
    buf = ctypes.create_string_buffer(size.value)
    got = user32.GetRawInputData(lparam, RID_INPUT, buf, byref(size), sizeof(RAWINPUTHEADER))
    if got == 0 or got > size.value:
        return None, []
    hdr = cast(buf, POINTER(RAWINPUTHEADER)).contents
    if hdr.dwType != RIM_TYPEHID:
        return hdr.hDevice, []
    base = sizeof(RAWINPUTHEADER)
    size_hid = c_uint.from_buffer_copy(buf, base).value
    count = c_uint.from_buffer_copy(buf, base + 4).value
    reports = []
    off = base + 8
    for _ in range(count):
        if off + size_hid > got:
            break
        reports.append(buf.raw[off:off + size_hid])
        off += size_hid
    return hdr.hDevice, reports


def device_name(hdevice):
    size = c_uint(0)
    user32.GetRawInputDeviceInfoW(hdevice, RIDI_DEVICENAME, None, byref(size))
    if not size.value:
        return ""
    buf = ctypes.create_unicode_buffer(size.value + 2)
    user32.GetRawInputDeviceInfoW(hdevice, RIDI_DEVICENAME, buf, byref(size))
    return buf.value


def enable_native_dpi():
    """Opt into per-monitor DPI v2 so Qt renders crisp text on every display.

    Must be called before QApplication is created; Qt cannot change the
    process awareness afterwards.
    """
    fn = getattr(user32, "SetProcessDpiAwarenessContext", None)
    if fn is not None:
        fn.argtypes = [c_void_p]
        fn.restype = w.BOOL
        if fn(c_void_p(-4)):  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
            return
        if fn(c_void_p(-3)):  # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE
            return
    user32.SetProcessDPIAware()


def set_app_id():
    shell32.SetCurrentProcessExplicitAppUserModelID.argtypes = [w.LPCWSTR]
    shell32.SetCurrentProcessExplicitAppUserModelID("MacDrag.Touchpad")


def load_icon(path):
    width, height = user32.GetSystemMetrics(49), user32.GetSystemMetrics(50)
    return user32.LoadImageW(None, path, IMAGE_ICON, width, height, LR_LOADFROMFILE)


class IntegratedFrame:
    """Resizable Win32 wrapper with no operating-system caption."""
    GWL_STYLE = -16
    WS_CAPTION = 0x00C00000
    CALLBACK = WINFUNCTYPE(LRESULT, w.HWND, c_uint, w.WPARAM, w.LPARAM, ULONG_PTR, ULONG_PTR)

    def __init__(self, client):
        self.api = ctypes.WinDLL("comctl32")
        user32.GetAncestor.argtypes = [w.HWND, c_uint]
        user32.GetAncestor.restype = w.HWND
        user32.IsZoomed.argtypes = [w.HWND]
        user32.GetWindowRect.argtypes = [w.HWND, POINTER(w.RECT)]
        user32.ReleaseCapture.argtypes = []
        user32.SendMessageW.argtypes = [w.HWND, c_uint, w.WPARAM, w.LPARAM]
        user32.SendMessageW.restype = LRESULT
        user32.SetWindowPos.argtypes = [w.HWND, w.HWND, c_int, c_int, c_int, c_int, c_uint]
        self.api.SetWindowSubclass.argtypes = [w.HWND, self.CALLBACK, ULONG_PTR, ULONG_PTR]
        self.api.RemoveWindowSubclass.argtypes = [w.HWND, self.CALLBACK, ULONG_PTR]
        self.api.DefSubclassProc.argtypes = [w.HWND, c_uint, w.WPARAM, w.LPARAM]
        self.api.DefSubclassProc.restype = LRESULT
        self.hwnd = user32.GetAncestor(client, 2)
        self.icons = {}
        self.callback = self.CALLBACK(self._proc)
        if not self.hwnd or not self.api.SetWindowSubclass(self.hwnd, self.callback, 1, 0):
            raise OSError("Window subclass unavailable")
        user32.GetWindowLongW.argtypes = [w.HWND, c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = [w.HWND, c_int, ctypes.c_long]
        user32.SetWindowLongW.restype = ctypes.c_long
        style = user32.GetWindowLongW(self.hwnd, self.GWL_STYLE)
        user32.SetWindowLongW(self.hwnd, self.GWL_STYLE, style & ~self.WS_CAPTION)
        if (user32.GetWindowLongW(self.hwnd, self.GWL_STYLE) & self.WS_CAPTION or
                not user32.SetWindowPos(self.hwnd, None, 0, 0, 0, 0, 0x0037)):
            self.api.RemoveWindowSubclass(self.hwnd, self.callback, 1)
            user32.SetWindowLongW(self.hwnd, self.GWL_STYLE, style)
            user32.SetWindowPos(self.hwnd, None, 0, 0, 0, 0, 0x0037)
            raise OSError("Could not activate captionless window frame")

    def _proc(self, hwnd, msg, wp, lp, _id, _data):
        default = self.api.DefSubclassProc
        if msg == 0x007C and ctypes.c_int(wp & 0xffffffff).value == self.GWL_STYLE and lp:
            # Tk can reapply its default wrapper style after a window-state change.
            styles = cast(lp, POINTER(ctypes.c_uint * 2)).contents
            styles[1] &= ~self.WS_CAPTION
        if msg == 0x0084 and not user32.IsZoomed(hwnd):  # WM_NCHITTEST
            r = w.RECT()
            if user32.GetWindowRect(hwnd, byref(r)):
                x = ctypes.c_short(lp & 0xffff).value
                y = ctypes.c_short((lp >> 16) & 0xffff).value
                edge = user32.GetSystemMetrics(33) + user32.GetSystemMetrics(92)
                if r.top <= y < r.top + edge:
                    return 13 if x < r.left + edge else 14 if x >= r.right - edge else 12
        if msg == 0x007F and self.icons:  # WM_GETICON
            return self.icons.get(1 if wp == 1 else 0) or default(hwnd, msg, wp, lp)
        if msg == 0x0082:  # WM_NCDESTROY
            self.api.RemoveWindowSubclass(hwnd, self.callback, 1)
            result = default(hwnd, msg, wp, lp)
            user32.DestroyIcon.argtypes = [w.HICON]
            for icon in self.icons.values():
                user32.DestroyIcon(icon)
            self.icons.clear()
            return result
        return default(hwnd, msg, wp, lp)

    def set_icons(self, path):
        for kind, x, y in ((0, 49, 50), (1, 11, 12)):
            icon = user32.LoadImageW(None, path, IMAGE_ICON, user32.GetSystemMetrics(x),
                                     user32.GetSystemMetrics(y), LR_LOADFROMFILE)
            if icon:
                self.icons[kind] = icon
                user32.SendMessageW(self.hwnd, 0x0080, kind, icon)  # WM_SETICON

    def drag(self, x, y):
        """Begin native caption movement; WM_NCLBUTTONDOWN uses screen coords."""
        if not self.hwnd or not user32.IsWindow(self.hwnd):
            return False
        packed = (int(x) & 0xffff) | ((int(y) & 0xffff) << 16)
        user32.ReleaseCapture()
        # Queue the non-client move instead of entering the native move loop
        # synchronously from inside Tk's ButtonPress callback. SendMessageW
        # here can re-enter Tcl while the Python callback stack is active.
        return bool(user32.PostMessageW(self.hwnd, 0x00A1, 2, packed))

    def toggle_maximize(self):
        command = 0xF120 if user32.IsZoomed(self.hwnd) else 0xF030
        user32.SendMessageW(self.hwnd, 0x0112, command, 0)


class TrayIcon(object):
    def __init__(self, hwnd, icon_path, tooltip, on_command):
        self.hwnd = hwnd
        self.on_command = on_command
        self.nid = NOTIFYICONDATAW()
        self.nid.cbSize = sizeof(NOTIFYICONDATAW)
        self.nid.hWnd = hwnd
        self.nid.uID = 1
        self.nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        self.nid.uCallbackMessage = WM_TRAY
        self.nid.szTip = tooltip
        self.hicon = load_icon(icon_path) if icon_path else None
        self.nid.hIcon = self.hicon or user32.LoadIconW(None, 32512)
        self.registered = bool(shell32.Shell_NotifyIconW(NIM_ADD, byref(self.nid)))

    def set_tooltip(self, text):
        self.nid.szTip = text
        shell32.Shell_NotifyIconW(NIM_MODIFY, byref(self.nid))

    def show_menu(self, items):
        """items: list of (id, label, checked) or None for a separator."""
        menu = user32.CreatePopupMenu()
        for it in items:
            if it is None:
                user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            else:
                mid, label, checked = it
                flags = MF_STRING | (MF_CHECKED if checked else 0)
                user32.AppendMenuW(menu, flags, mid, label)
        p = POINT()
        user32.GetCursorPos(byref(p))
        user32.SetForegroundWindow(self.hwnd)
        cmd = user32.TrackPopupMenu(
            menu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY,
            p.x, p.y, 0, self.hwnd, None,
        )
        user32.DestroyMenu(menu)
        user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        if cmd:
            self.on_command(cmd)

    def remove(self):
        if self.registered:
            shell32.Shell_NotifyIconW(NIM_DELETE, byref(self.nid))
            self.registered = False
        if self.hicon:
            user32.DestroyIcon.argtypes = [w.HICON]
            user32.DestroyIcon(self.hicon)
            self.hicon = None
