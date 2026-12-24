"""Windows Precision Touchpad (PTP) report decoding.

The touchpad exposes a HID top-level collection with usage page 0x0D
(Digitizer) / usage 0x05 (Touch Pad).  Each finger is reported inside its own
logical collection, so we query per-collection usages through hid.dll:

    0x42 Tip Switch      1 = finger is touching
    0x30 X               0x31 Y           absolute position, device units
    0x51 Contact ID
    0x54 Contact Count   number of contacts in this report
"""
import ctypes
from ctypes import (POINTER, byref, cast, c_void_p, c_uint, c_ulong, c_int,
                    c_ushort, sizeof)
from ctypes import wintypes as w

from win32api import hid, kernel32, HIDP_CAPS, HIDP_VALUE_CAPS, HIDP_BUTTON_CAPS

GENERIC_READ = 0x80000000
GENERIC_WRITE = 0x40000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
IOCTL_HID_GET_REPORT_DESCRIPTOR = 0x000B0062

DIGITIZER = 0x0D
USAGE_TIP_SWITCH = 0x42
USAGE_X = 0x30
USAGE_Y = 0x31
USAGE_CONTACT_ID = 0x51
USAGE_CONTACT_COUNT = 0x54
USAGE_SCAN_TIME = 0x56

HIDP_SUCCESS = 0x00110000

kernel32.DeviceIoControl.argtypes = [
    w.HANDLE, c_uint, c_void_p, c_uint, c_void_p, c_uint,
    POINTER(c_uint), c_void_p,
]
kernel32.DeviceIoControl.restype = c_int

setupapi = ctypes.WinDLL("setupapi", use_last_error=True)

DIGCF_PRESENT = 0x02
DIGCF_DEVICEINTERFACE = 0x10
GUID_DEVINTERFACE_HID = "{4D1E55B2-F16F-11CF-88CB-001111000030}"


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", c_uint), ("Data2", c_ushort), ("Data3", c_ushort),
                ("Data4", ctypes.c_ubyte * 8)]


class SP_DEVICE_INTERFACE_DATA(ctypes.Structure):
    _fields_ = [("cbSize", c_uint), ("InterfaceClassGuid", _GUID),
                ("Flags", c_uint), ("Reserved", ctypes.c_size_t)]


class SP_DEVICE_INTERFACE_DETAIL_DATA_W(ctypes.Structure):
    _fields_ = [("cbSize", c_uint), ("DevicePath", ctypes.c_wchar * 1024)]


def _guid_from_string(text):
    g = _GUID()
    ctypes.oledll.ole32.CLSIDFromString(text, ctypes.byref(g))
    return g


def enumerate_touchpads():
    """Return a list of device paths whose top-level collection is Touch Pad."""
    setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
    setupapi.SetupDiGetClassDevsW.argtypes = [POINTER(_GUID), w.LPCWSTR, w.HWND, c_uint]
    setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
        ctypes.c_void_p, c_void_p, POINTER(_GUID), c_uint,
        POINTER(SP_DEVICE_INTERFACE_DATA),
    ]
    setupapi.SetupDiEnumDeviceInterfaces.restype = c_int
    setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        ctypes.c_void_p, POINTER(SP_DEVICE_INTERFACE_DATA), c_void_p,
        c_uint, POINTER(c_uint), c_void_p,
    ]
    setupapi.SetupDiGetDeviceInterfaceDetailW.restype = c_int
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]

    guid = _guid_from_string(GUID_DEVINTERFACE_HID)
    found = []
    hdev = setupapi.SetupDiGetClassDevsW(
        ctypes.byref(guid), None, None, DIGCF_PRESENT | DIGCF_DEVICEINTERFACE)
    if not hdev or hdev == ctypes.c_void_p(-1).value:
        return found
    try:
        index = 0
        while True:
            did = SP_DEVICE_INTERFACE_DATA()
            did.cbSize = ctypes.sizeof(SP_DEVICE_INTERFACE_DATA)
            if not setupapi.SetupDiEnumDeviceInterfaces(
                    hdev, None, ctypes.byref(guid), index, ctypes.byref(did)):
                break
            index += 1
            need = c_uint(0)
            setupapi.SetupDiGetDeviceInterfaceDetailW(
                hdev, ctypes.byref(did), None, 0, ctypes.byref(need), None)
            if not need.value:
                continue
            buf = ctypes.create_string_buffer(need.value + ctypes.sizeof(ctypes.c_wchar))
            detail = ctypes.cast(buf, POINTER(SP_DEVICE_INTERFACE_DETAIL_DATA_W))
            detail.contents.cbSize = 8 if ctypes.sizeof(c_void_p) == 8 else 6
            if not setupapi.SetupDiGetDeviceInterfaceDetailW(
                    hdev, ctypes.byref(did), buf, need.value, None, None):
                continue
            path = detail.contents.DevicePath
            h = _open(path)
            if not h:
                continue
            pp = c_void_p()
            try:
                if hid.HidD_GetPreparsedData(h, ctypes.byref(pp)):
                    caps = HIDP_CAPS()
                    if hid.HidP_GetCaps(pp, ctypes.byref(caps)) == HIDP_SUCCESS:
                        if caps.UsagePage == DIGITIZER and caps.Usage == 0x05:
                            found.append(path)
            finally:
                if pp:
                    hid.HidD_FreePreparsedData(pp)
                kernel32.CloseHandle(h)
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)
    return found


def _open(path):
    for access in (0, GENERIC_READ):
        h = kernel32.CreateFileW(
            path, access, FILE_SHARE_READ | FILE_SHARE_WRITE,
            None, OPEN_EXISTING, 0, None,
        )
        if h and h != w.HANDLE(-1).value and h != -1:
            return h
    return None


class Touchpad(object):
    """Decodes PTP input reports for one device path."""

    def __init__(self, path):
        self.path = path
        self.handle = _open(path)
        self.pp = c_void_p()
        self.caps = HIDP_CAPS()
        self.collections = []      # list of link-collection ids that carry a finger
        self.x_range = (0, 1)
        self.y_range = (0, 1)
        self.has_count = False
        self.count_usage = USAGE_CONTACT_COUNT
        self.axis_x = (None, None, None)
        self.axis_y = (None, None, None)
        self.report_len = 0
        self.ok = False
        self.error = ""
        self.descriptor = b""
        self._value_caps = []
        self._tip_links = set()
        if not self.handle:
            self.error = "无法打开 HID 设备"
            return
        if not hid.HidD_GetPreparsedData(self.handle, byref(self.pp)):
            self.error = "HidD_GetPreparsedData 失败"
            return
        if hid.HidP_GetCaps(self.pp, byref(self.caps)) != HIDP_SUCCESS:
            self.error = "HidP_GetCaps 失败"
            return
        self.report_len = self.caps.InputReportByteLength
        self.descriptor = self._read_descriptor()
        self._scan_value_caps()
        n = c_ulong(self.caps.NumberInputButtonCaps)
        if n.value:
            buttons = (HIDP_BUTTON_CAPS * n.value)()
            if hid.HidP_GetButtonCaps(0, buttons, byref(n), self.pp) == HIDP_SUCCESS:
                for cap in buttons[:n.value]:
                    lo, hi = ((cap.u.Range.UsageMin, cap.u.Range.UsageMax)
                              if cap.IsRange else (cap.u.NotRange.Usage,) * 2)
                    if cap.UsagePage == DIGITIZER and lo <= USAGE_TIP_SWITCH <= hi:
                        self._tip_links.add((cap.ReportID, cap.LinkCollection))
        if not self.collections and self.axis_x[0] is not None:
            self.collections = [0]
        if not self.collections:
            self.error = "未找到触点位图字段 (X/Y)"
            return
        self.ok = True

    # ---------------------------------------------------------------- setup
    def _read_descriptor(self):
        buf = ctypes.create_string_buffer(4096)
        returned = c_uint(0)
        ok = kernel32.DeviceIoControl(
            self.handle, IOCTL_HID_GET_REPORT_DESCRIPTOR, None, 0,
            buf, 4096, byref(returned), None,
        )
        if not ok:
            return b""
        return buf.raw[:returned.value]

    def _scan_value_caps(self):
        n = self.caps.NumberInputValueCaps
        if n <= 0:
            return
        arr = (HIDP_VALUE_CAPS * n)()
        length = c_ulong(n)
        if hid.HidP_GetValueCaps(0, arr, byref(length), self.pp) != HIDP_SUCCESS:
            return
        capsule = {}
        self._value_caps = []
        for i in range(length.value):
            vc = arr[i]
            self._value_caps.append(vc)
            usage = vc.u.NotRange.Usage if not vc.IsRange else vc.u.Range.UsageMin
            capsule[(vc.UsagePage, vc.LinkCollection, usage)] = vc
        self._capsule = capsule

        # contact count is reported at the root collection
        self.has_count = (DIGITIZER, 0, USAGE_CONTACT_COUNT) in capsule
        if self.has_count:
            self.count_usage = USAGE_CONTACT_COUNT

        # which link collections carry contact identifiers?
        links = sorted({lc for (page, lc, usage) in capsule
                        if usage == USAGE_CONTACT_ID and lc != 0})
        if not links:
            # fall back: any collection that exposes coordinates
            for (page, lc, usage) in capsule:
                if usage in (USAGE_X, USAGE_Y) and lc != 0:
                    links.append(lc)
            links = sorted(set(links))
        self.collections = links

        def find_axis(usage):
            """Locate an axis field, preferring the Digitizer page."""
            for page in (DIGITIZER, 0x01):
                for lc in (links or [0]):
                    vc = capsule.get((page, lc, usage))
                    if vc is not None:
                        return (page, lc, vc)
            for (page, lc, u), vc in capsule.items():
                if u == usage and page in (DIGITIZER, 0x01):
                    return (page, lc, vc)
            return (None, None, None)

        self.axis_x = find_axis(USAGE_X)
        self.axis_y = find_axis(USAGE_Y)
        for axis in (self.axis_x, self.axis_y):
            vc = axis[2]
            if vc is not None:
                lo, hi = min(vc.LogicalMin, vc.LogicalMax), max(vc.LogicalMin, vc.LogicalMax)
                if axis is self.axis_x:
                    self.x_range = (lo, hi)
                else:
                    self.y_range = (lo, hi)

    # ---------------------------------------------------------------- decode
    def _get(self, buf, length, page, link, usage):
        val = c_ulong(0)
        st = hid.HidP_GetUsageValue(
            0, page, link, usage, byref(val), self.pp,
            cast(buf, c_void_p), length,
        )
        if (st & 0xFFFFFFFF) != HIDP_SUCCESS:
            return None
        return val.value

    def decode(self, report):
        """Return (slots, count, scan_time), or None for unrelated reports.

        A slot is (contact_id, x, y, tip_down); lifted slots still occupy
        space in the frame's declared count.
        """
        length = len(report)
        if not length or length != self.report_len:
            return None
        buf = ctypes.create_string_buffer(report, length)
        count = self._get(buf, length, DIGITIZER, 0, self.count_usage)
        if self.has_count and count is None:
            return None
        scan = self._get(buf, length, DIGITIZER, 0, USAGE_SCAN_TIME)

        contacts = []
        for link in self.collections:
            axes = []
            for usage in (USAGE_X, USAGE_Y):
                for page in (DIGITIZER, 0x01):
                    cap = self._capsule.get((page, link, usage))
                    if cap is not None and cap.ReportID == report[0]:
                        value = self._get(buf, length, page, link, usage)
                        if value is not None:
                            axes.append(value)
                            break
            if len(axes) != 2:
                continue
            cid = self._get(buf, length, DIGITIZER, link, USAGE_CONTACT_ID)
            # Unknown tip state must not default to pressed: padding slots
            # would all look like fingers. When the tip switch cannot be
            # located, trust the declared contact count instead (below).
            down = None
            if (report[0], link) in self._tip_links:
                usages = (c_ushort * 32)()
                size = c_ulong(len(usages))
                status = hid.HidP_GetUsages(0, DIGITIZER, link, usages, byref(size),
                                            self.pp, buf, length)
                if status != HIDP_SUCCESS:
                    return None
                down = USAGE_TIP_SWITCH in usages[:size.value]
            contacts.append((cid if cid is not None else link, *axes, down))
        if count is None:
            if not contacts:
                return None
            count = sum(1 for c in contacts if c[3]) or len(contacts)
        if any(c[3] is None for c in contacts):
            # No readable tip switch: only the first `count` slots are
            # real fingers, the rest are padding.
            fixed = []
            for i, (cid, x, y, down) in enumerate(contacts):
                fixed.append((cid, x, y, i < count if down is None else down))
            contacts = fixed
        return contacts, count, scan

    def info(self):
        return {
            "path": self.path,
            "ok": self.ok,
            "error": self.error,
            "report_len": self.report_len,
            "contacts": len(self.collections),
            "has_count": self.has_count,
            "x_range": self.x_range,
            "y_range": self.y_range,
            "axis_x": (self.axis_x[0], self.axis_x[1]),
            "axis_y": (self.axis_y[0], self.axis_y[1]),
            "descriptor_len": len(self.descriptor),
        }

    def close(self):
        if self.pp:
            hid.HidD_FreePreparsedData(self.pp)
            self.pp = c_void_p()
        if self.handle:
            kernel32.CloseHandle(self.handle)
            self.handle = None
