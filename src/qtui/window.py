"""MacDrag settings window, Qt edition.

Design rules that keep it responsive:

* One layout pass per state change. Pages are built once and hidden with
  ``QStackedWidget``; switching pages is a single stack change, never a rebuild.
* No per-frame Python work. The live preview is driven by a single QTimer whose
  interval is 16 ms only while fingers are actually on the pad, and every value
  label is only updated when the string actually changes.
* Window move and resize are handled by Windows itself (see borderless.py).
* Menus are ``QMenu`` instances built once and reused, never re-created per click.
"""
import os
import sys
import time

from PySide6.QtCore import (QAbstractAnimation, QEasingCurve, QEvent, QObject,
                            QPoint, QPropertyAnimation, QRect, QRectF, QSize,
                            Qt, QTimer, Property, Signal)
from PySide6.QtGui import (QAction, QActionGroup, QColor, QFont,
                           QGuiApplication, QIcon, QPainter)
from PySide6.QtWidgets import (QApplication, QButtonGroup, QFrame, QHBoxLayout,
                               QLabel, QMenu, QPlainTextEdit, QPushButton,
                               QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout,
                               QWidget)

import settings as cfg
import win32api as wa
import backdrop
from borderless import Borderless
from i18n import LANGUAGES, tr
from qtui import theme as T
NAV = (("overview", "概览"), ("gesture", "手势"), ("advanced", "高级"),
       ("debug", "调试"), ("about", "关于"))

# An icon per page, from qtui.icons.  Drawn as geometry rather than taken from a
# font, so the sidebar looks the same on a machine that has never seen the face
# the glyph would have come from.
NAV_ICONS = {
    "overview": "gauge",
    "gesture": "gesture",
    "advanced": "sliders",
    "debug": "terminal",
    "about": "info",
}

# Section headings, keyed by the page that starts each group.  The reference
# sidebar groups its rows the same way: a flat list of five has no structure for
# the eye to hold on to.
NAV_GROUPS = {
    "overview": "设置",
    "debug": "诊断",
}
STATES = {"idle": "待命", "armed": "三指已就位", "dragging": "拖动中",
          "locked": "拖拽锁定", "lock_arm": "松开结束"}
VERSION = "v2.1 · Qt 原生界面"


class _Bridge(QObject):
    """Marshals backend-thread commands onto the UI thread."""
    command = Signal(str)


# Whether panes should skip their bevel right now.
#
# Every frame of a mouse resize is a size the pane cache has never seen, so the
# full glass is re-rendered each time: 17.4ms for one resize frame, of which
# 6.3ms was three Card paintEvents, against a 16.67ms budget at 60Hz and 6.94ms
# at 144Hz (tools/probe_resize_cost.py).  The bevel is 2.03ms of the 3.58ms a
# 760x303 pane costs and it is invisible while the pane is changing size every
# frame, so it is dropped for the duration and restored on the first frame after
# the drag stops.
#
# Module level on purpose: a Card is built by the window but has no reference
# back to it, and threading a flag through every construction site would touch
# every page for a value that is true for the whole window at once.
_RESIZING = [False]


def _set_resizing(active):
    """Flip the cheap-pane mode, and repaint when it turns off."""
    if _RESIZING[0] == active:
        return
    _RESIZING[0] = active
    if not active:
        app = QApplication.instance()
        if app is None:
            return
        for widget in app.allWidgets():
            # Resolved by name at call time rather than by isinstance, because
            # this function is defined above both classes it has to reach.
            if type(widget).__name__ == "Card":
                widget.update()


class Card(QFrame):
    """A pane of static glass. Painting lives in theme.paint_glass so the cost
    is one rounded-rect pass, not a blur effect."""

    def __init__(self, title, note=None, parent=None):
        super().__init__(parent)
        self.setObjectName("Card")
        self._palette = T.palette_for(T.DEFAULT_THEME)
        # Rendering a pane costs about 5.4ms; blitting the cached one costs
        # 0.22ms.  See T._GlassCache for the measurements.
        self._cache = T._GlassCache()
        self.body = QVBoxLayout(self)
        pad = T.SHADOW_PAD
        self.body.setContentsMargins(T.SPACE_LG + pad, T.SPACE_LG + pad,
                                     T.SPACE_LG + pad, T.SPACE_LG + pad)
        self.body.setSpacing(T.SPACE_XS)
        if title:
            self.title = QLabel(title)
            self.title.setObjectName("CardTitle")
            self.body.addWidget(self.title)
        else:
            self.title = None
        if note:
            self.note = QLabel(note)
            self.note.setObjectName("CardNote")
            self.note.setWordWrap(True)
            self.body.addWidget(self.note)
            self.body.addSpacing(T.SPACE_SM)
        else:
            self.note = None

    def add_row(self, title, detail, control):
        row = QWidget()
        lay = QHBoxLayout(row)
        lay.setContentsMargins(0, T.SPACE_SM, 0, T.SPACE_SM)
        lay.setSpacing(T.SPACE_LG)
        text = QVBoxLayout()
        text.setContentsMargins(0, 0, 0, 0)
        text.setSpacing(T.SPACE_XS)
        title_label = QLabel(title)
        title_label.setObjectName("RowTitle")
        text.addWidget(title_label)
        detail_label = None
        if detail:
            detail_label = QLabel(detail)
            detail_label.setObjectName("RowNote")
            detail_label.setWordWrap(True)
            text.addWidget(detail_label)
        lay.addLayout(text, 1)
        holder = QWidget()
        holder_lay = QHBoxLayout(holder)
        holder_lay.setContentsMargins(0, 0, 0, 0)
        holder_lay.setSpacing(T.SPACE_SM)
        holder_lay.addStretch(1)
        control(holder_lay)
        lay.addWidget(holder, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body.addWidget(row)
        return title_label, detail_label

    def set_palette(self, palette):
        self._palette = palette
        self._cache.invalidate()
        self.update()

    def paintEvent(self, event):
        # The stylesheet sets #Card to transparent; the glass is drawn here.
        # The pane is inset by SHADOW_PAD so the shadow is not clipped by the
        # widget's own paint rect.
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pad = T.SHADOW_PAD
        rect = QRectF(self.rect()).adjusted(pad + 0.5, pad + 0.5,
                                            -pad - 0.5, -pad - 0.5)
        backdrop = backdrop_rect = None
        window = self.window()
        # getattr, not a direct call: probes build a bare Card with no window
        # behind it, and a missing refraction source is not an error - the pane
        # is simply drawn without a bend.
        source = None
        getter = getattr(window, "_refraction_source", None)
        if getter is not None:
            source = getter()
        if source is not None:
            image, window_size = source
            # This pane's body in window coordinates, then scaled into the
            # backdrop image's own space.  The backdrop is a fixed-size cache
            # stretched over the window, so the two are different sizes and the
            # scale is not 1 - see T._BackdropCache.
            origin = self.mapTo(window, QPoint(0, 0))
            sx = image.width() / float(window_size.width())
            sy = image.height() / float(window_size.height())
            backdrop = image
            backdrop_rect = QRectF((origin.x() + rect.left()) * sx,
                                   (origin.y() + rect.top()) * sy,
                                   rect.width() * sx, rect.height() * sy)
        self._cache.draw(painter, rect, self._palette, T.RADIUS_LG,
                         # Both of the expensive layers go while the size is
                         # still changing, not just the bevel.
                         #
                         # A pane costs 4.76ms with everything, 2.81ms without
                         # the bevel and 0.65ms without the shadow either
                         # (tools/probe_resize_layers.py).  Dropping only the
                         # bevel left the shadow - 2.15ms of the remaining
                         # 2.81ms - still being re-rasterised on every frame of
                         # a drag, for a pane that is a different size each
                         # time and nobody is looking at.  A page with three
                         # panes spent 6.3ms a frame on shadows alone, against
                         # a 16.67ms budget that the rest of the frame already
                         # came close to filling.
                         #
                         # The shadow's silhouette does not change the pane's
                         # edge, so the pane does not pop when it comes back -
                         # it simply gains its soft falloff on the first frame
                         # after the drag stops.
                         shadow=not _RESIZING[0],
                         bevel=not _RESIZING[0],
                         backdrop=backdrop, backdrop_rect=backdrop_rect)
        painter.end()
        super().paintEvent(event)


class GlassBar(QFrame):
    """A full-width flat glass bar (header or sidebar).

    The header reaches the window's top corners and the sidebar reaches the
    bottom-left one, so both clip themselves to the window's squircle.
    Clipping in the child's own paintEvent is the only route that works: an
    overlay erasing alpha on top does not touch the window's alpha channel
    (measured - the corner composited as black, not as desktop).
    """

    def __init__(self, name, edge, parent=None):
        super().__init__(parent)
        self.setObjectName(name)
        self._edge = edge
        self._palette = T.palette_for(T.DEFAULT_THEME)
        self._strength = 1.0
        self._corner_radius = 0.0
        # The selected nav plate, drawn here rather than by the row that owns
        # it, so it can travel between rows.  None when the bar has no list.
        self._plate_rect = None
        self._plate_amount = 1.0

    def set_palette(self, palette):
        self._palette = palette
        self.update()

    def set_strength(self, strength):
        """Lower values let more of the blurred desktop through."""
        self._strength = float(strength)
        self.update()

    def set_corner_radius(self, radius):
        """The window's corner radius, used to clip this bar's own painting."""
        radius = float(radius)
        if radius != self._corner_radius:
            self._corner_radius = radius
            self.update()

    def set_plate(self, rect, amount=1.0):
        """Place the shared selected plate, in this bar's coordinates.

        A parent's paintEvent runs before its children's, so the plate painted
        here lands above the bar's own glass and below the row's label - which
        is exactly where a selected row's plate belongs, without needing a
        transparent overlay widget and the repaint cost that comes with it.
        """
        self._plate_rect = QRectF(rect) if rect is not None else None
        self._plate_amount = float(amount)
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        if self._corner_radius > 0:
            # Clip to the window squircle expressed in this bar's coordinates,
            # so only the part of the corner that falls inside the bar is cut.
            window = self.window()
            if window is not None:
                origin = self.mapTo(window, QPoint(0, 0))
                shape = T.squircle_path_fast(
                    QRectF(-origin.x(), -origin.y(),
                           window.width(), window.height()),
                    self._corner_radius)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                painter.setClipPath(shape)
        T.paint_glass_bar(painter, QRectF(self.rect()), self._palette,
                          self._edge, self._strength)
        if self._plate_rect is not None:
            T.paint_nav_plate(painter, self._plate_rect, self._palette,
                              T.RADIUS_SM, self._plate_amount)
        painter.end()
        super().paintEvent(event)


class BlurHelper(QWidget):
    """The window that carries the acrylic, behind the real one.

    Why a second window at all: a window on Windows 10 19045 cannot be both
    blurred by the DWM and rounded at the corners.  Any accent policy at all
    costs the corner its alpha - measured at the screen for every combination
    (squircle clip, SetWindowRgn, region-first, layered+region), all reading
    (71,75,80) or (72,75,80) filled, against (0,0,0) CUT with no accent.
    ``DwmEnableBlurBehindWindow`` returns hr=0 and does not blur, and
    ``DWMWA_WINDOW_CORNER_PREFERENCE`` does not exist on this build.  See
    ``BLUR_INSET`` in qtui/theme.py for the full table.

    So the blur lives here and the corners live on the window the user sees.
    This window is square, inset by ``T.BLUR_INSET``, and sits entirely inside
    the main window's squircle; the main window's corner cut falls outside it and
    shows the real desktop.

    It paints nothing: an empty translucent body is what lets the compositor blur
    what is behind it.  The ring just inside the main window's edge, where this
    window is absent, is covered by ``T.paint_blur_band`` on the main window.
    """

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        # Never the active window, never on top of the real one, never in
        # alt-tab or the taskbar.  Qt's flags are read once when the native
        # window is created, so the ex-style bits are also written directly in
        # arm() - this covers the case where a flag needs re-applying later.
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._armed = False

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(0, 0, 0, 0))
        painter.end()

    def arm(self, theme):
        """Apply the tool-window ex-styles and the accent policy.

        Returns the blur mode actually applied, "off" when there is nothing to
        carry.  Called after the window is shown, because both the ex-style
        write and the accent policy need a real window handle.
        """
        hwnd = int(self.winId())
        if not hwnd:
            return "off"
        backdrop.mark_as_helper(hwnd)
        self._armed = True
        return backdrop.enable(hwnd, theme)

    def disarm(self):
        """Drop the accent policy and hide.

        Only ever called when the main window is not using the route - see
        MainWindow._apply_backdrop for why the main window must never be given
        an accent policy of its own, not even ACCENT_DISABLED.
        """
        if self._armed:
            backdrop.disable(int(self.winId()))
            self._armed = False
        self.hide()

    def sync_to_physical(self, rect, ratio):
        """Sit at a physical-pixel rectangle, inset by BLUR_INSET.

        ``rect`` is (x, y, width, height) already in physical pixels, as
        ``backdrop.window_rect`` returns it, so the only arithmetic is adding an
        integer inset - no logical-to-physical conversion, and therefore no
        second rounding to disagree with the one Windows already did.

        ``ratio`` only scales the inset itself, which is a logical design token.
        """
        x, y, width, height = rect
        inset = int(round(T.BLUR_INSET * ratio))
        return backdrop.follow(
            int(self.winId()),
            x + inset, y + inset,
            max(1, width - 2 * inset), max(1, height - 2 * inset))


class MainWindow(QWidget):
    def __init__(self, settings, engine, backend, log, icon_path):
        super().__init__()
        self.s, self.engine, self.backend, self.log = settings, engine, backend, log
        self.icon_path = icon_path
        self._quitting = False
        self._localized = []
        self._page = "overview"
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(400)
        self._save_timer.timeout.connect(lambda: cfg.save(self.s))
        self._size_timer = QTimer(self)
        self._size_timer.setSingleShot(True)
        # 450 -> 180.  This timer is what ends cheap-pane mode, so it is also
        # how long the panes stay without their shadow after the mouse stops.
        # At 450ms that was visible: stop dragging, and for nearly half a second
        # the cards sat flat on the page and then popped their shadows back
        # (measured - the shadow pixel goes 209 -> 195.8 at the moment the timer
        # fires, and matches the full-quality reference exactly afterwards, so
        # the pop is real and not a leftover).
        #
        # 180ms is short enough that a pause between two adjustments no longer
        # shows it, and long enough to still cover the gap between two mouse
        # events at a slow drag speed - a resize emits a frame every 8-16ms, so
        # anything above ~50ms would not fire mid-drag at all.
        self._size_timer.setInterval(180)
        self._size_timer.timeout.connect(self._remember_size)
        self._last_device = 0.0
        self._last_debug = 0.0
        self._status_text = ""
        self._state_text = ""
        self._stat_text = {}
        self._device_text = ""
        self._title_size = None
        # Pages are built before _apply_theme runs, so the palette must exist
        # first; _apply_theme later pushes the resolved one into every widget.
        self._theme_name = self.s.get("theme", T.DEFAULT_THEME)
        self._palette = T.palette_for(T.resolve_theme(self._theme_name))
        # "off" until _apply_backdrop runs, which needs a real window handle.
        self._blur_mode = "off"
        # Whether an accent policy has ever been set on THIS window.  It never
        # is, and that is the point: the policy lives on _helper, because any
        # accent policy at all - even ACCENT_DISABLED - costs a window its
        # per-pixel alpha in the corners for good.  See _apply_backdrop.
        self._accent_applied = False
        # The window that carries the acrylic.  None until _apply_backdrop
        # creates it, which needs a real window handle.
        self._helper = None
        # Maximise animation state, see _toggle_maximize.
        self._max_anim = None
        self._restore_rect = None
        # Must exist before changeEvent can fire: the window is shown and
        # resized during __init__, and changeEvent reads this flag.  It was
        # missing, so a system maximise (Win+Up, double-click on the title
        # strip) raised AttributeError and the state could never be tracked.
        self._animating_max = False
        # Which way the current flight is heading, "max" or "restore".  Read
        # when a flight is interrupted, because the window state flag and the
        # geometry disagree mid-flight.
        self._flight_target = None
        # Set while minimised, so that coming back can re-assert our own
        # restore rectangle over the one Windows remembered.
        self._was_minimized = False
        # The last rectangle the window really occupied while windowed, kept up
        # to date by moveEvent/resizeEvent so a system maximise has something
        # real to restore to.
        self._last_windowed_rect = None
        # Minimise animation state, see _animate_minimize.
        self._min_anim = None
        self._animating_min = False
        # Restore-from-minimised flight, see _animate_restore.
        self._restore_anim = None
        self._animating_restore = False
        # Set while the window is invisible waiting for Windows to let go of the
        # geometry after a restore, see _arm_restore_hide.  Must exist before
        # showEvent can fire.
        self._restore_pending = False
        # Closing flights - both hiding to the tray and really quitting go
        # through the same one, see _start_close_flight.
        self._close_anim = None
        self._animating_close = False
        # The window backdrop, rendered once at a fixed size and blitted 1:1 so
        # that resizing the window never invalidates it.  See T._BackdropCache.
        self._backdrop = T._BackdropCache()

        self.setWindowTitle("MacDrag")
        self.setMouseTracking(True)
        self.setMinimumSize(QSize(720, 480))
        if icon_path and os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        self._build()
        self._build_pages()
        self._set_language(self.s.get("language", "zh-CN"), persist=False)
        self._apply_theme(self.s.get("theme", T.DEFAULT_THEME))
        # The page before the geometry, so _sync_plate has a row to aim at, and
        # the collapse state before anything paints - the window should open the
        # way it was left, not flash expanded and then snap shut.
        self._nav[self._page].setChecked(True)
        self._apply_sidebar_expand(
            0.0 if self.s.get("sidebar_collapsed") else 1.0)
        self._restore_size()
        self._sync_corner_radius()
        # Needs a real window handle, so it has to wait until the window has
        # been sized; winId() creates one on demand.
        self._apply_backdrop()
        self._refresh_backdrop_hint()
        self.bridge = _Bridge()
        self.bridge.command.connect(self._on_command)
        backend.on_command = self.bridge.command.emit

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._poll)
        self._timer.setInterval(120)
        self._timer.start()

    # ------------------------------------------------------------ helpers
    def _t(self, text, *args):
        return tr(self.s.get("language", "zh-CN"), text, *args)

    def _reg(self, widget, source, kind="text"):
        """Register a widget so a language change re-translates it.

        ``kind`` is the setter to use: ``"text"`` for the label/button text,
        ``"tooltip"`` for the tooltip.  The caption buttons only ever carry a
        tooltip, and when they were registered as plain text the re-translate
        pass wrote a label onto a widget that has no label - which is why the
        three caption tooltips stayed Chinese in Japanese and Korean until the
        live audit (tools/audit_i18n_live.py) caught them.
        """
        self._localized.append((widget, source, kind))
        return widget

    # ---------------------------------------------------------------- theme
    def _apply_theme(self, name, persist=False):
        """Swap the palette in place.

        Nothing is rebuilt: the stylesheet is regenerated once and every
        self-painting widget is told to repaint.  That is what makes the switch
        feel instant instead of re-laying out five pages.
        """
        if name not in ("dark", "light", "system"):
            name = T.DEFAULT_THEME
        self.s["theme"] = name
        if persist:
            self._schedule_save()
        self._theme_name = name
        palette = T.palette_for(T.resolve_theme(name))
        self._palette = palette
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(T.build_stylesheet(
                1.0, font=T.font_for(self.s.get("language", "zh-CN")),
                theme=palette.name))
        # Card, GlassBar, Switch, Slider and TouchPreview all draw themselves,
        # so they need the palette object rather than the stylesheet.
        for widget in self.findChildren(QWidget):
            setter = getattr(widget, "set_palette", None)
            if setter is not None:
                setter(palette)
        # The acrylic tint is a single colour, so it has to follow the theme.
        # It lives on the helper, not on this window - see _apply_backdrop.
        if self._blur_mode != "off" and self._helper is not None:
            backdrop.set_theme(int(self._helper.winId()), palette.name)
        self._backdrop.invalidate()
        self.update()

    def set_theme(self, name):
        self._apply_theme(name, persist=True)

    def _apply_backdrop(self):
        """Hand the window background to the DWM compositor - on a second window.

        Qt must stop painting an opaque page, or it simply covers the blur.  So
        the translucent-background attribute is switched on together with the
        accent policy, and paint_backdrop() is told to draw glows only.

        The accent policy goes on ``_helper``, never on this window.  Measured:
        once a window has been given any accent policy - even ACCENT_DISABLED -
        the DWM stops compositing that window's own per-pixel alpha in the
        corners and the squircle renders as an opaque square.  Every single
        window route was measured and all of them fill the corner (71,75,80) or
        (72,75,80); with no accent at all the same region reads (0,0,0) CUT.
        So this window stays a plain per-pixel-alpha window and the blur sits
        behind it, inset by T.BLUR_INSET.  See BlurHelper.
        """
        want = bool(self.s.get("backdrop_blur", True))
        # The window stays WA_TranslucentBackground in every mode: the squircle
        # corner is cut by clipping the paint, and the erased alpha only
        # reaches the DWM if the window has an alpha channel.  With blur off
        # the body simply paints an opaque page, so nothing looks different -
        # the corner is the only thing that needs the alpha.
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        if not want:
            # The helper is the only thing carrying a policy, so it is the only
            # thing that has to be undone - and this window must never be given
            # one, not even ACCENT_DISABLED, or the corner is lost for good
            # (probe_corner_walk.py step 5b breaks a known-good corner with a
            # single ACCENT_DISABLED call).
            if self._helper is not None:
                self._helper.disarm()
            self._blur_mode = "off"
            for bar in (getattr(self, "_header", None),
                        getattr(self, "_sidebar", None)):
                if bar is not None:
                    bar.set_strength(1.0)
            self._backdrop.invalidate()
            self.update()
            return self._blur_mode

        if self._helper is None:
            self._helper = BlurHelper()
        # Shown at a harmless size and then placed by _sync_helper.  It is NOT
        # positioned with Qt's setGeometry first: Qt converts logical to physical
        # on its own, and at 125% the two roundings disagree by a pixel - a
        # helper at y=192 where the inset wants 193.  Measured: frame 0 of a
        # geometry animation was off by exactly 1px and every later frame, which
        # went through moveEvent, was right.
        self._helper.resize(max(1, self.width() - 2 * T.BLUR_INSET),
                            max(1, self.height() - 2 * T.BLUR_INSET))
        if self.isVisible():
            self._helper.show()
        self._helper.lower()
        self._blur_mode = self._helper.arm(self._palette.name)
        self._sync_helper()
        # The bars sit directly over the blurred desktop, so they thin out to
        # let it through; the cards keep their depth because they are the
        # reading surface.  Both scale with the strength setting, so turning
        # the blur down also stops the bars from looking washed out.
        strength = self._backdrop_strength() if self._blur_mode != "off" else 0.0
        for bar in (getattr(self, "_header", None), getattr(self, "_sidebar", None)):
            if bar is not None:
                bar.set_strength(0.55 + 0.45 * (1.0 - strength))
        self._backdrop.invalidate()
        self.update()
        return self._blur_mode

    def _sync_helper(self):
        """Put the helper at this window's rectangle, inset.

        Called from moveEvent and resizeEvent, which is enough because every
        flight - maximise, restore, minimise, close - drives the real geometry
        through QPropertyAnimation(self, b"geometry"), so both events fire on
        every frame of every animation rather than needing a hook per flight.

        Measured (tools/probe_helper_sync.py): SetWindowPos costs 0.442ms mean /
        1.075ms worst per frame and the helper landed exactly at window+inset on
        every frame of a real geometry animation.

        The rectangle comes from ``GetWindowRect``, not from ``self.geometry()``
        scaled by the ratio.  Both round, and at 125% they round differently: Qt
        turned a logical y of 150 into 188 physical, and scaling it again gave
        192 where the real position was 193 - a 1px miss on the first frame of an
        animation, and every later frame correct because the events had caught
        up.  Reading the rectangle Windows already applied removes the second
        rounding altogether, so the only arithmetic left is adding an integer
        inset.
        """
        helper = self._helper
        if helper is None or self._blur_mode == "off":
            return
        if not self.isVisible():
            return
        hwnd = int(self.winId())
        rect = backdrop.window_rect(hwnd)
        if rect is None:
            return
        try:
            ratio = float(self.devicePixelRatioF())
        except Exception:
            ratio = 1.0
        if ratio <= 0:
            ratio = 1.0
        helper.sync_to_physical(rect, ratio)

    def _refraction_source(self):
        """What a pane should bend: the backdrop image and the window it covers.

        Returns ``(image, window_size)`` or ``None``.  ``image`` is the cached
        backdrop at its own fixed size and ``window_size`` is the window it is
        stretched over, so a caller maps a window rect into image space by
        multiplying by ``image.width() / window_size.width()``.

        None while a resize is being dragged: every frame is a size nobody has
        seen, so the bend would be recomputed for a picture nobody looks at.
        """
        if _RESIZING[0]:
            return None
        window = self.window()
        if window is None or window.width() <= 1 or window.height() <= 1:
            return None
        image = self._backdrop.image(self._palette,
                                     self._blur_mode != "off",
                                     self._backdrop_strength())
        if image is None or image.isNull():
            return None
        return image, window.size()

    def _backdrop_strength(self):
        """How much of the blurred desktop to let through, 0.0 to 1.0."""
        try:
            value = float(self.s.get("backdrop_strength", 0.6))
        except (TypeError, ValueError):
            value = 0.6
        return max(0.0, min(1.0, value))

    def set_backdrop_strength(self, value):
        self.s["backdrop_strength"] = round(max(0.0, min(1.0, float(value))), 3)
        self._schedule_save()
        # The bars have to follow, or the header and sidebar keep the opacity
        # they were given when the blur was last applied.
        strength = self._backdrop_strength() if self._blur_mode != "off" else 0.0
        for bar in (getattr(self, "_header", None),
                    getattr(self, "_sidebar", None)):
            if bar is not None:
                bar.set_strength(0.55 + 0.45 * (1.0 - strength))
        # The cached backdrop bakes the strength in, so it has to be dropped.
        self._backdrop.invalidate()
        self.update()
        self._refresh_backdrop_hint()

    def set_backdrop_blur(self, enabled):
        self.s["backdrop_blur"] = bool(enabled)
        self._schedule_save()
        self._apply_backdrop()
        self._refresh_backdrop_hint()

    def _refresh_backdrop_hint(self):
        """Say plainly which mode is actually running, not which was asked for."""
        hint = getattr(self, "_backdrop_hint", None)
        if hint is None:
            return
        if not self.s.get("backdrop_blur", True):
            key = "实时模糊已关闭"
            extra = "模糊强度要在开启实时模糊后才会生效"
        elif self._blur_mode == "acrylic":
            key = "实时模糊已启用（亚克力）"
            extra = ""
        elif self._blur_mode == "blurbehind":
            key = "实时模糊已启用（普通模糊）"
            extra = ""
        else:
            key = "当前环境不支持实时模糊，已回退为静态玻璃"
            extra = ""
        text = self._t(key)
        if extra:
            text += "，" + self._t(extra)
        hint.setText(text)

    # -------------------------------------------------------------- build
    def _build(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_header())
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)
        body.addWidget(self._build_sidebar())
        self._stack = QStackedWidget()
        self._stack.setObjectName("Surface")
        # A QStackedLayout defaults to 9px margins and 6px spacing; with a single
        # visible page that would inset every page inside the stack for no
        # reason.  QStackedWidget has no setSpacing, so go through its layout.
        self._stack.setContentsMargins(0, 0, 0, 0)
        self._stack.layout().setSpacing(0)
        body.addWidget(self._stack, 1)
        root.addLayout(body, 1)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._sync_corner_radius()
        self._sync_helper()
        self._track_windowed_rect()
        # The rows keep their height when the window resizes, but the sidebar's
        # own height changes, so the plate has to be re-read rather than assumed.
        # Skipped while a slide is running: the animation writes _plate_y every
        # frame and this would fight it.
        if self._plate_ready and self._plate_anim is None:
            self._sync_plate()
        if self.isVisible():
            # Cheap panes while the size is still changing; _remember_size puts
            # the bevel back once the drag has settled.
            _set_resizing(True)
            self._size_timer.start()

    def moveEvent(self, event):
        super().moveEvent(event)
        self._sync_helper()
        self._track_windowed_rect()

    def _track_windowed_rect(self):
        """Remember where the window really is while it is windowed.

        Windows maximises the window on its own for Win+Up and for a
        double-click on the title strip, and by the time the state change
        arrives the geometry is already the maximised one.  Keeping the last
        windowed rectangle here means there is a real one to come back to,
        instead of having to rebuild it from the saved default size.

        ``_restore_rect`` is kept in step with it.  A system maximise writes a
        fallback rectangle there, and if the window is then moved or resized
        while windowed, that stale value would still be used on the next
        minimise - which is how a window came back at 940x660 after the user
        had since resized it to 900x620 (probe_min_bisect.py variant B).
        """
        if self.isMaximized() or self.isMinimized() or self._animating_max:
            return
        if not self.isVisible():
            return
        rect = QRect(self.geometry())
        self._last_windowed_rect = rect
        self._restore_rect = rect

    def _sync_corner_radius(self):
        """Push the window's corner radius into the bars that reach a corner."""
        radius = self._corner_radius()
        for bar in (getattr(self, "_header", None),
                    getattr(self, "_sidebar", None)):
            if bar is not None:
                bar.set_corner_radius(radius)

    def _build_header(self):
        header = GlassBar("Header", "bottom")
        self._header = header
        # CONTROL_H + 2 * CAPTION_INSET, so a caption button sits exactly
        # CAPTION_INSET from the top edge and from the right edge.  It used to
        # be 52, which put the buttons 10px from the top while the layout's
        # right margin put them 4px from the right - a 6px difference that
        # tools/probe_caption_inset.py measured, and that the window's corner
        # made worse by eating a further 3px off the close button.
        header.setFixedHeight(T.CONTROL_H + 2 * T.CAPTION_INSET)
        lay = QHBoxLayout(header)
        lay.setContentsMargins(T.SPACE_LG, T.CAPTION_INSET,
                               T.CAPTION_INSET, T.CAPTION_INSET)
        lay.setSpacing(T.SPACE_MD)
        brand = QLabel("MacDrag")
        brand.setObjectName("Brand")
        lay.addWidget(brand)
        tag = QLabel(self._t("触控板工具"))
        tag.setObjectName("BrandTag")
        self._reg(tag, "触控板工具")
        lay.addWidget(tag)
        lay.addStretch(1)
        self._status = QLabel(self._t("运行中"))
        self._status.setObjectName("StateDot")
        self._reg(self._status, "运行中")
        lay.addWidget(self._status)
        # A compact language pill: it only ever shows a two or three letter
        # tag, so a 96px minimum left a large empty capsule.  The width is
        # driven by the text instead.
        # The language button sits directly beside the three caption buttons,
        # so it uses the same shape and height as they do: RADIUS_INNER,
        # CONTROL_H tall.  It used to be a 26px full capsule, which read as a
        # different kind of control next to them.
        self._lang_button = T.RoundButton("", "plain", palette=self._palette)
        self._lang_button.setObjectName("Language")
        self._lang_button.setMinimumWidth(0)
        self._lang_button.setFixedHeight(T.CONTROL_H)
        self._lang_button.set_caret(True)
        self._lang_button.clicked.connect(self._show_language_menu)
        lay.addWidget(self._lang_button)
        # The caption glyphs are vector geometry built from the button centre,
        # not font characters, so all three are centred by construction.
        self._caption = {}
        for glyph, tip, slot, name in (
                ("min", "最小化", self._animate_minimize, "Min"),
                ("max", "最大化", self._toggle_maximize, "Max"),
                ("close", "关闭", self.hide_window, "Close")):
            button = T.CaptionButton(
                glyph, palette=self._palette, danger=(name == "Close"))
            button.setObjectName("Caption")
            button.setToolTip(self._t(tip))
            # Registered as a tooltip, not as text: CaptionButton draws its
            # glyph as geometry and has no label to write.
            self._reg(button, tip, "tooltip")
            button.clicked.connect(slot)
            lay.addWidget(button)
            self._caption[name] = button
        return header

    def _build_sidebar(self):
        side = GlassBar("Sidebar", "right")
        self._sidebar = side
        # 254px in the reference, against a 40px plate - so the plate is about
        # a sixth of the sidebar.  The old 176px made every nav item a tight
        # pill with no room for an icon and a label to breathe.
        #
        # Not setFixedWidth: the sidebar collapses to icons, and the width is
        # animated, so it has to stay settable per frame.
        side.setMinimumWidth(T.NAV_COLLAPSED_W)
        side.setMaximumWidth(T.NAV_EXPANDED_W)
        lay = QVBoxLayout(side)
        # 10px on each side, matching the reference's plate inset exactly, so a
        # selected plate lines up with the sidebar's own edges.
        lay.setContentsMargins(10, T.SPACE_XL, 10, T.SPACE_LG)
        # NAV_ROW_PITCH - NAV_ROW_H: the reference's plates are 40px tall on a
        # 46px pitch, so the gap is 6.  At 2 the rows were 34px apart and the
        # list read as a dense block of pills instead of a list.
        lay.setSpacing(T.NAV_ROW_PITCH - T.NAV_ROW_H)
        self._nav_group = QButtonGroup(self)
        self._nav_group.setExclusive(True)
        self._nav = {}
        self._nav_sections = []
        self._nav_holders = []
        for index, (key, title) in enumerate(NAV):
            # A section heading before the first item of each group, as the
            # reference does.  Without it five items in a flat list have no
            # structure and the eye has nothing to anchor on.
            #
            # The heading is wrapped in a fixed-height holder rather than added
            # directly, so hiding it when the sidebar collapses does not move
            # the rows.  A bare QLabel that is hidden takes its height and the
            # spacing around it out of the layout with it, and the list jumped
            # 22px up on every collapse - a row the pointer was about to click
            # would slide out from under it mid-animation.
            if key in NAV_GROUPS:
                if index:
                    lay.addSpacing(T.SPACE_MD)
                holder = QWidget(side)
                holder.setFixedHeight(T.SECTION_H)
                holder_lay = QVBoxLayout(holder)
                holder_lay.setContentsMargins(0, 0, 0, 0)
                holder_lay.setSpacing(0)
                section = QLabel(self._t(NAV_GROUPS[key]))
                section.setObjectName("SectionLabel")
                self._reg(section, NAV_GROUPS[key])
                holder_lay.addWidget(section)
                holder_lay.addStretch(1)
                lay.addWidget(holder)
                lay.addSpacing(T.SPACE_XS)
                self._nav_sections.append((section, NAV_GROUPS[key]))
                self._nav_holders.append(holder)
            button = T.SoftButton(self._t(title), "nav",
                                  palette=self._palette,
                                  icon=NAV_ICONS.get(key))
            button.setObjectName("Nav")
            button.setCheckable(True)
            # A list row, so NAV_ROW_H rather than CONTROL_H - see the constant.
            button.setMinimumHeight(T.NAV_ROW_H)
            # The reference's icon starts 13px inside the plate.  _pad_h is the
            # label's inset, so the icon is placed from it and the gap after the
            # icon is NAV_ICON_GAP (20px in the reference, measured).
            button.set_padding(T.NAV_ICON_INSET, T.SPACE_SM)
            button.set_icon(NAV_ICONS.get(key), size=16.0, gap=T.NAV_ICON_GAP)
            button.set_alignment(Qt.AlignmentFlag.AlignLeft |
                                 Qt.AlignmentFlag.AlignVCenter)
            # The plate is drawn by the sidebar so it can slide between rows.
            button.set_external_plate(True)
            button.clicked.connect(lambda _c=False, k=key: self.show_page(k))
            self._nav_group.addButton(button, index)
            lay.addWidget(button)
            self._nav[key] = button
            self._reg(button, title)
        lay.addStretch(1)
        # The collapse toggle.  It sits at the bottom, above the footer, and is
        # the only control in the sidebar that is not a page - so it uses a
        # different icon and never joins the nav group.
        self._collapse_button = T.SoftButton("", "nav",
                                             palette=self._palette,
                                             icon="sidebar")
        self._collapse_button.setObjectName("Collapse")
        self._collapse_button.setCheckable(False)
        self._collapse_button.setMinimumHeight(T.NAV_ROW_H)
        self._collapse_button.set_padding(T.NAV_ICON_INSET, T.SPACE_SM)
        self._collapse_button.set_icon("sidebar", size=16.0,
                                       gap=T.NAV_ICON_GAP)
        self._collapse_button.set_icon(
            "sidebar_open" if self.s.get("sidebar_collapsed") else "sidebar",
            size=16.0, gap=T.NAV_ICON_GAP)
        self._collapse_button.setToolTip(
            self._t("展开侧栏" if self.s.get("sidebar_collapsed") else "折叠侧栏"))
        self._collapse_button.clicked.connect(self.toggle_sidebar)
        lay.addWidget(self._collapse_button)
        footer = QLabel("MacDrag · DewShine")
        footer.setObjectName("Footer")
        self._footer = footer
        lay.addWidget(footer)

        # 1.0 expanded, 0.0 collapsed.  A plain float rather than a Qt property
        # because it drives three things at once - the sidebar width, every row's
        # label fade, and the section headings - and a single animated value
        # keeps them in step by construction.
        self._sidebar_expand = 1.0
        self._sidebar_anim = None
        # The shared plate's current y, in the sidebar's coordinates, and the
        # animation that moves it.  A single float rather than a rect because
        # every row is the same height and the same width, so the x and the size
        # never change - only the y does.
        self._plate_y = 0.0
        self._plate_anim = None
        self._plate_ready = False
        return side

    # ------------------------------------------------------------- sidebar
    def _apply_sidebar_expand(self, value):
        """Push one expand value into the width, the rows and the headings."""
        value = float(max(0.0, min(1.0, value)))
        self._sidebar_expand = value
        width = (T.NAV_COLLAPSED_W
                 + (T.NAV_EXPANDED_W - T.NAV_COLLAPSED_W) * value)
        self._sidebar.setMinimumWidth(int(round(width)))
        self._sidebar.setMaximumWidth(int(round(width)))
        for button in self._nav.values():
            button.set_expand(value)
        self._collapse_button.set_expand(value)
        # Section headings have no icon to fall back on, so they fade out
        # rather than being squeezed.  A QLabel cannot fade, but the text can be
        # blanked once it is invisible - and its holder keeps its height, so the
        # rows do not move.  See _build_sidebar.
        blank = value <= 0.35
        for section, source in self._nav_sections:
            section.setText("" if blank else self._t(source))
        self._footer.setText("" if blank else "MacDrag · DewShine")
        # The rows move when the headings appear or disappear, so the plate has
        # to follow them.
        self._sync_plate()

    def _row_rect(self, key):
        """A nav row's geometry in the sidebar's coordinates."""
        button = self._nav.get(key)
        if button is None:
            return None
        origin = button.mapTo(self._sidebar, QPoint(0, 0))
        return QRectF(origin.x(), origin.y(), button.width(), button.height())

    def _sync_plate(self):
        """Put the shared plate on the selected row without animating.

        Used whenever the layout moved for a reason other than a page change -
        a collapse, a resize - so the plate never lags behind its row.
        """
        rect = self._row_rect(self._page)
        if rect is None:
            self._sidebar.set_plate(None)
            return
        # Before the first layout pass every row reports y=0, which is not a real
        # position - drawing a plate there would flash it at the top of the
        # sidebar on the first frame.  showEvent syncs it once the layout has run.
        if rect.top() <= 0.5:
            self._sidebar.set_plate(None)
            self._plate_ready = False
            return
        self._plate_y = rect.top()
        self._sidebar.set_plate(rect, 1.0)
        self._plate_ready = True

    def _animate_plate_to(self, key):
        """Slide the shared plate to ``key``'s row."""
        rect = self._row_rect(key)
        if rect is None:
            return
        if not self._plate_ready:
            # First placement: no travel to see, so just put it there.
            self._sync_plate()
            return
        start = self._plate_y
        end = rect.top()
        if abs(end - start) < 0.5:
            self._sync_plate()
            return
        if self._plate_anim is not None:
            self._plate_anim.stop()
        anim = QPropertyAnimation(self, b"plate_y", self)
        anim.setDuration(self._motion_duration(240))
        # OutQuint rather than OutCubic: the plate covers 40px and travels at
        # most ~180px, so the difference between a cubic and a quintic settle is
        # what makes it read as arriving rather than stopping.
        anim.setEasingCurve(QEasingCurve.Type.OutQuint)
        anim.setStartValue(start)
        anim.setEndValue(end)
        anim.valueChanged.connect(self._on_plate_y)
        self._plate_anim = anim
        anim.start()

    def _on_plate_y(self, value):
        self._plate_y = float(value)
        rect = self._row_rect(self._page)
        if rect is None:
            return
        self._sidebar.set_plate(
            QRectF(rect.left(), self._plate_y, rect.width(), rect.height()), 1.0)

    def _get_plate_y(self):
        return self._plate_y

    def _set_plate_y(self, value):
        self._on_plate_y(value)

    plate_y = Property(float, _get_plate_y, _set_plate_y)

    def toggle_sidebar(self):
        """Collapse to icons, or expand back to icon plus label."""
        target = 0.0 if self._sidebar_expand > 0.5 else 1.0
        self._animate_sidebar(target)
        self._collapse_button.set_icon(
            "sidebar_open" if target < 0.5 else "sidebar", size=16.0,
            gap=T.NAV_ICON_GAP)
        self._collapse_button.setToolTip(
            self._t("展开侧栏" if target < 0.5 else "折叠侧栏"))

    def _animate_sidebar(self, target):
        if self._sidebar_anim is not None:
            self._sidebar_anim.stop()
        anim = QPropertyAnimation(self, b"sidebar_expand", self)
        anim.setDuration(self._motion_duration(T.NAV_COLLAPSE_MS))
        # OutCubic for both directions: the width is already a large visible
        # change, and an in-out curve makes the first frames of a collapse look
        # like nothing happened.  The slight overshoot of OutBack on a width
        # animation reads as a layout glitch rather than as life.
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.setStartValue(self._sidebar_expand)
        anim.setEndValue(target)
        anim.valueChanged.connect(self._apply_sidebar_expand)
        self._sidebar_anim = anim
        anim.start()
        # Persist the choice, so the window opens the way it was left.
        self.s["sidebar_collapsed"] = bool(target < 0.5)
        self._schedule_save()

    def _get_sidebar_expand(self):
        return self._sidebar_expand

    def _set_sidebar_expand(self, value):
        self._apply_sidebar_expand(value)

    sidebar_expand = Property(float, _get_sidebar_expand, _set_sidebar_expand)

    def _new_page(self, key):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.verticalScrollBar().setSingleStep(18)
        page = QWidget()
        page.setObjectName("Surface")
        lay = QVBoxLayout(page)
        # Equal on all four sides.  It used to be SPACE_XL on the left and
        # SPACE_LG elsewhere, which made the page read as shifted rather than
        # framed - and it broke the concentric rule, because a pane inset by
        # different amounts on different sides cannot nest cleanly.
        lay.setContentsMargins(T.SPACE_LG, T.SPACE_LG, T.SPACE_LG, T.SPACE_LG)
        # Cards carry SHADOW_PAD on each side, so the gap between two panes is
        # this spacing plus two pads - 8 + 8 + 8 = 24px of real air.
        lay.setSpacing(T.SPACE_SM)
        title = QLabel(self._t(dict(NAV)[key]))
        title.setObjectName("PageTitle")
        self._reg(title, dict(NAV)[key])
        lay.addWidget(title)
        lay.addSpacing(T.SPACE_XS)
        scroll.setWidget(page)
        self._stack.addWidget(scroll)
        return lay

    # ------------------------------------------------------------ controls
    def _switch(self, key, default, on_change=None):
        widget = T.Switch(self.s.get(key, default), palette=self._palette)
        widget.toggled.connect(lambda value, k=key, cb=on_change: (
            self.set(k, value), cb(value) if cb else None))
        return lambda lay: lay.addWidget(widget)

    def _slider(self, key, lo, hi, step, formatter, on_change=None):
        widget = T.Slider(lo, hi, self.s.get(key, lo), step, palette=self._palette)
        value = QLabel(formatter(widget.value()))
        value.setObjectName("Value")
        value.setMinimumWidth(58)
        value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        def changed(raw):
            value.setText(formatter(widget.value()))
            self.set(key, widget.value())
            if on_change is not None:
                on_change(widget.value())

        widget.valueChanged.connect(changed)
        return lambda lay: (lay.addWidget(widget), lay.addWidget(value))

    def _chips(self, key, options, on_change=None):
        holder = QWidget()
        lay = QHBoxLayout(holder)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(T.SPACE_SM)
        group = QButtonGroup(holder)
        group.setExclusive(True)
        current = str(self.s.get(key, options[0][0]))
        for value, label in options:
            button = T.SoftButton(self._t(label), "ghost",
                                  palette=self._palette)
            button.setObjectName("Chip")
            button.setCheckable(True)
            button.setChecked(str(value) == current)
            button.clicked.connect(
                lambda _c=False, v=value: (self.set(key, v),
                                           on_change(v) if on_change else None))
            group.addButton(button)
            lay.addWidget(button)
            self._reg(button, label)
        return lambda parent_lay: parent_lay.addWidget(holder)

    # -------------------------------------------------------------- pages
    def _build_pages(self):
        lay = self._new_page("overview")
        hero = Card(self._t("三指轻触拖动"), self._t("轻放手指，移动即可拖动窗口、文件和选区。"))
        self._reg(hero.title, "三指轻触拖动")
        self._reg(hero.note, "轻放手指，移动即可拖动窗口、文件和选区。")
        hero_title, _ = hero.add_row(self._t("三指轻触拖动"), "",
                                     self._switch("enabled", True))
        self._reg(hero_title, "三指轻触拖动")
        self._state = QLabel(self._t("待命"))
        self._state.setObjectName("StateDot")
        self._reg(self._state, "待命")
        hero.body.addWidget(self._state)
        lay.addWidget(hero)
        preview = Card(self._t("触控板预览"))
        self._reg(preview.title, "触控板预览")
        self.preview = T.TouchPreview(palette=self._palette)
        self.preview.set_hint(self._t("在触控板上放下手指"))
        preview.body.addWidget(self.preview)
        stats = QWidget()
        stats_lay = QHBoxLayout(stats)
        stats_lay.setContentsMargins(0, T.SPACE_SM, 0, 0)
        stats_lay.setSpacing(T.SPACE_LG)
        self._stat = {}
        for key, label in (("count", "接触点"), ("drag_count", "本次拖动"),
                           ("button_down", "鼠标按下")):
            cell = QVBoxLayout()
            cell.setContentsMargins(0, 0, 0, 0)
            cell.setSpacing(T.SPACE_XS)
            name = QLabel(self._t(label))
            name.setObjectName("StatLabel")
            self._reg(name, label)
            value = QLabel("—")
            value.setObjectName("StatValue")
            cell.addWidget(name)
            cell.addWidget(value)
            stats_lay.addLayout(cell, 1)
            self._stat[key] = value
        preview.body.addWidget(stats)
        lay.addWidget(preview)

        device = Card(self._t("设备"))
        self._reg(device.title, "设备")
        self._device = QLabel(self._t("等待触控板数据…"))
        self._device.setObjectName("CardNote")
        self._device.setWordWrap(True)
        device.body.addWidget(self._device)
        lay.addWidget(device)
        lay.addStretch(1)

        lay = self._new_page("gesture")
        start = Card(self._t("触发"), self._t("决定用几根手指开始拖动，以及要移动多少才开始"))
        self._reg(start.title, "触发")
        self._reg(start.note, "决定用几根手指开始拖动，以及要移动多少才开始")
        self._reg(start.add_row(self._t("手指数"),
                                self._t("推荐 3 指；2 指更省力但可能与双指滚动抢手势"),
                                self._chips("fingers", ((2, "2 指"), (3, "3 指"), (4, "4 指"))))[0],
                 "手指数")
        self._reg(start.add_row(self._t("起步阈值"),
                                self._t("手指移动超过这个距离才真正开始拖动"),
                                self._slider("threshold", 1, 20, 1, lambda v: "%d px" % v))[0],
                 "起步阈值")
        lay.addWidget(start)

        feel = Card(self._t("手感"), self._t("数值越大，同样的手指位移光标移动得越远"))
        self._reg(feel.title, "手感")
        self._reg(feel.note, "数值越大，同样的手指位移光标移动得越远")
        for key, title, detail, lo, hi, step, fmt in (
                ("speed", "水平速度", "横向倍率", .6, 3.6, .05, lambda v: "×%.2f" % v),
                ("speed_y", "垂直速度", "纵向倍率，触控板比屏幕扁时适当调高", .6, 3.6, .05,
                 lambda v: "×%.2f" % v),
                ("smoothing", "平滑", "越低越顺滑但跟手稍慢，100% 完全跟手", .12, 1., .01,
                 lambda v: "%d%%" % round(v * 100))):
            title_label, detail_label = feel.add_row(
                self._t(title), self._t(detail), self._slider(key, lo, hi, step, fmt))
            self._reg(title_label, title)
            if detail_label:
                self._reg(detail_label, detail)
        lay.addWidget(feel)

        behavior = Card(self._t("行为"))
        self._reg(behavior.title, "行为")
        title_label, detail_label = behavior.add_row(
            self._t("拖拽锁定"), self._t("松开手指后继续拖动，再轻触一次结束"),
            self._switch("drag_lock", False))
        self._reg(title_label, "拖拽锁定")
        self._reg(detail_label, "松开手指后继续拖动，再轻触一次结束")
        title_label, detail_label = behavior.add_row(
            self._t("三指轻触（不移动）"), self._t("轻点一下执行的动作"),
            self._chips("tap_action", (("none", "无"), ("middle", "中键"),
                                       ("right", "右键"), ("left", "左键"))))
        self._reg(title_label, "三指轻触（不移动）")
        self._reg(detail_label, "轻点一下执行的动作")
        lay.addWidget(behavior)
        lay.addStretch(1)

        lay = self._new_page("advanced")
        look = Card(self._t("外观"),
                    self._t("液态玻璃：半透明面板、边缘折射倒角与柔和投影；可另开实时模糊背景"))
        self._reg(look.title, "外观")
        self._reg(look.note, "液态玻璃：半透明面板、边缘折射倒角与柔和投影；可另开实时模糊背景")
        title_label, detail_label = look.add_row(
            self._t("主题"), self._t("跟随系统会读取 Windows 的浅色/深色设置"),
            self._chips("theme", (("dark", "深色"), ("light", "浅色"),
                                  ("system", "跟随系统")),
                        on_change=self.set_theme))
        self._reg(title_label, "主题")
        self._reg(detail_label, "跟随系统会读取 Windows 的浅色/深色设置")
        title_label, detail_label = look.add_row(
            self._t("实时模糊背景"),
            self._t("由 Windows 合成器模糊窗口背后的桌面内容，不占用本程序性能"),
            self._switch("backdrop_blur", True,
                         lambda value: self.set_backdrop_blur(value)))
        self._reg(title_label, "实时模糊背景")
        self._reg(detail_label,
                  "由 Windows 合成器模糊窗口背后的桌面内容，不占用本程序性能")
        # The strength slider.  It is honest about what it does: Windows' accent
        # policy has no blur-radius field, and its tint was measured to be
        # ignored entirely on this build, so this controls how much of our own
        # page is painted over the blur - which is what reads as blur strength.
        title_label, detail_label = look.add_row(
            self._t("模糊强度"),
            self._t("调低会更通透，调高会让背景更柔和、更不抢眼"),
            self._slider("backdrop_strength", 0.0, 1.0, 0.05,
                         lambda v: "%d%%" % round(v * 100),
                         on_change=self.set_backdrop_strength))
        self._reg(title_label, "模糊强度")
        self._reg(detail_label, "调低会更通透，调高会让背景更柔和、更不抢眼")
        self._backdrop_hint = QLabel("")
        self._backdrop_hint.setObjectName("CardNote")
        self._backdrop_hint.setWordWrap(True)
        look.body.addSpacing(T.SPACE_XS)
        look.body.addWidget(self._backdrop_hint)
        title_label, detail_label = look.add_row(
            self._t("减弱动效"),
            self._t("减少窗口和侧栏的移动，保留操作反馈"),
            self._switch("reduced_motion", False))
        self._reg(title_label, "减弱动效")
        self._reg(detail_label, "减少窗口和侧栏的移动，保留操作反馈")
        lay.addWidget(look)

        check = Card(self._t("判定"))
        self._reg(check.title, "判定")
        title_label, detail_label = check.add_row(
            self._t("报告超时"), self._t("多久没收到触控板数据就当作手指已抬起"),
            self._slider("report_timeout", .1, .6, .02, lambda v: "%.2f s" % v))
        self._reg(title_label, "报告超时")
        self._reg(detail_label, "多久没收到触控板数据就当作手指已抬起")
        for key, title, detail, default in (
                ("ignore_when_pressed", "鼠标已按下时忽略",
                 "正在用物理按键拖动时，不再触发三指拖动", True),
                ("invert_x", "反转水平方向", "", False),
                ("invert_y", "反转垂直方向", "", False)):
            title_label, detail_label = check.add_row(
                self._t(title), self._t(detail) if detail else "",
                self._switch(key, default))
            self._reg(title_label, title)
            if detail_label:
                self._reg(detail_label, detail)
        lay.addWidget(check)

        system = Card(self._t("系统"), self._t("这些设置需要在 Windows 里配合调整"))
        self._reg(system.title, "系统")
        self._reg(system.note, "这些设置需要在 Windows 里配合调整")
        title_label, detail_label = system.add_row(
            self._t("开机自动启动"), self._t("登录后静默运行，托盘可见"),
            self._switch("startup", False))
        self._reg(title_label, "开机自动启动")
        self._reg(detail_label, "登录后静默运行，托盘可见")
        open_settings = T.SoftButton(self._t("打开 Windows 触控板设置"),
                                     "ghost", palette=self._palette)
        open_settings.setObjectName("Ghost")
        open_settings.set_padding(T.SPACE_LG, T.SPACE_SM)
        open_settings.clicked.connect(
            lambda _c=False: self._open_touchpad_settings())
        self._reg(open_settings, "打开 Windows 触控板设置")
        system.body.addSpacing(T.SPACE_SM)
        system.body.addWidget(open_settings, 0, Qt.AlignmentFlag.AlignLeft)
        hint = QLabel(self._t("建议：把「三指轻扫」设为「无」，否则三指拖动时可能同时弹出任务视图。"))
        hint.setObjectName("Hint")
        hint.setWordWrap(True)
        self._reg(hint, "建议：把「三指轻扫」设为「无」，否则三指拖动时可能同时弹出任务视图。")
        system.body.addSpacing(T.SPACE_SM)
        system.body.addWidget(hint)
        lay.addWidget(system)
        lay.addStretch(1)

        lay = self._new_page("debug")
        report = Card(self._t("原始报告"), self._t("从触控板收到的 HID 报告（最后 6 帧）"))
        self._reg(report.title, "原始报告")
        self._reg(report.note, "从触控板收到的 HID 报告（最后 6 帧）")
        self.txt_hex = QPlainTextEdit()
        self.txt_hex.setObjectName("Mono")
        self.txt_hex.setReadOnly(True)
        self.txt_hex.setFixedHeight(130)
        report.body.addWidget(self.txt_hex)
        lay.addWidget(report)

        history = Card(self._t("日志"))
        self._reg(history.title, "日志")
        self.txt_log = QPlainTextEdit()
        self.txt_log.setObjectName("Mono")
        self.txt_log.setReadOnly(True)
        self.txt_log.setFixedHeight(200)
        history.body.addWidget(self.txt_log)
        actions = QWidget()
        actions_lay = QHBoxLayout(actions)
        actions_lay.setContentsMargins(0, T.SPACE_SM, 0, 0)
        actions_lay.setSpacing(T.SPACE_SM)
        for title, slot in (("刷新", self._refresh_debug),
                            ("复制诊断信息", self._copy_diag),
                            ("打开日志文件", self._open_log)):
            button = T.SoftButton(self._t(title), "ghost",
                                  palette=self._palette)
            button.setObjectName("Ghost")
            button.set_padding(T.SPACE_LG, T.SPACE_SM)
            button.clicked.connect(lambda _c=False, s=slot: s())
            self._reg(button, title)
            actions_lay.addWidget(button)
        actions_lay.addStretch(1)
        history.body.addWidget(actions)
        title_label, detail_label = history.add_row(
            self._t("详细日志"), self._t("记录每一次拖动开始/结束"),
            self._switch("verbose", False, lambda value: setattr(self.log, "verbose", value)))
        self._reg(title_label, "详细日志")
        self._reg(detail_label, "记录每一次拖动开始/结束")
        lay.addWidget(history)
        lay.addStretch(1)

        lay = self._new_page("about")
        about = Card("MacDrag", self._t("把 macOS 的「三指拖动」搬到 Windows 精密触控板上。"))
        self._reg(about.note, "把 macOS 的「三指拖动」搬到 Windows 精密触控板上。")
        for line in ("· 直接读取触控板 HID 报告，识别触点数量与坐标",
                     "· 三指移动时合成鼠标按住 + 移动，抬手即松开",
                     "· 全程后台运行，托盘常驻，不注入任何驱动"):
            label = QLabel(self._t(line))
            label.setObjectName("CardNote")
            self._reg(label, line)
            about.body.addWidget(label)
        about.body.addSpacing(T.SPACE_MD)
        version = QLabel(self._t(VERSION))
        version.setObjectName("CardNote")
        self._reg(version, VERSION)
        about.body.addWidget(version)
        about.body.addSpacing(T.SPACE_MD)
        row = QWidget()
        row_lay = QHBoxLayout(row)
        row_lay.setContentsMargins(0, 0, 0, 0)
        row_lay.setSpacing(T.SPACE_SM)
        hide = T.SoftButton(self._t("隐藏到托盘"), "ghost",
                            palette=self._palette)
        hide.setObjectName("Ghost")
        hide.set_padding(T.SPACE_LG, T.SPACE_SM)
        hide.clicked.connect(lambda _c=False: self.hide_window())
        self._reg(hide, "隐藏到托盘")
        quit_button = T.SoftButton(self._t("退出 MacDrag"), "primary",
                                   palette=self._palette)
        quit_button.setObjectName("Primary")
        quit_button.set_padding(T.SPACE_LG, T.SPACE_SM)
        quit_button.clicked.connect(lambda _c=False: self.quit_app())
        self._reg(quit_button, "退出 MacDrag")
        row_lay.addWidget(hide)
        row_lay.addWidget(quit_button)
        row_lay.addStretch(1)
        about.body.addWidget(row)
        lay.addWidget(about)
        lay.addStretch(1)

    # -------------------------------------------------------------- pages
    def show_page(self, key):
        for index, (nav_key, _title) in enumerate(NAV):
            if nav_key == key:
                self._stack.setCurrentIndex(index)
                break
        else:
            return
        self._page = key
        self._nav[key].setChecked(True)
        # The plate travels to the new row instead of the old one vanishing and
        # a new one appearing.  setChecked above already moved the row's text
        # colour, so the plate arrives under a label that is already lit.
        self._animate_plate_to(key)
        if key == "debug":
            self._refresh_debug()

    # ------------------------------------------------------------ language
    def _show_language_menu(self):
        if not hasattr(self, "_lang_menu"):
            self._lang_menu = QMenu(self)
            self._lang_group = QActionGroup(self)
            self._lang_group.setExclusive(True)
            for code, label in LANGUAGES.items():
                action = QAction(label, self)
                action.setCheckable(True)
                action.setData(code)
                action.triggered.connect(lambda _c=False, c=code: self._set_language(c))
                self._lang_group.addAction(action)
                self._lang_menu.addAction(action)
        current = self.s.get("language", "zh-CN")
        for action in self._lang_group.actions():
            action.setChecked(action.data() == current)
        point = self._lang_button.mapToGlobal(
            QPoint(0, self._lang_button.height() + 4))
        self._popup(self._lang_menu, point)

    @staticmethod
    def _popup(menu, point):
        """Show a menu at a screen point (kept separate so tests can stub it)."""
        menu.exec(point)

    def _set_language(self, language, persist=True):
        if language not in LANGUAGES:
            language = "zh-CN"
        self.s["language"] = language
        if persist:
            self._schedule_save()
        # Korean and Japanese need their own font family; a Chinese face would
        # fall back per glyph and render with uneven weight and loose spacing.
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(T.build_stylesheet(
                1.0, font=T.font_for(language),
                theme=getattr(self, "_theme_name", T.DEFAULT_THEME)))
        # Logs written from now on follow the same language.
        setter = getattr(self.log, "set_language", None)
        if setter:
            setter(language)
        self._lang_button.setText(LANGUAGES[language])
        self.setWindowTitle("MacDrag · " + self._t("触控板工具"))
        for widget, source, kind in self._localized:
            if kind == "tooltip":
                widget.setToolTip(self._t(source))
            else:
                widget.setText(self._t(source))
        self._status_text = ""
        self._state_text = ""
        self._stat_text.clear()
        self._device_text = ""
        self.preview.set_hint(self._t("在触控板上放下手指"))
        self._refresh_backdrop_hint()
        self._refresh_status(self.engine.snapshot())
        setter = getattr(self.backend, "set_tooltip", None)
        if setter:
            setter("MacDrag · " + self._t("三指轻触拖动"))
        if self._page == "debug":
            self._refresh_debug()

    # ---------------------------------------------------------------- menus
    def _build_tray_menu(self):
        menu = QMenu(self)
        # QAction is not a QWidget, but it has setText, so the same registry
        # that re-translates widgets on a language change also covers menu
        # items.  Without this the labels freeze in whatever language was
        # active the first time the menu was opened.
        self._act_open = QAction(self._t("打开设置"), self)
        self._act_open.triggered.connect(self.show_window)
        self._reg(self._act_open, "打开设置")
        self._act_pause = QAction(self._t("暂停"), self)
        self._act_pause.triggered.connect(self.toggle_pause)
        self._act_startup = QAction(self._t("开机自动启动"), self)
        self._act_startup.setCheckable(True)
        self._act_startup.triggered.connect(
            lambda checked: self.set("startup", checked))
        self._reg(self._act_startup, "开机自动启动")
        self._act_quit = QAction(self._t("退出 MacDrag"), self)
        self._act_quit.triggered.connect(self.quit_app)
        self._reg(self._act_quit, "退出 MacDrag")
        menu.addAction(self._act_open)
        menu.addAction(self._act_pause)
        menu.addAction(self._act_startup)
        menu.addSeparator()
        menu.addAction(self._act_quit)
        return menu

    def show_tray_menu(self):
        if not hasattr(self, "_tray_menu"):
            self._tray_menu = self._build_tray_menu()
        # The pause item is the only one whose wording depends on state, so it
        # is refreshed here rather than through the _localized registry.
        self._act_pause.setText(self._t("继续运行" if self.s.get("paused") else "暂停"))
        self._act_startup.setChecked(bool(self.s.get("startup", False)))
        self._popup(self._tray_menu, QPoint(*wa.get_cursor()))

    # --------------------------------------------------------------- state
    def set(self, key, value):
        self.s[key] = value
        if key == "startup":
            self._apply_startup(value)
        self._schedule_save()
        if key in ("enabled", "paused", "fingers", "speed", "speed_y", "smoothing",
                   "threshold", "report_timeout", "invert_x", "invert_y"):
            self._status_text = ""
            self._refresh_status(self.engine.snapshot())

    def _schedule_save(self):
        if self._quitting:
            return
        self._save_timer.start()

    def toggle_pause(self):
        self.s["paused"] = not self.s.get("paused", False)
        if self.s["paused"]:
            self.engine.force_release()
        cfg.save(self.s)
        self._status_text = ""
        self._refresh_status(self.engine.snapshot())

    def _apply_startup(self, enable):
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                r"Software\Microsoft\Windows\CurrentVersion\Run",
                                0, winreg.KEY_SET_VALUE) as key:
                if enable:
                    if getattr(sys, "frozen", False):
                        command = '"%s"' % sys.executable
                    else:
                        pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
                        entry = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "run.pyw")
                        command = '"%s" "%s"' % (pythonw, os.path.abspath(entry))
                    winreg.SetValueEx(key, "MacDrag", 0, winreg.REG_SZ, command + " --background")
                else:
                    try:
                        winreg.DeleteValue(key, "MacDrag")
                    except FileNotFoundError:
                        pass
        except OSError as exc:
            self.log.write(self.log.t("开机自启设置失败: {0}", exc), "error")

    # --------------------------------------------------------------- poll
    def _refresh_status(self, snap):
        enabled = self.s.get("enabled", True)
        if not enabled:
            status, color = "已关闭", T.MUTED
        elif self.s.get("paused", False):
            status, color = "已暂停", T.WARN
        elif snap["state"] == "idle":
            status, color = "运行中", T.GREEN
        else:
            status, color = STATES.get(snap["state"], "待命"), T.GREEN
        if status != self._status_text:
            self._status_text = status
            self._status.setText(self._t(status))
            self._status.setStyleSheet("color: %s;" % color)

        state = STATES.get(snap["state"], "待命")
        if state != self._state_text:
            self._state_text = state
            self._state.setText(self._t(state))

    def _poll(self):
        if self._quitting or not self.isVisible():
            return
        try:
            snap = self.engine.snapshot()
            self._refresh_status(snap)
            if self._page == "overview":
                self.preview.set_points(snap["contacts"], snap["x_range"], snap["y_range"])
                for key in ("count", "drag_count", "button_down"):
                    value = (self._t("是" if snap[key] else "否")
                             if key == "button_down" else str(snap[key]))
                    if self._stat_text.get(key) != value:
                        self._stat_text[key] = value
                        self._stat[key].setText(value)
                now = time.monotonic()
                if now - self._last_device > 1.0:
                    self._last_device = now
                    diag = self.backend.diagnostics()
                    dev = diag.get("device") or {}
                    mode = (self._t("正常 · 单包 {0} 个触点槽", dev.get("contacts", 0))
                            if dev.get("ok") else self._t("等待触控板数据…"))
                    parts = (diag.get("device_path") or "").split("#")
                    detail = parts[1] if len(parts) > 1 else ""
                    text = "%s  ·  %s" % (mode, detail) if detail else mode
                    if text != self._device_text:
                        self._device_text = text
                        self._device.setText(text)
            elif self._page == "debug" and time.monotonic() - self._last_debug >= 1.0:
                self._refresh_debug()
            self._timer.setInterval(
                16 if self._page == "overview" and snap.get("contacts") else 120)
        except Exception as exc:
            self.log.write(self.log.t("界面刷新异常: {0}", exc), "error")

    # -------------------------------------------------------------- debug
    def _refresh_debug(self):
        self._last_debug = time.monotonic()
        diag = self.backend.diagnostics()
        self.txt_hex.setPlainText("\n".join(diag.get("hex") or []) or self._t("（暂无报告）"))
        self.txt_log.setPlainText("\n".join(self.log.lines[-50:]) or self._t("（暂无日志）"))

    def _copy_diag(self):
        snap, diag = self.engine.snapshot(), self.backend.diagnostics()
        lines = ["MacDrag 诊断",
                 "状态: %s  触点: %s  拖动次数: %s" % (snap["state"], snap["count"],
                                                  snap["drag_count"]),
                 "坐标范围: X%s Y%s" % (snap["x_range"], snap["y_range"]),
                 "倍率: %.3f / %.3f" % snap["scale"],
                 "设备: %s" % diag.get("device_path"),
                 "报告长度: %s  已收报告: %s" % (diag.get("report_len"),
                                             diag.get("raw_reports")),
                 "----- 原始报告 -----"] + list(diag.get("hex") or [])
        QGuiApplication.clipboard().setText("\n".join(lines))
        self.log.write(self.log.t("诊断信息已复制到剪贴板"))

    def _open_touchpad_settings(self):
        os.startfile("ms-settings:devices-touchpad")

    def _open_log(self):
        cfg.ensure_dir()
        os.startfile(cfg.APP_DIR)

    # ----------------------------------------------------------- lifecycle
    def _restore_size(self):
        try:
            width, height = map(int, str(self.s.get("window_size_dip", "")).split("x"))
        except ValueError:
            width, height = 940, 660
        screen = QGuiApplication.primaryScreen().availableGeometry()
        width = max(720, min(width, screen.width() - 40))
        height = max(480, min(height, screen.height() - 60))
        self.resize(QSize(width, height))
        self.move(QPoint(max(0, (screen.width() - width) // 2),
                         max(0, (screen.height() - height) // 2)))

    def _remember_size(self):
        # Unconditional: this timer is the only thing that ends cheap-pane mode,
        # so an early return below would leave every pane without a bevel for
        # the rest of the session.
        _set_resizing(False)
        if self.isMaximized() or self.isMinimized() or self._animating_max or self._quitting:
            return
        self.s["window_size_dip"] = "%dx%d" % (self.width(), self.height())

    def _corner_radius(self):
        """0 while maximized (the window fills the screen, so no corner)."""
        if self.isMaximized():
            return 0
        return T.RADIUS_LG

    def paintEvent(self, event):
        # Flat base plus two ambient glows, drawn once per paint.  This is the
        # surface the glass panes sit on; there is no desktop compositing.
        #
        # Everything is clipped to the window's squircle.  Nothing is painted
        # outside it, so those pixels keep alpha 0 and the DWM anti-aliases the
        # corner for free.  A CornerCutter overlay that erased alpha on top was
        # tried first and measured not to work: a child's DestinationOut only
        # touches that child's own layer, it never writes back into the
        # window's alpha, so the corner came out black instead of cut.
        painter = QPainter(self)
        radius = self._corner_radius()
        path = None
        if radius > 0:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            path = T.squircle_path_fast(QRectF(self.rect()), radius)
            painter.setClipPath(path)
        self._backdrop.draw(painter, QRectF(self.rect()), self._palette,
                            self._blur_mode != "off",
                            self._backdrop_strength())
        # Cover the ring just inside the edge where the helper is absent and the
        # desktop is therefore not blurred.  Only when the helper is actually
        # carrying the blur: with blur off this window paints its own opaque page
        # and there is no ring to hide.  The path is handed in rather than rebuilt
        # - this runs on every frame of a mouse resize.
        if self._blur_mode != "off":
            T.paint_blur_band(painter, QRectF(self.rect()), self._palette,
                              radius, path)
        painter.end()
        # No super().paintEvent() here.  QWidget's default implementation fills
        # the widget's background, and on a translucent window that fill lands
        # outside the clip as opaque black - which is exactly what was measured
        # in the corner (probe_corner_children.py: hiding every child left the
        # corner black, and removing only this call fixes it).

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._sync_corner_radius()
            # Windows can maximise this window without going through
            # _toggle_maximize - Win+Up, or a double-click on the title strip.
            # The glyph has to follow the real state, not just our own path.
            button = getattr(self, "_caption", {}).get("Max")
            if button is not None:
                button.set_glyph("restore" if self.isMaximized() else "max")
            # When Windows maximises the window itself, the rectangle to come
            # back to is whatever the window was really sitting at.  The old
            # code rebuilt it from the saved default size instead, which is why
            # a system maximise followed by a minimise came back at 940x660
            # rather than the actual 900x620 (probe_min_bisect.py variant B).
            if self.isMaximized() and not self._animating_max:
                tracked = getattr(self, "_last_windowed_rect", None)
                if tracked is not None and tracked.isValid():
                    self._restore_rect = QRect(tracked)
                elif self._restore_rect is None:
                    self._restore_rect = self._normal_rect_before_max()
            if self.isMinimized():
                self._was_minimized = True
                self._before_minimize = QRect(self._restore_rect or self.geometry())
                if self._animating_restore or self._animating_max:
                    self._stop_geometry_flights()
            elif self._was_minimized:
                self._was_minimized = False
                self._disarm_restore_hide()
                rect = self._before_minimize
                if not self.isMaximized() and rect.isValid():
                    # Apply after Qt consumes the native placement, never during a drag.
                    QTimer.singleShot(0, self, lambda: self._finish_native_restore(rect))

    def _finish_native_restore(self, rect):
        if (self.isVisible() and not self.isMinimized() and not self.isMaximized()
                and not self._animating_max and not self._animating_close
                and self.geometry() != rect):
            self.setGeometry(rect)

    def _arm_restore_hide(self):
        self._restore_pending = True
        self.setWindowOpacity(0.0)
        if self._helper is not None:
            self._helper.setWindowOpacity(0.0)

    def _disarm_restore_hide(self):
        self._restore_pending = False
        self.setWindowOpacity(1.0)
        if self._helper is not None:
            self._helper.setWindowOpacity(1.0)

    def _motion_duration(self, milliseconds):
        """Respect the user's accessibility preference on every window path."""
        return 0 if self.s.get("reduced_motion", False) else milliseconds

    def _stop_geometry_flights(self, keep=None):
        """Give geometry to one animation at a time, without jumping to its end."""
        pending = getattr(self, "_restore_pending", False)
        stopped = False
        for name, flag in (("_max_anim", "_animating_max"),
                           ("_min_anim", "_animating_min"),
                           ("_restore_anim", "_animating_restore"),
                           ("_close_anim", "_animating_close")):
            if name == keep:
                continue
            anim = getattr(self, name, None)
            if anim is not None and anim.state() == QAbstractAnimation.State.Running:
                anim.stop()
                setattr(self, flag, False)
                stopped = True

        if stopped or pending:
            self._disarm_restore_hide()
        return stopped

    def _toggle_maximize(self):
        """Interpolate only normal/maximized bounds; reverse from the current frame."""
        if self._animating_close:
            return
        self._stop_geometry_flights(keep="_max_anim")
        if self._max_anim is not None and self._max_anim.state() == \
                QAbstractAnimation.State.Running:
            # Clicking again mid-flight reverses from where it is, instead of
            # snapping to the end and starting over.  stop() does NOT emit
            # finished, so the flag has to be cleared by hand here - leaving it
            # set is what wedged the toggle after an interrupted flight.
            self._max_anim.stop()
            self._animating_max = False
            # Reverse: a flight heading for "max" now heads for "restore".
            maximising = self._flight_target != "max"
            # The geometry right now is a half-way rectangle, never a valid
            # restore target, so the stored one is kept as it is.
            keep_restore_rect = True
        else:
            maximising = not self.isMaximized()
            keep_restore_rect = False

        if maximising:
            # Remember where to come back to, before anything moves - but only
            # when genuinely starting a maximise.  Capturing it during a
            # reversal would store the mid-flight rectangle.
            if not keep_restore_rect:
                self._restore_rect = self.geometry()
            target = self._maximised_rect()
            self._flight_target = "max"
        else:
            target = getattr(self, "_restore_rect", None)
            if target is None or not target.isValid():
                self._restore_size()
                target = self.geometry()
            self._flight_target = "restore"
            # Coming down, the state has to come off before the geometry is
            # ours to move.
            self.setWindowState(
                self.windowState() & ~Qt.WindowState.WindowMaximized)
        self._sync_corner_radius()

        start = self.geometry()
        if start == target:
            self._animating_max = False
            self._set_maximised_state(maximising)
            return

        anim = QPropertyAnimation(self, b"geometry", self)
        anim.setDuration(self._motion_duration(225))
        anim.setEasingCurve(QEasingCurve.Type.InOutSine)
        anim.setStartValue(start)
        anim.setEndValue(target)

        def finish():
            self._animating_max = False
            self._set_maximised_state(maximising)

        anim.finished.connect(finish)
        self._animating_max = True
        if self._max_anim is not None:
            self._max_anim.deleteLater()
        self._max_anim = anim
        anim.start()

    def _animate_minimize(self):
        # Windows owns taskbar motion and the maximized placement.
        if self.isMinimized() or self._animating_close:
            return
        interrupted = self._animating_max
        self._stop_geometry_flights()
        if interrupted and self._restore_rect is not None:
            self.setGeometry(self._restore_rect)
        self.showMinimized()

    def _normal_rect_before_max(self):
        """Where the window sat before Windows maximised it.

        Read from the stored window size, because by the time
        WindowStateChange arrives the geometry is already the maximised one.
        """
        try:
            width, height = map(
                int, str(self.s.get("window_size_dip", "")).split("x"))
        except ValueError:
            width, height = 940, 660
        screen = QGuiApplication.primaryScreen().availableGeometry()
        width = max(720, min(width, screen.width() - 40))
        height = max(480, min(height, screen.height() - 60))
        return QRect(max(0, (screen.width() - width) // 2),
                     max(0, (screen.height() - height) // 2),
                     width, height)

    def _maximised_rect(self):
        """The rectangle a maximised window occupies on this screen."""
        screen = self.screen() or QGuiApplication.primaryScreen()
        # availableGeometry excludes the taskbar, which is what a maximised
        # window should fill.
        return screen.availableGeometry()

    def _set_maximised_state(self, maximised):
        """Settle into the real window state once the animation has landed."""
        if maximised:
            self.setWindowState(
                self.windowState() | Qt.WindowState.WindowMaximized)
        else:
            self.setWindowState(
                self.windowState() & ~Qt.WindowState.WindowMaximized)
        # The caption glyph follows the state: a square to maximise, two
        # offset squares to restore.
        button = self._caption.get("Max")
        if button is not None:
            button.set_glyph("restore" if maximised else "max")
        self._sync_corner_radius()
        self.update()

    def hide_window(self):
        # Shrink away first when the window is actually on screen.  The size is
        # saved before the flight, not after: the flight moves the geometry, and
        # _remember_size would otherwise record the shrunken rectangle.
        self._remember_size()
        cfg.save(self.s)
        if self._animating_close:
            return
        if self.isVisible() and not self.isMinimized():
            self._start_close_flight(self.hide)
            return
        # Already off screen, so there is no flight and therefore nothing to put
        # the opacity back - and a minimise has armed it.  Leaving it armed would
        # make the window invisible the next time it is shown from the tray.
        self._disarm_restore_hide()
        self.hide()

    def showEvent(self, event):
        super().showEvent(event)
        # Never let a hidden restore leave the window invisible.  The opacity is
        # only raised by _animate_restore, and there are paths that show the
        # window without ever reaching it - hiding to the tray and showing again,
        # or a close while minimised.  A window stuck at opacity 0 is the worst
        # failure this mechanism can produce, so the invariant is enforced where
        # every path converges rather than at each one.
        #
        # _restore_pending means "a grow-back flight is queued", so a restore
        # that is legitimately waiting is left alone; everything else gets its
        # opacity back.  An earlier version tested isMinimized() here instead,
        # and case E of tools/probe_restore_paths.py showed why that is wrong:
        # after a close while minimised the window is shown with the minimised
        # flag still set, so the guard skipped it and the window stayed
        # invisible forever.
        if not self._restore_pending:
            self._disarm_restore_hide()
        # The helper carries the blur behind this window, so it has to appear and
        # disappear with it - and sit behind it, because a helper left above the
        # real window covers it with an empty translucent sheet.
        helper = self._helper
        if helper is not None and self._blur_mode != "off":
            # Placed by _sync_helper only - see _apply_backdrop for why Qt's
            # setGeometry must not be used to position it.
            helper.resize(max(1, self.width() - 2 * T.BLUR_INSET),
                          max(1, self.height() - 2 * T.BLUR_INSET))
            helper.show()
            helper.lower()
            self._sync_helper()
        # resize() and move() before the window is shown leave no trace in
        # _track_windowed_rect, because it deliberately ignores an invisible
        # window.  Seeding here means the first system maximise has a real
        # rectangle to come back to.
        self._track_windowed_rect()
        # The shared nav plate needs real row geometry, which only exists once
        # the layout has run - so this is the first place it can be placed.
        if not self._plate_ready:
            self._sync_plate()

    def hideEvent(self, event):
        super().hideEvent(event)
        # The glass layer is a separate top-level window.
        helper = self._helper
        if helper is not None:
            helper.hide()
        if self._restore_pending:
            return
        self.setWindowOpacity(1.0)

    def show_window(self):
        if self._animating_close:
            if getattr(self, '_exit_requested', False):
                return
            opacity = self.windowOpacity()
            self._stop_geometry_flights()
            self.setWindowOpacity(opacity)
            self._fade(True)
        elif not self.isVisible() and not self.isMinimized():
            self._arm_restore_hide()
            self.show()
            self._animate_restore(False)
        else:
            self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowState.WindowMinimized)
        self.raise_()
        self.activateWindow()
        self._timer.setInterval(60)
        self._timer.start()    # ------------------------------------------------------- restore / close

    def _fade(self, opening, then=None):
        name = '_restore_anim' if opening else '_close_anim'
        flag = '_animating_restore' if opening else '_animating_close'
        old = getattr(self, name, None)
        if old is not None:
            old.deleteLater()
        anim = QPropertyAnimation(self, b'windowOpacity', self)
        setattr(self, name, anim)
        setattr(self, flag, True)
        anim.setStartValue(self.windowOpacity())
        anim.setEndValue(1.0 if opening else 0.0)
        anim.setDuration(self._motion_duration(155 if opening else 115))
        anim.setEasingCurve(QEasingCurve.Type.OutQuad if opening else QEasingCurve.Type.InOutSine)
        def sync(value):
            if self._helper is not None:
                self._helper.setWindowOpacity(float(value))
        def finish():
            setattr(self, flag, False)
            if then is not None:
                then()
            self._disarm_restore_hide()
        anim.valueChanged.connect(sync)
        anim.finished.connect(finish)
        anim.start()

    def _animate_restore(self, from_taskbar=True):
        self._restore_pending = False
        if not self.isVisible() or self.isMinimized() or self._animating_close:
            self._disarm_restore_hide()
            return
        self._fade(True)

    def _start_close_flight(self, then):
        if self._animating_close:
            return
        opacity = self.windowOpacity()
        was_max = self._animating_max
        self._stop_geometry_flights()
        if was_max and self._restore_rect is not None:
            rect = QRect(self._restore_rect)
            action = then
            def then():
                action()
                if not self._quitting:
                    self.setGeometry(rect)
        self.setWindowOpacity(opacity)
        self._fade(False, then)

    def _on_command(self, command):
        if command == "show":
            self.show_window()
        elif command == "toggle_pause":
            self.toggle_pause()
        elif command == "toggle_startup":
            self.set("startup", not self.s.get("startup", False))
        elif command == "tray_menu":
            self.show_tray_menu()
        elif command == "quit":
            self.quit_app()

    def closeEvent(self, event):
        if self._quitting:
            event.accept()
            return
        event.ignore()
        self.hide_window()

    def quit_app(self):
        if self._quitting:
            return
        # If the window is on screen, let it shrink away first; if it is already
        # hidden in the tray there is nothing to animate and the quit has to
        # happen now, or a tray quit would take 200ms to do nothing visible.
        if self.isVisible() and not self._animating_close:
            self._exit_requested = True
            self._start_close_flight(self._really_quit)
            return
        self._really_quit()

    def _really_quit(self):
        if self._quitting:
            return
        self._quitting = True
        self._timer.stop()
        # Release first: saving settings must never block letting go of
        # the synthetic mouse button.
        try:
            self.engine.force_release()
        except Exception:
            pass
        try:
            self._remember_size()
            cfg.save(self.s)
        finally:
            # The helper owns a native window of its own; it is not a child, so
            # nothing else is going to tear it down and it would outlive the
            # process on some paths.
            if self._helper is not None:
                self._helper.disarm()
                self._helper.deleteLater()
                self._helper = None
            self.backend.stop()
            QApplication.instance().quit()


def run(settings, engine, backend, log, icon_path):
    """Deprecated helper kept for tooling; run.pyw drives the loop directly."""
    raise NotImplementedError("use run.pyw")


def _is_interactive(self, point):
    """A control occupies this pixel of the title strip? Then don't drag.

    Only widgets that actually handle a click count; the labels in the title
    strip stay draggable, exactly like a native caption.
    """
    child = self.childAt(point)
    while child is not None and child is not self:
        if child.objectName() in ("Language", "Caption"):
            return True
        child = child.parentWidget()
    return False

MainWindow._is_interactive = _is_interactive
