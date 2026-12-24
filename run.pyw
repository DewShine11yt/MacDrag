"""MacDrag entry point (launch with pythonw.exe to stay silent)."""
import os
import sys
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)

RESOURCE_DIR = getattr(sys, "_MEIPASS", HERE)
ICON = os.path.join(RESOURCE_DIR, "assets", "icon.ico")


def main():
    import settings as cfg
    log = cfg.Logger()
    try:
        import win32api as wa
        wa.enable_native_dpi()
        wa.set_app_id()

        # Qt must exist before any QWidget is touched, and before the backend
        # thread starts, so the thread never races the UI toolkit start-up.
        from PySide6.QtWidgets import QApplication
        from qtui import theme as T
        from engine import Engine
        from app import Backend
        import qtui.window as ui

        data = cfg.load()
        language = data.get("language", "zh-CN")
        log.set_language(language)

        app = QApplication(sys.argv[:1])
        app.setStyle("Fusion")
        # Korean/Japanese need their native UI face from the first frame, and
        # the palette must be resolved before any widget paints.
        theme = T.resolve_theme(data.get("theme", T.DEFAULT_THEME))
        app.setStyleSheet(T.build_stylesheet(
            1.0, font=T.font_for(language), theme=theme))
        app.setQuitOnLastWindowClosed(False)

        handle, already = wa.single_instance("Local\\MacDrag.SingleInstance")
        background = '--background' in sys.argv[1:]
        if already and background:
            return
        if already:
            hwnd = wa.user32.FindWindowW("MacDragHiddenWindow", None)
            if hwnd:
                wa.user32.PostMessageW(hwnd, wa.WM_APP + 5, 0, 0)
            return

        engine = Engine(data, log)
        backend = Backend(engine, data, log, ICON, lambda cmd: None)
        backend.start()
        backend.wait_ready(3.0)

        window = ui.MainWindow(data, engine, backend, log, ICON)
        # Gesture timeouts run on the backend thread's timer (app.py),
        # not a QTimer: they must not depend on the UI thread being free.

        if not background:
            window.show_window()
        # Anything raised here used to fall through to the native title bar, and
        # only OSError was reported - so a failure of any other kind looked to
        # the user exactly like "the Windows title bar came back".  Borderless
        # now rolls its own half-built state back, and the result is checked
        # rather than assumed.
        try:
            # title_height follows the header's real height rather than a
            # hardcoded 52: the header is CONTROL_H + 2 * CAPTION_INSET, and a
            # drag strip taller than the header reaches into the first row of
            # the page, where a press would move the window instead of reaching
            # the control under the cursor.
            window._frame = ui.Borderless(
                window, title_height=window._header.height(), border=6,
                is_interactive=window._is_interactive)
        except Exception as exc:
            log.write(log.t("无边框窗口不可用: {0}", exc), "warn")
            window._frame = None

        if window._frame is None:
            log.write(log.t("窗口将使用系统自带标题栏"), "warn")
        elif not window._frame.caption_is_removed():
            # The frame attached but Windows is still drawing a caption.  Say so
            # instead of leaving the user to think the bar was meant to be there.
            log.write(log.t("无边框窗口未完全生效，系统标题栏仍然显示"), "warn")

        log.write(log.t("MacDrag 启动完成"))
        try:
            app.exec()
        finally:
            # Never leave the synthetic button pressed on an error path.
            try:
                engine.force_release()
            finally:
                backend.stop()
        log.write(log.t("MacDrag 退出"))
    except Exception:
        log.write("启动失败:\n" + traceback.format_exc(), "error")
        raise


if __name__ == "__main__":
    main()
