"""Hidden-window backend: raw input pump + tray icon."""
import collections
import threading
import time

import win32api as wa
from ptp import Touchpad, enumerate_touchpads
from i18n import tr

CLASS_NAME = "MacDragHiddenWindow"
WM_SHOW = wa.WM_APP + 5
WM_QUIT = wa.WM_APP + 6

MENU_OPEN = 1
MENU_PAUSE = 2
MENU_STARTUP = 3
MENU_EXIT = 4


class Backend(threading.Thread):
    daemon = True

    def __init__(self, engine, settings, log, icon_path, on_command):
        threading.Thread.__init__(self, name="rawinput")
        self.engine = engine
        self.s = settings
        self.log = log
        self.icon_path = icon_path
        self.on_command = on_command
        self.win = None
        self.hwnd = None
        self.tray = None
        self.devices = {}
        self._failed_devices = {}
        self.raw_reports = collections.deque(maxlen=8)
        self.raw_count = 0
        self.report_len = 0
        self.device_path = ""
        self.device_info = None
        self.preloaded = None
        self._frame = None
        self._frame_source = None
        self._done_scan = None
        self._logged_unknown = 0
        self._sample_counts = collections.Counter()
        self._last_count = -1
        self._flush_timer = 0
        self._ready = threading.Event()
        self._ui_event = threading.Event()

    # ------------------------------------------------------------------ setup
    def run(self):
        try:
            self._preload()
            self.win = wa.MessageWindow(CLASS_NAME, self._on_message)
            self.hwnd = self.win.hwnd
            if not wa.register_touchpad(self.hwnd):
                self.log.write(self.log.t("原始输入注册失败（触摸板）"), "error")
            self.tray = wa.TrayIcon(self.hwnd, self.icon_path,
                                    "MacDrag · " + tr(self.s.get("language"), "三指轻触拖动"),
                                    self._on_tray_command)
            self._ready.set()
            # Safety net for touchpads that stop sending packets mid-frame.
            # Passing lpfnTimer=None makes Windows post WM_TIMER straight to
            # the window procedure, so no ctypes callback is involved.
            # 8 ms is roughly one scan interval; it only does work when a
            # frame is actually waiting for packets that never arrive.
            self._flush_timer = wa.user32.SetTimer(self.hwnd, 1, 8, None)
            self.win.run_loop()
        except Exception as exc:
            import traceback
            self.log.write(self.log.t("后台线程异常: {0}", exc), "error")
            self.log.write(traceback.format_exc(), "error")
            self._ready.set()

    def _preload(self):
        """Find the precision touchpad before any report arrives."""
        try:
            paths = enumerate_touchpads()
        except Exception as exc:
            self.log.write(self.log.t("枚举触控板失败: {0}", exc), "warn")
            return
        self.log.write(self.log.t("发现 {0} 个精密触控板设备", len(paths)))
        if not paths:
            self.log.write(self.log.t(
                "未找到精密触控板（PTP）；本程序仅支持 Windows 精密触控板"), "warn")
            return
        pad = Touchpad(paths[0])
        if pad.ok:
            self.report_len = pad.report_len
            self.device_path = paths[0]
            self.device_info = pad.info()
            self.engine.set_pad_ranges(pad.x_range, pad.y_range)
            self.log.write(self.log.t("已预载触控板: {0} 触点, X{1} Y{2}, 报告 {3} 字节",
                                      len(pad.collections), pad.x_range, pad.y_range,
                                      pad.report_len))
            self.preloaded = pad
        else:
            self.log.write(self.log.t("触控板解析失败: {0}", pad.error), "error")
            self.preloaded = pad

    def wait_ready(self, timeout=3.0):
        self._ready.wait(timeout)

    def stop(self):
        if self.hwnd:
            wa.user32.PostMessageW(self.hwnd, WM_QUIT, 0, 0)

    def show_window_from_other_instance(self):
        hwnd = wa.user32.FindWindowW(CLASS_NAME, None)
        if hwnd:
            wa.user32.PostMessageW(hwnd, WM_SHOW, 0, 0)
            return True
        return False

    def set_tooltip(self, text):
        if self.tray:
            self.tray.set_tooltip(text)

    # ---------------------------------------------------------------- messages
    def _on_message(self, hwnd, msg, wparam, lparam):
        if msg == wa.WM_INPUT:
            self._handle_raw(lparam)
            return None  # DefWindowProc cleans up foreground raw input.
        if msg == wa.WM_TIMER:
            # Safety net for touchpads that stop sending packets mid-frame.
            # Gesture timeouts run here, on the backend thread, so a busy
            # or hung UI cannot delay releasing the synthetic button.
            self.flush_stale()
            self.engine.tick()
            return 0
        if msg == WM_SHOW:
            self.on_command("show")
            return 0
        if msg == WM_QUIT:
            try:
                self.engine.force_release()
            finally:
                if self._flush_timer:
                    wa.user32.KillTimer(hwnd, self._flush_timer)
                    self._flush_timer = 0
                try:
                    if self.tray:
                        self.tray.remove()
                finally:
                    wa.user32.PostQuitMessage(0)
            return 0
        if msg == wa.WM_TRAY:
            if lparam == wa.WM_RBUTTONUP:
                self.on_command("tray_menu")
            elif lparam in (wa.WM_LBUTTONUP, wa.WM_LBUTTONDBLCLK):
                self.on_command("show")
            return 0
        return None

    def _on_tray_command(self, cmd):
        if cmd == MENU_OPEN:
            self.on_command("show")
        elif cmd == MENU_PAUSE:
            self.on_command("toggle_pause")
        elif cmd == MENU_STARTUP:
            self.on_command("toggle_startup")
        elif cmd == MENU_EXIT:
            self.on_command("quit")

    # ----------------------------------------------------------------- raw in
    def _handle_raw(self, lparam):
        hdevice, reports = wa.read_raw_input(lparam)
        if not reports:
            return
        pad = self._device(hdevice)
        if pad is None or not pad.ok:
            self.raw_count += len(reports)
            if self._logged_unknown < 3:
                self._logged_unknown += 1
                self.log.write(self.log.t("收到原始报告但无法解析: {0}", reports[0][:16].hex()),
                               "warn")
            for r in reports:
                self.raw_reports.append(r)
            return
        for r in reports:
            self.raw_reports.append(r)
        self.raw_count += len(reports)
        for r in reports:
            decoded = pad.decode(r)
            kind = decoded[1] if decoded is not None else None
            if self._sample_counts[kind] < 4:
                self._sample_counts[kind] += 1
                self.log.write(self.log.t("样本报告: decoded={0} hex={1}",
                                          decoded, r.hex(" ")), "debug")
            if decoded is not None:
                self._accumulate(*decoded, source=hdevice)

    def _accumulate(self, slots, count, scan, source=None):
        # Hybrid reports declare the total only in the first packet of a scan.
        now = time.monotonic()
        if source != self._frame_source:
            self._frame = None
            self._frame_source = source
            self._done_scan = None
        # A first packet for a newer scan means the previous frame is over:
        # publish it even if its continuation packets never arrived.
        if count > 0 and self._frame is not None and self._frame[0] != scan:
            self._finish(self._frame)
            self._frame = None
        if count > 0:
            self._frame = (scan, count, {}, now)
        elif self._frame is None or self._frame[0] != scan or now - self._frame[3] > 0.08:
            self._frame = None
            if scan is not None and scan == self._done_scan:
                return  # continuation of a frame that was already published
            if not any(down for _, _, _, down in slots):
                self._publish([], 0)
            return
        _, target, pending, _ = self._frame
        for cid, x, y, down in slots:
            # Padding slots often reuse contact id 0; a lifted padding
            # slot must not overwrite a real pressed contact with same id.
            if cid in pending and pending[cid][2] and not down:
                continue
            pending[cid] = (x, y, down)
        if len(pending) >= target:
            frame = self._frame
            self._frame = None
            self._finish(frame)

    def _finish(self, frame):
        """Publish one scan. Incomplete frames keep their declared count."""
        scan, target, pending, _ = frame
        self._done_scan = scan
        points = [(x, y) for x, y, down in pending.values() if down]
        complete = len(pending) >= target
        # Some touchpads declare more contacts than they send packets for
        # (three fingers reported as a single packet carrying count=3). Waiting
        # for the missing packets would swallow the gesture, so an incomplete
        # frame still reports the count the hardware declared.
        count = len(points) if complete else (target if points else 0)
        self._publish(points, count)

    def flush_stale(self, max_age=0.012):
        """Publish a frame whose continuation packets never arrived."""
        frame = self._frame
        if frame is None or time.monotonic() - frame[3] <= max_age:
            return
        self._frame = None
        self._finish(frame)

    def _publish(self, points, count=None):
        count = len(points) if count is None else count
        if count != self._last_count:
            self.log.debug(self.log.t("触点数 {0} -> {1}", self._last_count, count))
            self._last_count = count
        self.engine.on_report(points, count)
        ui_event = getattr(self, "_ui_event", None)
        if ui_event is not None:
            ui_event.set()

    def _device(self, hdevice):
        key = int(hdevice or 0)
        if key in self.devices:
            return self.devices[key]
        failed = self._failed_devices.get(key)
        if failed is not None and time.monotonic() - failed[1] < 2.0:
            return failed[0]
        path = wa.device_name(hdevice)
        if (self.preloaded is not None and self.preloaded.ok and path
                and path.lower() == (self.device_path or "").lower()):
            pad = self.preloaded
            self.devices[key] = pad
            return pad
        self.device_path = path
        pad = Touchpad(path) if path else Touchpad("")
        if pad.ok:
            self.report_len = pad.report_len
            self.engine.set_pad_ranges(pad.x_range, pad.y_range)
            self.log.write(self.log.t("触控板就绪: {0} 个触点, X{1} Y{2}, 报告 {3} 字节",
                                      len(pad.collections), pad.x_range, pad.y_range,
                                      pad.report_len))
        else:
            self.log.write(self.log.t("触控板解析失败: {0} ({1})", pad.error, path), "error")
        self.device_info = pad.info()
        if pad.ok:
            self.devices[key] = pad
        else:
            # Do not cache failures permanently: a pad that was not ready
            # during sleep/wake or reconnect must be retried on later
            # reports. Throttle retries to avoid log spam / hot-path IO.
            self._failed_devices[key] = (pad, time.monotonic())
            try:
                pad.close()
            except Exception:
                pass
        return pad

    # ------------------------------------------------------------------ state
    def diagnostics(self):
        return {
            "device_path": self.device_path,
            "report_len": self.report_len,
            "raw_reports": self.raw_count,
            "device": self.device_info,
            "hex": [r.hex(" ") for r in list(self.raw_reports)][-6:],
        }
