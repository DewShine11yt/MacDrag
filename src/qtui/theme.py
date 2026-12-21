"""Qt theme: two palettes, fonts, one stylesheet, and static liquid-glass paint.

Design rules that keep it responsive (this is the whole point of the Qt port):

* Everything here is painting-only. No layout is computed in Python during a
  paint, no widget is re-created per frame, and no Qt property animation runs
  unless it is cheap (the switch's knob slide is the single exception).
* The glass is drawn with plain shapes in a QPainter. There is deliberately no
  QGraphicsBlurEffect anywhere: on Windows that forces a software render path,
  and it is exactly what made the earlier builds feel slow while dragging or
  resizing. Static layers only - shadow, translucent fill, sheen, top
  highlight, hairline rim.
* Dark and light share one stylesheet and one paint_glass(); a Palette only
  supplies values, so switching themes never rebuilds a widget.
"""
from PySide6.QtCore import (QEasingCurve, QPropertyAnimation, QRectF, QSize, Qt,
                            QPointF, Property, Signal)
from PySide6.QtGui import (QColor, QFont, QFontMetrics, QImage,
                           QLinearGradient, QPainter, QPainterPath, QPen,
                           QPixmap, QRadialGradient, QTransform)
from PySide6.QtWidgets import QAbstractButton, QWidget

from qtui.icons import draw_icon

import math

# ------------------------------------------------------------------ scale
# One type ladder, five steps, never closer than 2px.  The old sheet had 15/13
# and 13/12 one pixel apart, which reads as a mistake rather than a hierarchy.
SIZE_TITLE = 22
SIZE_STAT = 20
SIZE_HEAD = 16
SIZE_BODY = 14
SIZE_NOTE = 12

# Five gaps, used everywhere.  The old layout had eight scattered values
# (3/4/6/8/10/14/16/18), which is how a UI starts to look assembled by accident.
SPACE_XS = 4
SPACE_SM = 8
SPACE_MD = 12
SPACE_LG = 16
SPACE_XL = 24

RADIUS_SM = 8
RADIUS_MD = 12
RADIUS_LG = 16

# Concentric corners
# -------------------
# When a rounded shape sits inside another with a gap g between them, the two
# arcs are only concentric when inner = outer - g.  Get it wrong and the gap
# pinches at the corner while staying g along the edges, which is most of what
# makes nested panels look assembled rather than designed.
#
# But that only bites while g < outer.  Once the gap is at least the outer
# radius, the outer arc has finished before the inner shape begins, so no inner
# radius can pinch against it and the rule stops applying.  That is the case
# here: a card insets its content by SPACE_LG (16), which equals the card's own
# RADIUS_LG, so controls inside it are free to be RADIUS_SM.
#
# RADIUS_INNER is therefore the radius for controls that live inside a pane -
# not a subtraction, and deliberately asserted rather than derived, so that
# changing the card inset without thinking about it fails loudly here instead
# of quietly pinching every control in the window.
RADIUS_INNER = RADIUS_SM
assert SPACE_LG >= RADIUS_LG, (
    "card content inset %g is smaller than the card radius %g: controls inside "
    "it now need inner = outer - gap to stay concentric"
    % (SPACE_LG, RADIUS_LG))


def concentric_inner(outer_radius, gap):
    """Radius a shape should have, sitting ``gap`` inside ``outer_radius``.

    Returns None when the gap is large enough that no inner radius can pinch -
    the caller is then free to use whatever its own scale says.
    """
    if gap >= outer_radius:
        return None
    return max(0.0, outer_radius - gap)


# One height for every interactive control, so a nav item, a caption button and
# a language pill sitting in the same row share a rhythm.  The window header is
# 52px, which is this plus 2 * 10 of air.
CONTROL_H = 32

# The gap between the window's own edge and a caption button that sits against
# it.  It has to be the same on the top and on the right, or the three buttons
# look pushed into the corner - tools/probe_caption_inset.py measured 10px above
# and 4px on the right, a difference of 6px, and the corner itself then ate 3px
# more off the close button's top-right.
#
# 8 rather than 4, because that is also what the concentric rule wants here:
# the window's corner is RADIUS_LG (16) and a caption button's is RADIUS_INNER
# (8), so a gap of 8 makes the two arcs concentric.  At 4 the inner radius would
# have to be 12 for the same effect, and the buttons would read as part of the
# window's outline rather than as controls floating inside it.
CAPTION_INSET = SPACE_SM
assert CAPTION_INSET == RADIUS_LG - RADIUS_INNER, (
    "caption inset %g does not make the button corner concentric with the "
    "window corner: RADIUS_LG - RADIUS_INNER is %g"
    % (CAPTION_INSET, RADIUS_LG - RADIUS_INNER))

# A nav row is taller than a control on purpose.  The reference sidebar
# measures its selected plate at 40px with a 46px pitch (tools/
# probe_sidebar_ref.py: plates at y=143..182 and y=405..444, both exactly 40
# tall), and at 32 the rows sat 34px apart - tight enough that the icon and the
# label read as one blob and the list lost the calm it has in the reference.
#
# This is deliberately NOT CONTROL_H: that one keeps a nav item, a caption
# button and a language pill on one rhythm when they share a row, and none of
# those is a list row.
NAV_ROW_H = 40
NAV_ROW_PITCH = 46
# Icon-to-label gap.  The reference puts its icon at x 23..38 and its label at
# x 58, so the gap is 20px - wider than the icon's own 13px inset from the
# plate, which is what stops the pair reading as a single mark.  At 10px it did.
NAV_ICON_GAP = 20
# The icon's left inset from the plate, 13px in the reference (plate starts at
# x=10, ink at x=23).
NAV_ICON_INSET = 13

# Collapsed sidebar.  Only the icons stay, so the width is the icon plus the
# same 13px inset on each side: 16 + 13 + 13 = 42, rounded to 48 so the plate
# still has a little air around the glyph.  Anything narrower and the selected
# plate's rounded corners start eating the icon.
NAV_COLLAPSED_W = 48
# The expanded width, which _build_sidebar used to hardcode.
NAV_EXPANDED_W = 232
# How long the collapse takes.  Long enough to see the labels leave, short
# enough that it never delays a click; the easing does the smoothness.
NAV_COLLAPSE_MS = 260
# A section heading's height, held fixed so that blanking it during a collapse
# does not move the rows below it.  The label itself is shorter than this; the
# rest is the air the heading needs.
SECTION_H = 22

# ------------------------------------------------------------------ window flight
# How long Windows keeps overriding our geometry after a restore from minimised.
#
# Measured (tools/probe_restore_timeline.py): a setGeometry issued 0-220ms after
# the restore is thrown away and the window snaps back to Windows' remembered
# rectangle; from 260ms on it survives.  That is why the return trip cannot start
# its animation immediately - the first frames would be discarded and the window
# would appear to sit still and then jump.
#
# The value is the first delay that survived, with no margin subtracted: adding
# margin costs visible time at the start of every restore, and the measurement
# was taken on this machine at 125% on a remote desktop, where the timing is if
# anything slower than on a real local session.
RESTORE_SETTLE_MS = 260
# The restore grows back from the taskbar, so it is the mirror of the minimise:
# the same 200ms, but easing out instead of in.
RESTORE_MS = 220
# Closing, both kinds.  Short on purpose - a window that lingers on the way out
# reads as sluggish, and the user has already decided they want it gone.
CLOSE_MS = 200

# A pane reserves this much room on every side so its soft shadow has somewhere
# to fall.  A widget clips its own paint, so without the inset the shadow would
# simply be cut off and the pane would look like a flat box again.
#
# It is also a layout token: a card's contents margins are ``SPACE_LG + pad`` and
# the visual gap between two stacked cards is ``spacing + 2 * pad``, so it cannot
# be raised to fit a longer shadow without loosening the whole page.  Instead the
# shadow is shaped to fit inside it - see ``paint_glass``.
SHADOW_PAD = 8


# ------------------------------------------------- the two-window blur route
# Why the window's blur lives on a second window
# ------------------------------------------------
# A window on Windows 10 19045 cannot be both blurred by the DWM and rounded at
# the corners.  Measured at the screen, not reasoned about:
#
#   acrylic + squircle clip          corner (71,75,80)   filled
#   acrylic + SetWindowRgn           corner (72,75,80)   filled  (rgn kind=3 applied)
#   region set first, then acrylic    corner (72,75,80)   filled
#   layered + region + acrylic        corner (72,75,80)   filled
#   layered + region, no accent       corner (0,0,0)      CUT
#
# so any accent policy at all costs the corner its alpha.  ``DwmEnableBlurBehind
# Window`` looks like the way out and is not: it returns hr=0 and does not blur
# (swing 185.0, byte-identical to no blur at all), and
# ``DWMWA_WINDOW_CORNER_PREFERENCE`` does not exist on this build (E_INVALIDARG).
#
# What works is splitting the job across two windows:
#
#   A  carries the acrylic, square, inset by BLUR_INSET
#   B  the real window, per-pixel alpha, squircle-clipped, NO accent policy
#
# B's body is translucent paint, so the compositor shows A's blur through it, and
# B's corner cut falls outside A so it shows the real desktop.  Measured:
# corner (251,252,252) CUT with body swing 14.0 BLURRED.
#
# The cost is a ring: A is a rectangle inset from B, so there is a band just
# inside B's edge where the desktop is NOT blurred.  Every number below comes
# from measuring it rather than choosing it.
BLUR_INSET = 4
# Inset scan (tools/probe_inset_scan.py): inset 0 and 2 leak - 97 and 64 blurred
# pixels fall outside B's squircle and the corner goes dark on a white desktop
# (darkest 56.9).  Inset >= 4 is clean.  The geometric bound for a circular
# corner of radius 16 is d >= 4.7, and a superellipse is fatter than a circle, so
# 4 is consistent with the shape rather than lucky.
BLUR_BAND = 4
# Ring width at each inset (tools/probe_band_width.py): inset 4 leaves 5px of
# unblurred ring, inset 6 leaves 8px, inset 8 leaves 10px.  A band of 4 covers
# the ring at inset 4 with nothing showing; 3 leaves white (194.7).
#
# A fade cannot be used instead (tools/probe_corner_fade.py): all five fade
# variants leak at the corner, where the ramp's inner rings are already thin, and
# show the unblurred stripe as a bright notch.  Only a hard band has no notch.
#
# The band is drawn with a pen of twice this width along the squircle path, so
# half of it lands inside the clip - which is why the pen width is doubled.
BLUR_BAND_EDGE = ("#1E2A3B", "#303E52")
# Band colour (tools/probe_band_width.py).  The band is opaque while the
# interior is translucent over a blur, so the raw body colour reads as a dark
# frame: lum 36.1 against an interior of 81.4.  A lighter edge (48,62,82) sits
# at lum 60.1, close enough to the interior to read as glass rather than as a
# border.  Per theme, because the interior's own luminance moves with the theme.
BLUR_BAND_EDGE_DARK = "#303E52"
BLUR_BAND_EDGE_LIGHT = "#DCE4EE"


def blur_band_colour(palette):
    """The opaque colour that covers the unblurred ring, for this palette.

    Not the body colour: an opaque band in the body colour is darker than the
    blurred interior it encloses and reads as a frame, while a lighter one reads
    as the glass's own edge.  Measured at lum 36.1 vs 60.1 against an interior
    of 81.4.
    """
    if palette.name == "light":
        return QColor(BLUR_BAND_EDGE_LIGHT)
    return QColor(BLUR_BAND_EDGE_DARK)


# ------------------------------------------------------------------ corners
# Why not addRoundedRect
# ----------------------
# A circular arc meeting a straight edge is tangent-continuous (G1) but its
# curvature jumps from 0 to 1/r at the join.  The eye reads that step as a
# faint crease - this is what "hard cut" means.  A superellipse corner has
# curvature that eases in from 0, so there is no crease to see.
#
# Measured with tools/probe_corner.py at 0.5px inside the corner:
#   radius 8   circular arc 0.125000   n=3.0 0.015638   n=3.5 0.004910
#   radius 16  circular arc 0.062498   n=3.0 0.003927   n=3.5 0.000862
#
# The cost, and why the exponent is graded by radius
# --------------------------------------------------
# A squircle concentrates curvature at the diagonal.  Peak curvature times
# radius is a scale invariant, so the ratio is the same at every size:
#   n=3.0 -> 1.78x a circle     n=3.5 -> 2.16x     n=4.0 -> 2.52x
# A high exponent on a small control therefore turns the diagonal into a
# visible point: at radius 8, n=4.0 leaves an effective diagonal radius of
# 3.2px.  So the exponent rises with radius instead of being one constant.
# The mapping is continuous, so two sizes never disagree at a shared edge.
#
# Pills are exempt.  When radius is half the height the curve spans the whole
# end and there is no straight edge left to ease into; raising n there only
# flattens the ends into points.  They stay circular.
def corner_exponent(radius):
    """Superellipse exponent for a corner of this radius (2.0 = plain circle)."""
    return max(2.8, min(3.8, 2.6 + radius / 24.0))


def squircle_path(rect, radius, exponent=None, steps=None):
    """A rounded rect whose corners are G2-continuous superellipse arcs.

    The corner extent stays equal to ``radius``, so the shape occupies exactly
    the same box as ``addRoundedRect`` and no layout has to change - only the
    distribution of curvature inside the corner differs.
    """
    r = max(0.0, min(float(radius), rect.width() / 2.0, rect.height() / 2.0))
    path = QPainterPath()
    if r <= 0.5:
        path.addRect(rect)
        return path
    # A full pill has no straight edge to ease into; a squircle would only
    # flatten its ends.
    if r >= min(rect.width(), rect.height()) / 2.0 - 0.01:
        path.addRoundedRect(rect, r, r)
        return path

    n = corner_exponent(r) if exponent is None else float(exponent)
    if abs(n - 2.0) < 1e-6:
        path.addRoundedRect(rect, r, r)
        return path
    if steps is None:
        steps = max(12, min(48, int(r * 2)))

    left, top = rect.left(), rect.top()
    right, bottom = rect.right(), rect.bottom()
    # Each corner is a quarter superellipse measured from the corner's own
    # centre, exactly like a circular arc but with |cos|^p / |sin|^p instead of
    # cos / sin.  p = 2 reproduces the circle.
    #
    #   (centre x, centre y, start angle, end angle, x sign, y sign)
    #
    # The sweep direction is what matters, and getting it wrong is subtle: the
    # traversal is clockwise starting on the top edge, so the top-right corner
    # runs from the top edge to the right edge, i.e. from angle 90 DOWN to 0.
    # Sweeping 0 -> 90 instead traces the same curve backwards, and because the
    # path is built with lineTo the wrong end point is joined diagonally to the
    # previous corner - the pane loses its top edge and every corner dents
    # inward.  That is the bug the user saw.
    #
    #   top-right     (right-r, top)     -> (right, top+r)      90 -> 0
    #   bottom-right  (right, bottom-r)  -> (right-r, bottom)    0 -> 90
    #   bottom-left   (left+r, bottom)   -> (left, bottom-r)    90 -> 0
    #   top-left      (left, top+r)      -> (left+r, top)        0 -> 90
    corners = (
        (right - r, top + r, 90.0, 0.0, 1, -1),
        (right - r, bottom - r, 0.0, 90.0, 1, 1),
        (left + r, bottom - r, 90.0, 0.0, -1, 1),
        (left + r, top + r, 0.0, 90.0, -1, -1),
    )
    power = 2.0 / n

    def point(cx, cy, degrees, sx, sy):
        angle = math.radians(degrees)
        return QPointF(cx + sx * r * (abs(math.cos(angle)) ** power),
                       cy + sy * r * (abs(math.sin(angle)) ** power))

    path.moveTo(point(corners[3][0], corners[3][1], 90.0, -1, -1))
    for cx, cy, a0, a1, sx, sy in corners:
        # Enter along the straight edge, then sweep the corner.
        path.lineTo(point(cx, cy, a0, sx, sy))
        for i in range(1, steps + 1):
            path.lineTo(point(cx, cy, a0 + (a1 - a0) * i / steps, sx, sy))
    path.closeSubpath()
    return path


# --------------------------------------------------------- cached corner arc
# The points above are pure trigonometry, and they depend on the radius alone -
# not on the rect the corner is being placed into.  A pane's outline is built
# from four of them and paint_glass needs thirteen outlines per pane (five
# shadow layers, the body, the sheen, and one per bevel inset step), so the same
# 32-point arc per corner was being recomputed with pow() hundreds of times per
# frame.
#
# Measured (tools/probe_glass_parts.py): one squircle_path 0.190ms, thirteen
# 2.41ms - 74% of paint_glass's 3.25ms was path construction and nothing else.
# Caching the offsets per radius takes that to 0.383ms for thirteen, 6.7x
# cheaper, and the rasterised result is pixel-identical
# (tools/probe_path_build.py).  That matters most on the resize path, where the
# pane changes size every frame so nothing about the finished pane can be
# cached, but the corner arc still never changes.
#
# The dict is keyed by rounded radius, so it holds a handful of entries - one
# per inset step, plus the pills' full radius.  Inset steps are fractional
# (1.0, 2.0, 3.0 ...), and a rounded key keeps them from accumulating during an
# animation that sweeps a radius.
_CORNER_CACHE = {}


def _corner_offsets(radius):
    """Offsets of one quarter superellipse arc, measured from its centre.

    Returns ``(steps, [(dx, dy), ...])`` running from the top-edge end (angle
    90) round to the side-edge start (angle 0), for a corner of this radius.
    """
    key = round(float(radius), 3)
    hit = _CORNER_CACHE.get(key)
    if hit is not None:
        return hit
    r = key
    power = 2.0 / corner_exponent(r)
    steps = max(12, min(48, int(r * 2)))
    points = []
    for i in range(steps + 1):
        angle = math.radians(90.0 - 90.0 * i / steps)
        points.append((r * (abs(math.cos(angle)) ** power),
                       r * (abs(math.sin(angle)) ** power)))
    if len(_CORNER_CACHE) > 512:
        _CORNER_CACHE.clear()
    _CORNER_CACHE[key] = (steps, points)
    return _CORNER_CACHE[key]


def squircle_path_fast(rect, radius):
    """``squircle_path`` without recomputing the corner arcs.

    Same traversal order and same geometry as ``squircle_path`` - the two are
    rasterised and compared pixel for pixel in tools/probe_path_build.py, and
    match exactly - but the arcs come from ``_corner_offsets`` instead of being
    derived again.
    """
    r = max(0.0, min(float(radius), rect.width() / 2.0, rect.height() / 2.0))
    path = QPainterPath()
    if r <= 0.5:
        path.addRect(rect)
        return path
    if r >= min(rect.width(), rect.height()) / 2.0 - 0.01:
        path.addRoundedRect(rect, r, r)
        return path

    _steps, pts = _corner_offsets(r)
    left, top = rect.left(), rect.top()
    right, bottom = rect.right(), rect.bottom()

    # Clockwise from the top edge, same as squircle_path.
    path.moveTo(left + r, top)
    for dx, dy in pts:                       # top-right, 90 -> 0
        path.lineTo(right - r + dx, top + r - dy)
    for dx, dy in reversed(pts):             # bottom-right, 0 -> 90
        path.lineTo(right - r + dx, bottom - r + dy)
    for dx, dy in pts:                       # bottom-left, 90 -> 0
        path.lineTo(left + r - dx, bottom - r + dy)
    for dx, dy in reversed(pts):             # top-left, 0 -> 90
        path.lineTo(left + r - dx, top + r - dy)
    path.closeSubpath()
    return path


class Palette(object):
    """Semantic colour roles.

    Every role means the same thing in both themes, so the stylesheet and the
    glass painter are each written once.  A role is a hex string; roles ending
    in ``_alpha`` are 0-255 opacities that pair with the role of the same
    prefix.
    """

    def __init__(self, name, **roles):
        self.name = name
        for key, value in roles.items():
            setattr(self, key, value)

    def color(self, role):
        return QColor(getattr(self, role))

    def alpha(self, role, alpha):
        c = QColor(getattr(self, role))
        c.setAlpha(int(max(0, min(255, alpha))))
        return c

    def __repr__(self):
        return "<Palette %s>" % self.name


# Dark: a quiet near-black blue. MacDrag is a background utility, so the accent
# is a soft sky blue rather than anything that shouts from the tray.
DARK = Palette(
    "dark",
    bg="#0B1017", panel="#141C28", card="#1A2433", card_hi="#223044",
    field="#0F1720", line="#2A394B",
    text="#EFF5FC", muted="#A3B6CB", faint="#7C90A6",
    accent="#6FB1FF", accent_hi="#9CCBFF", on_accent="#0B1018",
    green="#5FD6AE", warn="#FFBE79", danger="#FF8A9B",
    knob="#FFFFFF", switch_off="#3A4A5E",
    dot_ring="#E3F1FF", dot_text="#0B1018",
    # glass layers, bottom to top
    #
    # 178 -> 128 -> 88.  At 178 a pane was a 70% opaque board: measured with
    # tools/probe_glass_layers.py, only 30% of the contrast behind it survived,
    # which is not glass, and it also buried the refraction layer - the bend was
    # painted underneath this fill and then 70% covered up.  128 left about half
    # the page visible.  88 takes it to 64-65% of the backdrop coming through
    # (tools/probe_glass_sweep.py), which is what "all the glass needs to be
    # more transparent" asked for.
    #
    # 72 was also viable (72% see-through) and was not taken: on a white desktop
    # body text falls to 5.00:1 and muted to 2.64:1, both under AA.  88 keeps
    # text at 16.44 / 9.89 and muted at 8.68 / 5.23 on black / mid.
    glass_fill="#1E2A3B", glass_fill_bottom="#182231", glass_fill_alpha=88,
    # 22 -> 8.  The sheen is a white wash over the top third of the pane, and it
    # is the third of the three layers that put white on the top edge.  It has to
    # come down with the other two or the highlight is only half gone.
    glass_sheen="#FFFFFF", glass_sheen_alpha=4,
    # A decorative card edge is not text or an interactive control boundary.
    # The old arbitrary 1.6 separation target drove this white stroke to alpha
    # 100, making the top row ~50 luminance levels brighter than the body.
    # Keep a quiet edge; enforce text/control contrast separately instead of
    # trading the requested appearance for a brighter decorative outline.
    glass_rim="#FFFFFF", glass_rim_alpha=28,
    # A control's boundary, separate from the pane's rim - see the note where
    # ``SoftButton`` paints it.
    control_rim="#FFFFFF", control_rim_alpha=34,
    # A bar's fill and lit edge.  The bar is chrome and sits behind nothing, so
    # it is much thinner than a card - see ``paint_glass_bar``.
    #
    # 96 -> 80.  Measured against the new card (tools/probe_surfaces_new.py):
    # 96 gives bar/page 1.07 on black, 80 gives 1.06, and 64 falls to 1.04 - under
    # the 1.05 floor where the bar stops reading as chrome over the page.  80 is
    # as far as it goes.
    glass_bar_alpha=80, glass_bar_edge="#FFFFFF", glass_bar_edge_alpha=30,
    # 86 -> 0.  This is the 1px white line the user is talking about: "the white
    # highlight on a card's top edge is too out of place".  It sat at +54 luminance
    # over the body on the dark palette, on the top edge only.
    #
    # It is 0 rather than lowered because a fainter line is still a line on one
    # edge.  Every candidate that kept a faint one (24, 34) was rejected on the mid
    # desktop - 1.51 and 1.35 against the 1.6 floor - because a weak line and a
    # weak rim split the work and neither carries it.
    glass_top="#FFFFFF", glass_top_alpha=0,
    # 96 -> 220.  The dark page is already near black - luminance 21.5 at the
    # pane's bottom edge - so a pure black shadow has almost no room: at 96
    # spread across ten layers it darkened the page by 7 levels, which is not
    # enough to lift a pane off it.  Even at 220 it only reaches 11 levels,
    # because the page cannot go below 0.  That is the ceiling on this theme,
    # not a tuning choice (tools/probe_shadow_edges.py).
    # 220 -> 245.  A more translucent body means less of the pane's own colour
    # between it and the page, so the shadow has to carry more of the separation.
    # 245 keeps the mid desktop at 1.71 and black at 1.95 with the top line gone
    # (tools/probe_glass_pick.py).
    glass_shadow="#000000", glass_shadow_alpha=245,
    # How far the shadow spreads sideways and how far it drops.  Small spread,
    # long drop: the light is overhead, and a shadow that spreads as far as it
    # drops reads as a glow, not as a shadow.  The painter scales the pair so
    # their SUM fits SHADOW_PAD - see the note there for what happened when
    # each was capped separately.
    shadow_layers=10, shadow_reach=4.0, shadow_drop=4.0,
    # The falloff exponent.  0 is a linear ramp, which reads as a band; higher
    # is darker near the pane with a fainter tail.  See ``paint_glass``.
    shadow_softness=1.4,
    # How much of a shadow layer's weight survives above the pane.  Light is
    # overhead, so the shadow falls below and barely shows at the top - see
    # ``paint_glass``.
    shadow_top_weight=0.10,
    # How much survives at the pane's sides.  A layer is a vertical gradient, so
    # the left and right edges read whatever holds at mid height.  Swept on the
    # dark palette: at 0.30 the sides measured nothing at all, at 0.45 they were
    # 4.9 levels against 8.2 below, at 0.60 they were 6.3 - and the two sides
    # only agreed at 0.60, because the backdrop's ambient pools make the page
    # under one edge brighter than under the other.
    shadow_side_weight=0.60,
    # Bevel: light from above.  The bright band is warm white, the dark band is
    # a deep blue-black rather than pure black so it reads as refraction and
    # not as a shadow line.
    #
    # 58 -> 12.  The bright half of the bevel is the second of the three layers
    # putting white on the top edge, and at 58 it was doing most of the work
    # (tools/probe_top_highlight.py: with the top line removed the peak only fell
    # from 149 to 131, and with the bevel removed as well it fell to 91).  12 keeps
    # a trace of thickness without a visible band.
    glass_bevel_hi="#FFFFFF", glass_bevel_hi_alpha=8,
    glass_bevel_lo="#05080D", glass_bevel_lo_alpha=70,
    glass_bevel_width=5.0,
    glow_a="#12304A", glow_b="#1B2140", glow_alpha=150,
    # The ambient pools behind the panes, and how strong they are.  See
    # ``paint_backdrop`` for the measurement that chose these: local contrast on
    # the page and the refraction's visible displacement are the same quantity,
    # so these are set for a page that looks clean rather than for the strongest
    # possible bend.  ``pool_radius`` is a fraction of the larger window
    # dimension.
    band="#3D6FA6", pool_alpha=110, pool_radius=0.16,
    # Refraction: how wide the bent rim band is, and how far it displaces.
    # The band is narrow because only the edge of a real pane bends light; the
    # strength is high because the bands in the backdrop are low in contrast and
    # a small displacement of a faint band is invisible.
    refraction_band=7.0, refraction_strength=1.0,
    # The touchpad preview's field, split out from ``field`` so the preview can
    # be translucent without touching Switch or Slider - both of those paint
    # ``field`` at 255 and rely on it being opaque.
    #
    # 170 -> 120.  Re-measured against the new card alpha of 88
    # (tools/probe_surfaces_new.py): at 170 the field lets 37% of the card
    # through, at 120 it lets 59% and still holds dot 5.26 and hint 5.65.  95 was
    # rejected - field/card falls to 1.05, which is the floor and leaves nothing
    # for the field to read as an inset surface.
    preview_field="#070C12", preview_field_alpha=120,
    # The debug page's log terminals.  Same reasoning as preview_field, and the
    # same measured answer at the time: #070C12 at 170 keeps the green log text at
    # 9.24:1 and the selection at 7.42:1 while letting 34% of the card through
    # (tools/probe_mono_alpha.py).  This was the largest opaque cover left in the
    # window - two solid plates of 712x200 and 712x130, 234780 pixels, more than
    # everything else put together.
    #
    # 170 -> 120.  Re-measured against the new card: green/field is 8.18 at 170
    # and 6.34 at 120, both far above the 4.5 floor.
    mono_field="#070C12", mono_field_alpha=120,
)

# Light: the first version was grey-white on grey-white - page #E3E8EF, panel
# #F1F4F8, card #FFFFFF - so the three levels sat within a few percent of each
# other and the window read as one washed-out sheet.  The fix is a real
# hierarchy: a clearly darker, slightly cool page; a panel a step up; and cards
# that sit above both.
#
# The glass body is deliberately NOT white.  A white bevel highlight on a white
# body has zero contrast against it, so the lit band vanishes and the pane
# reads as a flat sticker - that is exactly what an 8x corner zoom showed on
# every white-bodied variant tried.  The body is tinted a step below white so
# the highlight has something to sit on, which is what makes the edge read as
# thickness.  Four whole-window mockups were rendered and compared before
# settling on these values (tools/shot_light_directions.py).
#
# The fill alpha, and why it is not 255 any more
# ----------------------------------------------
# The user asked for the panes to stop hiding the acrylic: "the background solved
# the acrylic but the box elements are not transparent, and light mode looks
# especially bad".  At 255 the body was fully opaque and covered the blurred
# desktop completely.  At 178 - the same value dark uses - about 30% of the
# backdrop comes through.
#
# Lower was tempting and wrong.  Measured through the real chain (blurred
# desktop -> page cover -> glows -> card, tools/probe_card_recipe.py): at 170
# over a black desktop the muted text drops to 3.50:1, and text that thin over a
# translucent body is not readable.  178 keeps muted at 4.48:1, the worst case
# across every desktop and position tested.
#
# The shadow is what carries the separation
# -----------------------------------------
# Making the body translucent costs the pane its contrast against the page.  Over
# a white desktop the page cover lifts the page to about 231 and the card lands
# at about 228 - a body/page contrast of 1.01, which is invisible.  That was
# already true at 255 (1.03), so it was never the fill holding the pane up.
#
# Two things can carry it instead: a darker rim, or a darker shadow.  Measured
# across black / mid / white desktops (tools/probe_card_separate.py), the rim is
# unreliable - a rim dark enough to separate from a white page lands within
# 1.06 of a mid-tone page, so "rim dark" scores 1.93 / 1.06 / 1.55 and is worse
# than no rim at all in the middle.  The shadow is always darker than the page,
# and now that paint_glass clips it out of the interior it can be pushed without
# dirtying the glass.  At 128 the worst-case separation is 1.90 (mid desktop),
# against 1.46 with the rim and 1.45 with neither.
LIGHT = Palette(
    "light",
    # #C2CCD9 -> #AAB7C9.  A pane separates from a page by being brighter than
    # it, and the page was already bright enough that even a pure white fill at
    # alpha 220 only reached +23 levels of separation - which is why the cards
    # dissolved into the page (tools/probe_page_level.py).  Dropping the page
    # one step gives the pane somewhere to go: +43 with the fill below.
    #
    # Not darker than this.  The page carries its own text, and at #9AA9BE the
    # faintest page text role starts to lose ground; this value keeps it at
    # 8.93:1.
    bg="#AAB7C9", panel="#D6DEE8", card="#FFFFFF", card_hi="#F2F5F9",
    field="#EDF1F6", line="#A9B7C8",
    text="#10161E",
    # A step darker than it was.  Muted is the lowest-contrast text role, and a
    # translucent body moves everything on it towards the page; at 178 over a
    # black desktop this lifts the worst case from 4.48:1 to 5.25:1.
    # #394654 -> #2E3A47.  Once the pane became properly translucent the light
    # body over a black desktop fell to (159, 168, 180), and muted text on it
    # measured 4.01:1 - under AA.  Measured over all three desktops
    # (tools/verify_card_translucent.py): #2E3A47 scores 4.82 on black, 5.53
    # on mid and 7.33 on white, so it clears AA everywhere while staying clearly
    # secondary to ``text`` at 7.56 / 10.42 / 13.81.
    muted="#2E3A47", faint="#5E6B7A",
    accent="#2A66D6", accent_hi="#4479E4", on_accent="#FFFFFF",
    # #167A59 -> #0B5C41.  Green is the log-terminal text colour, and at the old
    # value it only reached 4.67:1 against an *opaque* field - so the moment the
    # terminal plate went translucent there was nowhere left for it to go.  Every
    # candidate was measured across the three plate colours
    # (tools/probe_mono_alpha.py): #167A59 scores 4.67 / 4.13 / 3.72, and
    # #0B5C41 scores 7.06 / 6.25 / 5.62, so it clears AA with room to spare on
    # every one.  The same role also paints the status dot and the header state
    # label, which sit on a card that is translucent now too, so they gain from
    # this as well.
    green="#0B5C41", warn="#8F5408", danger="#B02F45",
    knob="#FFFFFF", switch_off="#A8B4C3",
    dot_ring="#FFFFFF", dot_text="#FFFFFF",
    # #EDF2F9 -> #FFFFFF, and the bottom stop #C9D6E8 -> #E8EFF8.  Same reason
    # as the page above: the fill has to be brighter than the page for the pane
    # to stand off it, and at #EDF2F9 over #C2CCD9 it was only +13 levels -
    # the cards read as part of the page.
    #
    # The old note here said the body is deliberately not white, because a
    # white bevel highlight on a white body has no contrast.  That is still
    # true of the highlight, and it is why the bottom stop stays tinted and
    # why the alpha is 190 rather than 255: the body is translucent, so what
    # the highlight sits on is the page showing through, not the fill colour.
    # Measured on the rendered page: top 246, body 232, bottom 196 - the top
    # highlight still has 14 levels of ground to stand on.
    #
    # The alpha was 128 when the page was #C2CCD9, to let the backdrop through.
    # A brighter fill over a darker page carries the separation on its own, so
    # 190 costs less here than it did there.
    #
    # 190 -> 150.  The user asked for all the glass to be more transparent.  On
    # the light palette that is bounded by separation, not by text: at 150 the
    # backdrop coming through goes from 26% to 42%, and every lower candidate was
    # rejected on the mid desktop - 130 gives 1.59, 110 gives 1.49, 96 gives 1.46,
    # all under the 1.6 floor (tools/probe_glass_pick.py, tools/probe_light_rim.py).
    # Adding a rim does not buy a lower fill back: rim 70/100/130 at fill 130 and
    # 110 all still read 1.59 / 1.49, because on a light pane the rim and the page
    # converge faster than the rim can separate them.
    glass_fill="#FFFFFF", glass_fill_bottom="#E8EFF8", glass_fill_alpha=150,
    # 120 -> 60.  The third of the three layers putting white on the top edge.
    glass_sheen="#FFFFFF", glass_sheen_alpha=24,
    # The rim was a cool grey at alpha 130, chosen when the pane was opaque and
    # needed a line to separate it from a white page.  On the rendered window it
    # read as a dark outline around every card - see the note in ``paint_glass``.
    # The pane is translucent now and has a soft shadow outside it, so the line
    # is gone: alpha 0.  The role stays because the bar, the switches and the
    # sliders still use it.
    glass_rim="#7F93AC", glass_rim_alpha=0,
    # The same edge for a control as before the pane's rim went to 0.
    control_rim="#7F93AC", control_rim_alpha=130,
    # A bar is much thinner than a card, so the sidebar and header read as
    # chrome over the page instead of as one grey slab with the cards on it.
    #
    # 52 is left alone.  It is already the thinnest glass in the window: measured
    # against the new card it reads bar/page 1.03 on a white desktop, which is
    # under the 1.05 floor at the shipped value and gets worse as it goes down
    # (36 gives 1.02, 20 gives 1.01).  There is nothing left to give here.
    glass_bar_alpha=52, glass_bar_edge="#FFFFFF", glass_bar_edge_alpha=60,
    # 255 -> 0.  The 1px white line on the top edge, at full alpha.  Removing it
    # costs the light palette nothing measurable - separation went 3.59 / 1.94 /
    # 1.21 to 2.79 / 1.67 / 1.29 on black / mid / white, and the white desktop
    # actually improved - because on a light pane the rim/page ratio is what
    # carries the edge, not the top line (tools/probe_glass_pick.py).
    glass_top="#FFFFFF", glass_top_alpha=0,
    # 58 -> 128.  See "The shadow is what carries the separation" above: this is
    # the only layer that separates a light pane from a light page over every
    # desktop brightness, and it is now clipped to the outside of the pane so it
    # cannot darken the glass.
    #
    # The alpha is the total across the whole stack, shared between
    # ``shadow_layers`` of them by the falloff weighting - so 128 over 14 layers
    # is a far gentler ramp than 128 over 5, and the same total darkness reaches
    # further.  Measured before this (tools/probe_shadow_shape.py): 68 levels
    # darker 2px below the pane and 0 at 12px, which is a dark outline rather
    # than a shadow.
    # 120 -> 160.  Kept for the white desktop: shadow/page goes 1.21 -> 1.29
    # there, which is the one place the light palette has no margin (its floor is
    # 1.15).
    #
    # The reason this was raised - "a more translucent body needs a stronger
    # shadow to carry the separation" - did not survive being measured
    # (tools/probe_light_sep.py).  Separation is the MAX of four ratios, and on
    # the mid desktop it is 1.67 at every shadow alpha from 120 to 180, because
    # top/page (1.67) and rim/page (1.62) are what reach it; shadow/page only
    # moves 1.17 -> 1.24.  The shadow was never carrying it.  So the number is
    # kept for white, not for the mid desktop, and the sides are tuned separately
    # below.
    glass_shadow="#1B2836", glass_shadow_alpha=120,
    # reach + drop is scaled by the painter to fit SHADOW_PAD as a whole.  At
    # reach 8 + drop 8 the ramp ran 16px and the widget cut it off where it
    # still held 31 levels - a hard step, and the reason the shadow looked
    # wrong (tools/probe_shadow_profile.py).
    shadow_layers=14, shadow_reach=4.5, shadow_drop=3.5,
    # 0.18 -> 0.14 -> 0.09.  With the stack scaled to fit the pad, the same weight
    # lands on fewer pixels and reads darker at the sides.  0.14 was fine at
    # shadow alpha 120 (7.0 levels) but not at 160, where it went to 9.0 / 8.9
    # against the 8.0 that tools/probe_shadow_edges.py calls a line.
    #
    # Raising alpha and lowering the side weight are not the same knob: alpha
    # deepens the whole stack, the side weight only decides how much of it the
    # left and right edges get.  Since the sweep showed separation does not depend
    # on the shadow alpha at all, the weight is free to go quiet - 0.09 reads 5.0
    # / 5.0 and still floats the pane (the floor is 1.5), with 3.0 of margin
    # instead of 1.0 (tools/probe_light_sep.py).
    shadow_top_weight=0.10, shadow_side_weight=0.09,
    shadow_softness=1.6,
    # The bevel is what stops a card looking like a flat sticker.  The bright
    # band is pure white at full alpha - it now has the tinted body below it to
    # contrast against - and the dark band is a deep slate rather than black, so
    # it reads as refraction instead of as a shadow line.
    #
    # 255 -> 60.  At full alpha this was a white band across the top of every
    # light card, which is the second of the three layers the user is asking
    # about.  60 keeps the pane from going flat without drawing a band.
    glass_bevel_hi="#FFFFFF", glass_bevel_hi_alpha=20,
    glass_bevel_lo="#26384F", glass_bevel_lo_alpha=40,
    glass_bevel_width=6.0,
    # The ambient glows.  #B4C9E8 / #CBC5E8 -> #FFFFFF / #F2E3D4.
    #
    # These were the reason the content area read as one flat grey.  Both sat
    # within a few levels of the page's own hue, so the pools the backdrop
    # paints on top of the page were almost the same colour as the page under
    # them: measured across the whole page the luminance range was 14 levels,
    # which is nothing.  Raising the alpha only moved it to 17.
    #
    # What makes a pool visible is a difference in HUE, not in brightness.  A
    # warm white against a cool grey page gives 49 levels of range across the
    # page while the largest local step over 40px is still only 9 - far under
    # the 44 that made the old diagonal bands read as streaks
    # (tools/probe_backdrop_structure.py).  So the page gains depth without
    # gaining structure, which is the trade the user asked for when they chose
    # "keep it clean, weaken the refraction".
    glow_a="#FFFFFF", glow_b="#F2E3D4", glow_alpha=160,
    band="#7FA6DC", pool_alpha=110, pool_radius=0.16,
    refraction_band=7.0, refraction_strength=1.0,
    # The touchpad preview's field - see the dark palette for why this is a role
    # of its own rather than ``field``.  In light mode it cannot just be the
    # current field made translucent: #EDF1F6 sits within 1.04 of the card body
    # over a white desktop at full opacity, so the inset is already invisible
    # there and lowering alpha only continues in the same direction.  A darker
    # tone is what separates an inset from the pane around it.  #CFD9E6 at 200
    # was the only candidate that held every floor at once - field/card 1.06,
    # dots 3.64:1, hint 6.64:1, with 24% of the card showing through
    # (tools/probe_field_alpha.py).
    #
    # 200 -> 175.  Re-measured against the new card alpha of 150
    # (tools/probe_surfaces_new.py): 200 lets 23% of the card through, 175 lets
    # 37% and still holds dot 3.61, hint 7.90 and field/card 1.05.  150 was
    # rejected - field/card falls to 1.04, under the floor, so the field stops
    # reading as an inset surface.  A darker field colour does not help either:
    # #C2CEDD and #B8C6D8 both fail field/card at every alpha tried.
    preview_field="#CFD9E6", preview_field_alpha=175,
    # The debug page's log terminals - see the dark palette for what this is.
    # In light mode the plate cannot simply be the field made translucent: the
    # green text only had 4.67:1 on an opaque field to begin with, so it needed
    # the role darkened first (see ``green`` above) and only then could the plate
    # give up alpha.  With the text fixed, #EDF1F6 at 220 is the measured answer -
    # text 6.74:1, selection 4.45:1, plate/card 1.05 in the worst desktop, 22% of
    # the card showing through (tools/probe_mono_alpha.py).  Darker plates were
    # tried and are worse here: #CFD9E6 at 200 drops plate/card to 1.02 over a
    # mid-tone desktop, which reads as a blank patch rather than a recessed box.
    #
    # 220 -> 170.  Re-measured against the new card: green/field is 6.63 at 220
    # and 6.10 at 170, both well above the 4.5 floor.
    mono_field="#EDF1F6", mono_field_alpha=170,
)

THEMES = {"dark": DARK, "light": LIGHT}
DEFAULT_THEME = "dark"

# Legacy module-level names.  Tools and older call sites still read T.TEXT and
# friends; they resolve to the dark palette, which is the default theme.
BG = DARK.bg
PANEL = DARK.panel
CARD = DARK.card
CARD_HI = DARK.card_hi
LINE = DARK.line
TEXT = DARK.text
MUTED = DARK.muted
ACCENT = DARK.accent
ACCENT_HI = DARK.accent_hi
GREEN = DARK.green
WARN = DARK.warn
DANGER = DARK.danger
FIELD = DARK.field

UI_FONT = "Microsoft YaHei UI"
MONO_FONT = "Consolas"

# Korean and Japanese get their own native UI faces.  Rendering them through a
# Chinese font means glyph fallback, which shows up as uneven stroke weight and
# loose spacing, so the family is chosen per language instead.
LANGUAGE_FONTS = {
    "zh-CN": "Microsoft YaHei UI",
    "zh-TW": "Microsoft JhengHei UI",
    "ja": "Yu Gothic UI",
    "ko": "Malgun Gothic",
}


def palette_for(theme):
    return THEMES.get(theme, THEMES[DEFAULT_THEME])


def system_theme():
    """Windows' own light/dark preference, read straight from the registry.

    Reads HKCU\\...\\Themes\\Personalize\\AppsUseLightTheme (1 = light).  Any
    failure falls back to dark, which is the default MacDrag ships with.
    """
    try:
        import winreg
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                0, winreg.KEY_READ) as key:
            value, _kind = winreg.QueryValueEx(key, "AppsUseLightTheme")
        return "light" if int(value) else "dark"
    except Exception:
        return DEFAULT_THEME


def resolve_theme(name):
    """Map a stored preference (dark / light / system) to a real palette name."""
    if name == "system":
        return system_theme()
    return name if name in THEMES else DEFAULT_THEME


def font_for(language):
    return LANGUAGE_FONTS.get(language, UI_FONT)


def make_font(size, weight=QFont.Weight.Normal, family=None):
    font = QFont(family or UI_FONT)
    font.setPixelSize(int(round(size)))
    font.setWeight(weight)
    return font


def rgba(hex_color, alpha):
    c = QColor(hex_color)
    c.setAlpha(int(max(0, min(255, alpha))))
    return c


def css_rgba(hex_color, alpha):
    """``rgba()`` for a stylesheet.

    ``rgba`` above returns a QColor, which is what the painters want; formatting
    one into a stylesheet yields ``QColor(...)`` and Qt silently drops the
    declaration, so a translucent role would come out fully opaque.
    """
    c = QColor(hex_color)
    return "rgba(%d, %d, %d, %d)" % (c.red(), c.green(), c.blue(),
                                     int(max(0, min(255, alpha))))


# ------------------------------------------------------------------ glass
def paint_refraction(painter, rect, radius, source, source_rect, band=7.0,
                     strength=1.0):
    """Bend what is behind the pane, along its rim.

    This is the layer Apple's description calls refraction, and it is the one
    this project was missing: every other layer in ``paint_glass`` is drawn ON
    the pane, and nothing displaced what was behind it.  Measured before this
    existed (tools/probe_glass_layers.py), a background edge seen through a pane
    sat at exactly the x it sat at with no pane at all, at both the body and
    6px inside the rim, in both themes.

    How it works: a real pane has thickness, and near its edge the surface turns
    away from the viewer, so light arrives from further out and the background
    appears compressed into the rim.  That is reproduced by re-drawing the
    backdrop in concentric rings, each ring sampling from a slightly larger
    rectangle than itself - the outermost ring samples from furthest out, so the
    displacement is largest at the rim and falls to nothing at ``band`` pixels
    in.  Nothing in the middle of the pane is touched, which is what keeps the
    text on a card readable.

    ``rect`` is the pane's body in the painter's coordinates.  ``source`` is the
    backdrop image and ``source_rect`` is where that body sits *inside the image*
    - the two are in different coordinate spaces on purpose, because the backdrop
    is a fixed-size cache stretched to the window, so a pane's rectangle in image
    pixels is its window rectangle scaled by ``source_rect.width() / rect.width()``.
    The displacement is specified in screen pixels and converted by that same
    ratio, so the bend looks identical whether the backdrop cache is being
    upscaled 1.5x or 3x.

    ``strength`` scales the displacement, 0 to 1, so a hover can ease it in.

    Cost is ``band`` clipped drawImage calls on a ring each, and it is paid on
    every frame that draws a pane because it cannot be cached - a cached pane is
    an offscreen pixmap with nothing behind it to bend.  Measured at 1.74ms
    median for a 760x303 pane, 2.70ms for a 1200x660 one
    (tools/probe_refraction_cost.py).  That is not free: a page with four cards
    spends 7ms of a 16.67ms frame on the bend alone, which is why it is switched
    off while the window is being resized - see ``_GlassCache.draw``.
    """
    if source is None or strength <= 0.01 or band < 1.0:
        return
    if rect.width() <= band * 2 + 4 or rect.height() <= band * 2 + 4:
        return
    if source_rect.width() <= 1 or source_rect.height() <= 1:
        return
    # Screen pixels -> image pixels.  Without this the same ``band`` bends the
    # background twice as far on a 200% display as on a 100% one.
    scale = source_rect.width() / float(rect.width())
    steps = max(2, int(band))
    step_px = band / float(steps)
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    painter.setPen(Qt.PenStyle.NoPen)
    for index in range(steps):
        # index 0 is the outermost ring, closest to the rim.
        t = index / float(steps - 1) if steps > 1 else 0.0
        inset = t * band
        ring = QRectF(rect.left() + inset, rect.top() + inset,
                      rect.width() - inset * 2, rect.height() - inset * 2)
        if ring.width() <= 2 or ring.height() <= 2:
            break
        # The part of the backdrop this ring would show if the pane were flat
        # glass: the pane's own rectangle, inset by the same amount as the ring.
        # Then grown, because near the rim the surface turns away from the
        # viewer and light arrives from further out.  The outermost ring grows
        # the most, so the background is compressed toward the rim and the
        # displacement falls to nothing ``band`` pixels in.
        grow = strength * (1.0 - t) ** 2 * band * 1.15 * scale
        inset_scaled = inset * scale
        sample = QRectF(source_rect.left() + inset_scaled - grow,
                        source_rect.top() + inset_scaled - grow,
                        source_rect.width() - inset_scaled * 2 + grow * 2,
                        source_rect.height() - inset_scaled * 2 + grow * 2)
        # Only the ring between this inset and the next one in.
        inner = QRectF(ring.left() + step_px, ring.top() + step_px,
                       ring.width() - step_px * 2, ring.height() - step_px * 2)
        clip = squircle_path_fast(ring, max(0.0, radius - inset))
        if inner.width() > 2 and inner.height() > 2:
            hole = squircle_path_fast(inner, max(0.0, radius - inset - step_px))
            clip = clip.subtracted(hole)
        # save/restore per ring, NOT a bare setClipPath: the clip is intersected
        # with whatever is already set, so without resetting it every ring after
        # the first was intersected down to nothing.  Measured on the isolated
        # layer (tools/probe_refraction_iso.py): alpha was 255 at +0px and 0
        # from +1px inward, i.e. only the outermost pixel of the band was ever
        # painted - the bend was a 1px line, which is why nothing was visible.
        painter.save()
        painter.setClipPath(clip, Qt.ClipOperation.ReplaceClip)
        painter.drawImage(ring, source, sample)
        painter.restore()
    painter.restore()


def paint_glass(painter, rect, palette, radius=RADIUS_LG, shadow=True,
                bevel=True, backdrop=None, backdrop_rect=None,
                refraction=1.0):
    """Draw one pane of liquid glass inside ``rect``.

    ``bevel=False`` skips the inner band.  That is the expensive half - on a
    760x303 pane the bevel costs 2.03ms of 3.58ms, because it strokes the
    squircle outline once per inset step with a gradient pen - and it is
    invisible while the pane is being resized, since every frame is a
    different size and none of them is ever looked at closely.  See
    ``_GlassCache.draw`` for where this is switched on.

    What makes it read as glass rather than a flat translucent card is the
    *bevel*: a real pane of glass has thickness, so its edge refracts light
    into a bright band on the side facing the light and a dark band opposite.
    A single hairline rim cannot do that - it just outlines the shape, which is
    what made the first version look like a flat material card.

    Layers, bottom to top:

    1. stacked soft shadow, so the pane floats
    2. translucent fill with a vertical falloff (the body of the glass)
    3. sheen, fading out a third of the way down (the surface catching light)
    4. bevel - an inner band, bright at the top edge and dark at the bottom,
       built by stroking the outline at growing insets with decreasing alpha
    5. top specular: a 1px line that stops short of the corners
    6. hairline rim, to keep the edge crisp against the page

    All of it is plain paths and gradients: no blur effect and no offscreen
    pixmap, so the cost stays flat while the window is dragged or resized.

    ``backdrop`` / ``backdrop_rect`` supply the page behind the pane so the
    refraction layer can displace it - see ``paint_refraction``.  Without them
    the pane is drawn without refraction, which is what a resize frame wants.
    ``refraction`` scales it, 0 to 1.
    """
    if rect.width() <= 2 or rect.height() <= 2:
        return
    path = squircle_path_fast(rect, radius)

    # Refraction goes first: it is the background arriving through the glass, so
    # everything else is drawn on top of it.  Only the rim band is displaced -
    # see paint_refraction for why the middle is left alone.
    if backdrop is not None and backdrop_rect is not None and refraction > 0.01:
        paint_refraction(painter, rect, radius, backdrop, backdrop_rect,
                         band=palette.refraction_band,
                         strength=refraction * palette.refraction_strength)

    if shadow:
        # The shadow is a stack of soft layers, each a slightly larger and
        # slightly lower copy of the pane.  Clipped to the outside of the pane:
        # the layers cover the whole interior as well as the rim, and that was
        # invisible while the fill was opaque, but the moment the fill turns
        # translucent the shadow shows through the body as a grey veil - up to 32
        # levels darker in light mode, 48 in dark (tools/probe_shadow_veil.py),
        # which is what turns a "transparent" card into a dirty one.
        #
        # Qt.ClipOperation has no Difference member, hence building the
        # complement as a path.  Measured against an unclipped shadow
        # (tools/probe_shadow_fix.py): the interior becomes pixel-identical to a
        # card drawn with no shadow at all, the shadow outside the pane is
        # untouched, the only change on an opaque card is up to 8 levels on the
        # 1px outline ring - and it is in the right direction, because the shadow
        # was blending into the glass edge before (tools/probe_shadow_seam.py).
        #
        # Spread and drop are palette roles, not constants.  The old version used
        # five layers at 0.8px of growth and 1.4px of drop, and on the light
        # palette that measured 68 levels darker 2px below the pane and nothing
        # at all 12px out (tools/probe_shadow_shape.py): a hard dark band around
        # the card, which is what "the shadow looks wrong" was.
        #
        # A soft shadow is the opposite shape - a small horizontal spread with a
        # long vertical drop, because the light is overhead.  The whole stack has
        # to fit inside SHADOW_PAD or the widget clips it into a step, so
        # ``shadow_reach`` is capped there by the painter below rather than being
        # trusted to the palette.
        reach = max(rect.width(), rect.height())
        outside = QPainterPath()
        outside.addRect(QRectF(rect.left() - reach, rect.top() - reach,
                                rect.width() + reach * 2,
                                rect.height() + reach * 2))
        outside = outside.subtracted(path)

        painter.save()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setClipPath(outside, Qt.ClipOperation.IntersectClip)
        layers = max(2, int(palette.shadow_layers))
        # The stack has to fit inside SHADOW_PAD as a WHOLE, not per axis.  A
        # widget reserves SHADOW_PAD on every side of the pane, so the lowest
        # point a layer reaches - rect.bottom() + grow + offset - has to land
        # at or inside the pad or the widget cuts the ramp off mid-fall.
        #
        # Capping reach and drop separately, each at SHADOW_PAD, let them add
        # up to twice it.  Measured below the pane (tools/probe_shadow_profile.py):
        # with reach 8 + drop 8 the ramp ran 16px and still held 31 levels at
        # 8px, where the widget clipped it into a hard step.  That step is what
        # "the shadow looks weird" was - not the strength, the truncation.
        spread = float(palette.shadow_reach)
        drop = float(palette.shadow_drop)
        budget = SHADOW_PAD * 0.999
        total = spread + drop
        if total > budget:
            scale = budget / total
            spread *= scale
            drop *= scale
        top_weight = palette.shadow_top_weight
        side_weight = palette.shadow_side_weight
        # Equal shares across equal steps give a LINEAR ramp: measured 55 52 49
        # 47 43 41 38 35 31 29 25 22 18 13 8 5 0.  A linear ramp over 8px reads
        # as a band, because it is just as dark at 6px as the geometry says it
        # should be at 2px.
        #
        # A real shadow falls off fast near the object and has a long faint
        # tail.  Weighting the inner layers heavier produces that: the darkness
        # accumulated at distance d becomes proportional to (1 - d/reach)^(k+1)
        # instead of (1 - d/reach).  ``shadow_softness`` is the exponent k.
        weights = []
        for step in range(layers, 0, -1):
            t = step / float(layers)
            weights.append((1.0 - t) ** max(0.0, palette.shadow_softness))
        weight_sum = sum(weights) or 1.0
        for index, step in enumerate(range(layers, 0, -1)):
            t = step / float(layers)
            grow = t * spread
            offset = t * drop
            share = palette.glass_shadow_alpha * weights[index] / weight_sum
            layer = squircle_path_fast(
                QRectF(rect.left() - grow, rect.top() - grow + offset,
                       rect.width() + grow * 2, rect.height() + grow * 2),
                radius + grow)
            # The light is overhead, so a layer's weight depends on where it is:
            # full strength below the pane, much fainter beside it, and faintest
            # above it.  Each layer's brush is a vertical gradient for exactly
            # that reason.
            #
            # Without it every layer was drawn at one alpha on all four sides,
            # so the left and right edges got the same stacked darkness as the
            # bottom.  Measured across the left edge at mid height: the page went
            # 201 -> 143 over 4 pixels, a dark line hugging the card
            # (tools/probe_shadow_edges.py).  That was the "hard outline" on the
            # light palette - not the rim, which was already at alpha 0.
            brush = QLinearGradient(0, rect.top() - grow,
                                    0, rect.bottom() + grow + offset)
            brush.setColorAt(0.0, palette.alpha("glass_shadow",
                                                share * top_weight))
            # The side weight.  A layer is a vertical gradient, so the sides get
            # whatever the gradient holds at mid height - which is why this stop
            # is what decides how dark the left and right edges are.  At 0.55 it
            # left the page at 176 against 201, still a visible line; the shadow
            # belongs below the pane, so the sides get very little.
            brush.setColorAt(0.62, palette.alpha("glass_shadow",
                                                 share * side_weight))
            brush.setColorAt(0.82, palette.alpha("glass_shadow", share * 0.7))
            brush.setColorAt(1.0, palette.alpha("glass_shadow", share))
            painter.setBrush(brush)
            painter.drawPath(layer)
        painter.restore()

    fill = QLinearGradient(0, rect.top(), 0, rect.bottom())
    # The fill runs from glass_fill at the top to glass_fill_bottom at the
    # bottom.  On the light palette a white sheen over a white fill is
    # invisible, so the gradient has to carry the depth there instead.
    fill.setColorAt(0.0, palette.alpha("glass_fill", palette.glass_fill_alpha))
    fill.setColorAt(1.0, palette.alpha(
        "glass_fill_bottom", palette.glass_fill_alpha))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(fill)
    painter.drawPath(path)

    # Sheen: bright at the top, gone by a third of the way down.  This is what
    # makes a flat translucent rect read as a pane with a surface on it.
    sheen = QLinearGradient(0, rect.top(), 0, rect.bottom())
    sheen.setColorAt(0.0, palette.alpha("glass_sheen", palette.glass_sheen_alpha))
    sheen.setColorAt(0.34, palette.alpha("glass_sheen", 0))
    sheen.setColorAt(1.0, palette.alpha("glass_sheen", 0))
    painter.setBrush(sheen)
    painter.drawPath(path)

    # Bevel.  Stroking the outline at shrinking insets builds a band that
    # follows the squircle, so the rounded corners keep their curvature
    # instead of getting a straight inner rectangle.  The light comes from
    # above: a warm-white band on the top edge, a dark one on the bottom, and
    # both fade inward.  This is the layer that gives the pane thickness.
    bevel_w = palette.glass_bevel_width
    if bevel and bevel_w > 0.5 and rect.width() > bevel_w * 2 + 4:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        steps = max(2, int(bevel_w))
        for i in range(steps):
            t = i / float(steps)                    # 0 at the outer edge
            inset = 1.0 + t * bevel_w
            inner = QRectF(rect.left() + inset, rect.top() + inset,
                           rect.width() - inset * 2, rect.height() - inset * 2)
            if inner.width() <= 2 or inner.height() <= 2:
                break
            inner_path = squircle_path_fast(inner, max(0.0, radius - inset))
            edge = QLinearGradient(0, rect.top(), 0, rect.bottom())
            # Peak at the very top and bottom, clear through the middle: the
            # sides get almost none, which is what makes it read as a bevel
            # rather than as a second outline.
            edge.setColorAt(0.0, palette.alpha(
                "glass_bevel_hi", palette.glass_bevel_hi_alpha * (1.0 - t)))
            edge.setColorAt(0.16, palette.alpha("glass_bevel_hi", 0))
            edge.setColorAt(0.84, palette.alpha("glass_bevel_lo", 0))
            edge.setColorAt(1.0, palette.alpha(
                "glass_bevel_lo", palette.glass_bevel_lo_alpha * (1.0 - t)))
            painter.setPen(QPen(edge, 1.0))
            painter.drawPath(inner_path)

    # Top specular: a 1px line that stops short of the corners, so the edge
    # looks lit from above instead of outlined all the way round.  It sits one
    # row inside the rim, because a bright rim and a bright highlight drawn on
    # the same pixel would cancel each other out.
    painter.setBrush(Qt.BrushStyle.NoBrush)
    inset = min(radius * 0.6, rect.width() * 0.25)
    painter.setPen(QPen(palette.alpha("glass_top", palette.glass_top_alpha), 1))
    painter.drawLine(int(rect.left() + inset), int(rect.top() + 1.5),
                     int(rect.right() - inset), int(rect.top() + 1.5))

    # The rim, when the palette asks for one.
    #
    # On the light palette it used to be a cool grey at alpha 130, and on the
    # rendered window that read as a dark outline around every card - a stroke,
    # not an edge.  The setting was chosen when the pane was opaque and needed
    # something to separate it from a white page; now that the pane is properly
    # translucent and has a soft shadow outside it, the shadow does that job and
    # the line only hardens the shape.
    #
    # So the rim is a palette role like any other, and the light palette sets
    # its alpha to 0.  A pane with no outline is not an unstyled one: the bevel
    # above already brightens the top edge and darkens the bottom, and the
    # shadow carries the separation.
    if palette.glass_rim_alpha > 0:
        painter.setPen(QPen(palette.alpha("glass_rim",
                                         palette.glass_rim_alpha), 1))
        painter.drawPath(path)


# The dispersion hues, in order.  Real dispersion separates white light by
# wavelength: red bends least and violet most, so the sequence is the spectrum
# and not a designer palette.  Keeping the order fixed is what makes it read as
# refraction rather than as a rainbow sticker.
_DISPERSION = (
    (255, 96, 96), (255, 170, 80), (255, 230, 110), (120, 230, 150),
    (90, 200, 255), (130, 140, 255), (190, 120, 255),
)


def paint_dispersion(painter, rect, radius, amount=1.0, width=1.2):
    """A thin prismatic band along a squircle outline.

    This is the coloured edge a glass edge shows when light passes through it at
    a glancing angle: the wavelengths separate, so the edge is never one colour.

    The hues run ALONG the edge, not across it.  An earlier version stacked
    seven 1.1px strokes offset by 0.34px each, expecting them to spread into a
    band, and tools/probe_sidebar_measure.py measured what that actually
    produced on a 212x40 plate: three hue buckets, all of them cyan, blue and
    violet.  The strokes overlapped almost entirely - 7 * 0.34 = 2.4px of total
    spread against a 1.1px pen - so each one painted over the last and only the
    final three survived.  Seven hues collapsed to the three drawn last.

    So the spectrum is now a gradient along the light direction and the band is
    a single stroke: where the edge faces the light the hues are still together
    and the band looks white-ish, and as it turns away they spread and the edge
    goes red through violet before fading out.  One stroke is also seven times
    cheaper than seven.

    ``amount`` is 0..1 and scales the opacity, so a hover can fade it in.
    """
    if amount <= 0.01 or rect.width() <= 4 or rect.height() <= 4:
        return
    painter.save()
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    # Light arrives from the top left, so the gradient runs from the top-left
    # corner to the bottom-right one.  Both ends sit on the outline's bounding
    # box diagonal, which means the top edge and the left edge - the two that
    # face the light - are at the start of the gradient and the bottom and right
    # are at the end.
    span = rect.width() + rect.height()
    band = QLinearGradient(rect.left(), rect.top(),
                           rect.left() + span, rect.top() + span)
    count = len(_DISPERSION)
    # The spectrum occupies the first 70% of the diagonal; the rest fades out, so
    # the bottom-right corner carries no colour at all and the band never closes
    # into an outline.
    for index, (r, g, b) in enumerate(_DISPERSION):
        at = 0.70 * index / (count - 1)
        # Full strength where the edge faces the light, easing off as it turns
        # away.  The last stop is already at 70%, so this is a second taper on
        # top of the gradient's own.
        alpha = int(190 * amount * (1.0 - 0.55 * index / (count - 1)))
        band.setColorAt(at, QColor(r, g, b, alpha))
    band.setColorAt(0.86, QColor(_DISPERSION[-1][0], _DISPERSION[-1][1],
                                 _DISPERSION[-1][2], 0))

    pen = QPen(band, width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    painter.setPen(pen)
    painter.drawPath(squircle_path_fast(rect, radius))
    painter.restore()


def paint_nav_plate(painter, rect, palette, radius=RADIUS_SM, amount=1.0):
    """The selected row's plate, drawn by the sidebar so it can slide.

    The same material a selected ``SoftButton`` paints for itself - translucent
    fill, lit top edge, prismatic band - in one function, so the two cannot
    drift apart.  ``rect`` is the row's geometry in the sidebar's coordinates,
    which is what makes it animatable: the sidebar moves this rect from the old
    row to the new one instead of the old plate disappearing and a new one
    appearing.

    ``amount`` scales the edge and band, so the plate can be faded while it is
    still finding its place.
    """
    if rect.width() <= 2 or rect.height() <= 2 or amount <= 0.01:
        return
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    path = squircle_path(rect, radius)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(palette.alpha("glass_fill",
                                   int(palette.glass_fill_alpha * amount)))
    painter.drawPath(path)

    painter.setBrush(Qt.BrushStyle.NoBrush)
    edge = QLinearGradient(0, rect.top(), 0, rect.bottom())
    edge.setColorAt(0.0, palette.alpha(
        "glass_bevel_hi",
        int(palette.glass_bevel_hi_alpha * 0.55 * amount)))
    edge.setColorAt(0.5, palette.alpha("glass_bevel_hi", 0))
    edge.setColorAt(1.0, palette.alpha(
        "glass_bevel_lo",
        int(palette.glass_bevel_lo_alpha * 0.8 * amount)))
    painter.setPen(QPen(edge, 1))
    painter.drawPath(path)
    paint_dispersion(painter, rect, radius, amount=0.85 * amount, width=1.1)
    painter.restore()


def paint_backdrop(painter, rect, palette, blurred=False, strength=1.0):
    """Window background: flat base, two ambient glows, and light bands.

    Cheap on purpose - a fill, two radial gradients and a handful of soft
    diagonal bands.  It gives the glass something to sit on without ever
    compositing the desktop behind the window.

    The bands exist for the refraction layer, not for decoration.  Measured
    (tools/probe_refraction_visible.py): displacing the flat-plus-glows backdrop
    changed at most 1-2 channel levels, which is invisible on every display -
    refraction needs something behind the pane to bend, and Apple's is visible
    because a real desktop is behind it.  With soft diagonal bands the same
    displacement changes pixels by 54-185 levels, so the bend is obvious.

    They are kept low in contrast and wide in gradient on purpose: a band with a
    hard edge would read as a stripe painted on the page, and the point is that
    they are only noticeable where the glass bends them.

    When ``blurred`` is True the DWM is already blurring the real desktop
    behind this window, so painting an opaque page here would cover the blur
    completely.  In that mode the page is painted at reduced opacity and only
    the glows are drawn on top, at a reduced strength so they read as light on
    the glass rather than as a background.

    ``strength`` is how much of the blurred desktop is allowed to show, 0.0 to
    1.0.  This is the only honest blur-strength control available: the accent
    policy's GradientColor was measured to be ignored completely on this build
    (probe_tint_bytes.py - every alpha and every RGB produced byte-identical
    output), so the tint cannot be used to dial the blur.  Covering the blur
    with our own paint can.
    """
    strength = max(0.0, min(1.0, float(strength)))
    if not blurred:
        painter.fillRect(rect, palette.color("bg"))
        alpha = palette.glow_alpha
    else:
        cover = 1.0 - strength
        if cover > 0.0:
            painter.fillRect(rect, palette.alpha("bg", 255 * cover))
        alpha = int(palette.glow_alpha * (0.34 + 0.66 * (1.0 - strength)))
    for role, cx, cy, rx in (("glow_a", 0.16, 0.08, 0.62),
                             ("glow_b", 0.88, 0.92, 0.70)):
        centre_x = rect.left() + rect.width() * cx
        centre_y = rect.top() + rect.height() * cy
        radius = max(rect.width(), rect.height()) * rx
        glow = QRadialGradient(centre_x, centre_y, radius)
        glow.setColorAt(0.0, palette.alpha(role, alpha))
        glow.setColorAt(1.0, palette.alpha(role, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(glow)
        painter.drawRect(rect)

    # Soft pools of ambient light, in place of the diagonal bands.
    #
    # This is the third attempt, and the one the trade-off is finally honest
    # about.  A refraction is only visible where the backdrop has a gradient, and
    # a visible gradient IS a visible structure - so "invisible structure that
    # the glass can bend" does not exist.  Measured on the page
    # (tools/probe_backdrop_structure.py), the two are the same number:
    #
    #   glows only            local contrast  2    refraction shift  1 level
    #   diagonal bands 0.02   local contrast 44    refraction shift 20 levels
    #   these pools           local contrast 11    refraction shift  3 levels
    #
    # The bands scored best on refraction and worst on looks: on the rendered
    # window they read as diagonal streaks across the page, which is what
    # "the light mode looks bad" was.  The pools give up most of the bend to get
    # the page back, and the bend that remains is still there to be seen if you
    # look for it at the rim.
    #
    # Radial rather than linear, so there is no direction for the eye to pick up
    # as a stripe.  Built in the unit square under a single scale transform, for
    # the reason the bands needed it: the backdrop is rendered once at a fixed
    # 640x407 and stretched to whatever the window is, and only a geometry
    # expressed in normalised coordinates survives a non-uniform stretch
    # (tools/verify_backdrop_cache.py).
    pool_alpha = int(palette.pool_alpha * (0.55 + 0.45 * (1.0 - strength)))
    if pool_alpha > 0:
        radius = palette.pool_radius
        for cx, cy, role in ((0.20, 0.22, "glow_a"), (0.52, 0.55, "band"),
                             (0.84, 0.30, "glow_b"), (0.34, 0.86, "glow_b"),
                             (0.72, 0.80, "glow_a")):
            painter.save()
            painter.setTransform(QTransform.fromScale(rect.width(), rect.height())
                                 * painter.transform())
            painter.translate(rect.left(), rect.top())
            painter.setPen(Qt.PenStyle.NoPen)
            pool = QRadialGradient(cx, cy, radius)
            pool.setColorAt(0.0, palette.alpha(role, pool_alpha))
            pool.setColorAt(1.0, palette.alpha(role, 0))
            painter.setBrush(pool)
            painter.drawRect(QRectF(0.0, 0.0, 1.0, 1.0))
            painter.restore()


def paint_blur_band(painter, rect, palette, radius, path=None):
    """Cover the unblurred ring the two-window blur route leaves at the edge.

    The helper window that carries the acrylic is a rectangle inset by
    ``BLUR_INSET``, so just inside this window's edge there is a band where the
    desktop is NOT blurred.  Painting an opaque band over it hides that, which is
    what makes the route cost nothing visible.

    Must be called with the squircle clip already set: the pen is twice
    ``BLUR_BAND`` wide so that the inner half lands inside the clip and the
    outer half is discarded, which is what keeps the corner clean.  A pen of
    exactly ``BLUR_BAND`` would only cover half the ring.

    ``path`` is the squircle the caller already built for the clip.  Passing it
    in matters: this runs on every frame of a mouse resize, and building a
    second path there cost 2.045ms a frame (tools/probe_resize_drag.py) against
    a 16.67ms budget at 60Hz - the one thing this route must not do is slow the
    drag down.

    Nothing to do when the radius is 0 (a maximised window has no corner, so the
    helper is not inset and there is no ring).
    """
    if radius <= 0:
        return
    if path is None:
        path = squircle_path_fast(rect, radius)
    pen = QPen(blur_band_colour(palette), BLUR_BAND * 2)
    pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(path)


def paint_glass_bar(painter, rect, palette, edge="bottom", strength=1.0):
    """Flat glass for a full-width bar (header, sidebar).

    No rounded corners and no shadow, because these bars butt against the
    window edge.  They get the translucent fill plus a single lit edge on the
    side that faces the content, which is what separates a bar from a page
    without drawing a hard divider line.

    ``strength`` scales the fill: at 1.0 the bar is a normal translucent pane,
    and lower values let more of the blurred desktop through when the window
    is using real backdrop blur.

    The fill uses its own alpha, not the pane's.  A bar and a card sharing
    ``glass_fill_alpha`` puts them at the same level, and on the light palette
    that rendered as one flat grey slab from the top of the window to the bottom
    of the sidebar with no reading of where the chrome ends and the content
    begins.  A bar is chrome: it sits behind nothing, so it can be much thinner
    than a card, which has to stay legible under text.
    """
    if rect.width() <= 1 or rect.height() <= 1:
        return
    alpha = max(0, int(palette.glass_bar_alpha * strength))
    fill = QLinearGradient(0, rect.top(), 0, rect.bottom())
    fill.setColorAt(0.0, palette.alpha("glass_fill", alpha))
    fill.setColorAt(1.0, palette.alpha("glass_fill_bottom", alpha))
    painter.fillRect(rect, fill)
    # The bar's own edge is a separate role from the pane's rim, for the same
    # reason ``control_rim`` is: a pane has no outline now, but a bar still needs
    # a lit edge to say where it ends.
    #
    # It is drawn as a soft ramp rather than a 1px line.  A single opaque-ish
    # pixel is a hard line at every scale - on the light palette it read as a
    # white rule down the sidebar, and lowering the alpha only made it a fainter
    # hard line, not a softer one.  Three pixels of decreasing alpha still cost
    # one stroke each and land on a ramp the eye reads as an edge.
    edge_alpha = palette.glass_bar_edge_alpha
    if edge_alpha > 0:
        painter.setPen(Qt.PenStyle.NoPen)
        if edge == "bottom":
            y = rect.bottom()
            for index, share in enumerate((1.0, 0.55, 0.25)):
                painter.setBrush(palette.alpha("glass_bar_edge",
                                               edge_alpha * share))
                painter.drawRect(QRectF(rect.left(), y - index,
                                        rect.width(), 1.0))
        elif edge == "right":
            x = rect.right()
            for index, share in enumerate((1.0, 0.55, 0.25)):
                painter.setBrush(palette.alpha("glass_bar_edge",
                                               edge_alpha * share))
                painter.drawRect(QRectF(x - index, rect.top(),
                                        1.0, rect.height()))


class _BackdropCache(object):
    """One fixed-size rendering of the window backdrop, stretched to fit.

    ``paint_backdrop`` is a flat fill plus two radial gradients, and it costs
    1.89ms covering a 976x620 window (tools/probe_backdrop_cost.py).  Two things
    make that waste during a mouse resize:

    * the glows are resolution independent, so nothing about them has to be
      recomputed when the window changes size, yet the widget repaints them
      every frame, and
    * a pixmap keyed on the window size would miss every frame of a resize for
      the same reason.

    So the pane is rendered once at a fixed size and stretched to whatever the
    window currently is.  The key has no width or height in it at all, which is
    the whole point: resizing the window cannot invalidate it.

    It has to be stretched, not blitted 1:1.  ``paint_backdrop`` places the glow
    centres at fractions of the rect (``0.16 * width``, ``0.88 * height``), so a
    cache rendered at a fixed size has its glows in the wrong place once the
    window is a different size; taking a sub-rect instead was measured to differ
    from the real backdrop by up to 33 levels on a channel, which is a visibly
    shifted glow (tools/verify_backdrop_cache.py).  Stretched, the difference is
    worst channel 2, mean 0.37 on a 0-255 scale, and the cost is 0.98ms against
    1.89ms - the scale filter is itself most of the cost, which is why a bigger
    cache buys nothing (tools/probe_backdrop_stretch.py).
    """

    # The render size.  Stretch cost is flat from 256x163 to 976x620, so this is
    # picked for quality rather than speed: it is large enough that upscaling to
    # a maximised window stays smooth.
    WIDTH = 640
    HEIGHT = 407

    __slots__ = ("_image", "_key")

    def __init__(self):
        self._image = None
        self._key = None

    def invalidate(self):
        self._image = None
        self._key = None

    def image(self, palette, blurred=False, strength=1.0):
        """The cached backdrop as a QImage, rendering it if it has gone stale.

        The refraction layer has to sample the page behind a pane, and it cannot
        do that from ``draw`` - by then the page has already been painted and the
        pane is being drawn on top of it, so the only way to bend it is to have
        the image in hand and sample a scaled sub-rect of it.

        Returns None for a rect too small to matter, so a caller can just skip.
        """
        key = (palette.name, bool(blurred), round(float(strength), 3))
        if key != self._key or self._image is None:
            self._render(key, palette, blurred, strength)
        return self._image

    def _render(self, key, palette, blurred, strength):
        # QImage, and specifically NOT premultiplied.
        #
        # The two soft glows are radial gradients that fade to alpha 0, and
        # nearly all of their area is low-alpha.  On a premultiplied surface
        # the colour is stored multiplied by alpha and divided back out on
        # read, so at alpha 20 or so there are only a couple of bits left
        # per channel - the ramp cannot be represented and it comes out as
        # visible steps.  A QPixmap is always premultiplied, which is why
        # this was a QPixmap for a long time and why nobody saw it: the
        # direct paint to the window looked fine while the cache did not.
        #
        # Measured on the same gradient at the same size
        # (tools/probe_backdrop_banding.py): non-premultiplied ARGB32 has a
        # largest step of 1 level between neighbouring pixels, premultiplied
        # ARGB32 and QPixmap both have 6, with 35 steps of 4 or more across
        # one scanline.  Raising the cache resolution does not help at all -
        # 980x620 is a 1.00x stretch and still steps by 4 - because the loss
        # is in the format, not in the scale.
        image = QImage(self.WIDTH, self.HEIGHT, QImage.Format.Format_ARGB32)
        # QImage(w, h) leaves its memory uninitialised, and in blurred mode
        # paint_backdrop deliberately paints no page cover - at strength 1.0
        # it draws nothing but the two glows.  So without this fill the cache
        # was a sheet of opaque garbage, and drawing it over the window
        # erased the window's alpha channel completely: the DWM blur could
        # never reach the eye.  Measured with the fill missing, the page
        # moved by 11 levels out of 255 between a black and a white desktop
        # even at strength 1.0, where a bare acrylic window swings by the
        # full 255 (tools/probe_dwm_through.py).  With the fill, the cached
        # backdrop matches a direct paint to within 8 levels at every
        # strength, alpha included (tools/probe_backdrop_alpha.py).
        image.fill(QColor(0, 0, 0, 0))
        inner = QPainter(image)
        inner.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        paint_backdrop(inner, QRectF(0, 0, self.WIDTH, self.HEIGHT),
                       palette, blurred, strength)
        inner.end()
        self._image = image
        self._key = key

    def draw(self, painter, rect, palette, blurred=False, strength=1.0):
        """Paint the backdrop for ``rect``, from the cache when it applies."""
        if rect.width() <= 1 or rect.height() <= 1:
            return
        # No devicePixelRatio in the key or the cache size any more.
        #
        # The cache used to render at WIDTH * ratio and then get stretched to a
        # target measured in physical pixels, which meant the upscale factor
        # grew with the scale setting: 1.53x at 100%, 1.91x at 125%, 3.06x at
        # 200%.  A QImage with devicePixelRatio set is specified in logical
        # pixels and Qt does the DPI upscale itself, from the same logical
        # resolution the gradient was authored at, so the cache stays at
        # WIDTH x HEIGHT logical and one cached image serves every monitor the
        # window is dragged onto.
        image = self.image(palette, blurred, strength)
        if image is None:
            return

        # Smooth, because the source is always smaller than a real window and a
        # nearest-neighbour upscale would band the gradients.
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawImage(rect, self._image,
                          QRectF(0, 0, self._image.width(),
                                 self._image.height()))


class _GlassCache(object):
    """Remembers one rendered glass pane so it can be blitted instead of redrawn.

    Why this exists
    ---------------
    ``paint_glass`` costs about 5.4ms for a card the size of the settings pane,
    and a page draws two or three of them - that is the entire 16.6ms frame
    budget on its own, which is why resizing with the mouse dropped frames
    (tools/probe_resize_cost.py: full repaint 16.6ms, resize 19.7ms median,
    28.9ms worst).

    Almost none of that work changes between frames.  The bevel alone strokes
    the squircle outline once per inset step, so every frame re-rasterises the
    same anti-aliased curves.  A pane's appearance depends only on its size,
    its palette and its radius, so it is rendered once into a pixmap and blitted
    after that: measured 5.37ms -> 0.22ms, about 25x cheaper
    (tools/probe_glass_cache.py).

    Rebuilding every frame - which is what happens while the mouse drags a
    resize handle - costs 1.07x the direct paint, so the cache never makes
    things worse than they already were.
    """

    __slots__ = ("_pixmap", "_key")

    def __init__(self):
        self._pixmap = None
        self._key = None

    def invalidate(self):
        self._pixmap = None
        self._key = None

    def draw(self, painter, rect, palette, radius, shadow=True, bevel=True,
             backdrop=None, backdrop_rect=None):
        """Draw the pane for ``rect``, using the cache when it still matches.

        ``bevel=False`` is the cheap path, used while the window is being
        resized.  Every frame of a resize is a size the cache has never seen, so
        the pane is re-rendered each time and the full cost is paid per frame:
        measured 17.4ms for one resize frame, of which 6.3ms was three Card
        paintEvents, against a 16.67ms budget at 60Hz and 6.94ms at 144Hz
        (tools/probe_resize_cost.py).  Skipping the bevel - 2.03ms of the
        3.58ms a 760x303 pane costs - brings the pane to about 1.5ms without
        changing the silhouette, and the full pane is drawn again on the first
        frame after the drag stops.

        ``backdrop`` is the page behind the pane, and ``backdrop_rect`` is where
        this pane sits inside that image.  The refraction is drawn from it
        directly rather than being cached with the pane: a cached pane is an
        offscreen pixmap and has nothing behind it to bend, and the displacement
        depends on where the pane sits on the page, so two panes of the same size
        on different parts of the window bend different things.  Pass
        ``backdrop=None`` to skip it - that is what a resize frame does, since
        every frame is a new size and the bend would be redrawn for nothing.
        Measured at 1.74ms median on top of the 0.21ms cached blit, per pane
        (tools/probe_refraction_cost.py).
        """
        if backdrop is not None and backdrop_rect is not None:
            # ``rect`` is already the pane's body - the caller insets it by
            # SHADOW_PAD so the shadow is not clipped, and this method adds the
            # pad back when it blits.  An earlier version added pad again here
            # and bent a ring 8px inside the visible edge, which is why the
            # refraction was not visible on the pane at all.
            paint_refraction(painter, QRectF(rect), radius, backdrop,
                             backdrop_rect,
                             band=palette.refraction_band,
                             strength=palette.refraction_strength)

        ratio = painter.device().devicePixelRatioF() \
            if painter.device() is not None else 1.0
        pad = SHADOW_PAD if shadow else 0.0
        width = rect.width() + pad * 2
        height = rect.height() + pad * 2
        if width <= 2 or height <= 2:
            return
        key = (round(width, 2), round(height, 2), round(radius, 2),
               palette.name, bool(shadow), bool(bevel), round(ratio, 3))

        if key != self._key or self._pixmap is None:
            pixmap = QPixmap(int(width * ratio) + 1, int(height * ratio) + 1)
            pixmap.setDevicePixelRatio(ratio)
            pixmap.fill(Qt.GlobalColor.transparent)
            inner = QPainter(pixmap)
            inner.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            paint_glass(inner,
                        QRectF(pad, pad, rect.width(), rect.height()),
                        palette, radius, shadow, bevel)
            inner.end()
            self._pixmap = pixmap
            self._key = key

        painter.drawPixmap(
            QRectF(rect.left() - pad, rect.top() - pad, width, height),
            self._pixmap,
            QRectF(0, 0, self._pixmap.width(), self._pixmap.height()))


class GlassPanel(QWidget):
    """A pane of static glass that tracks the active palette."""

    def __init__(self, radius=RADIUS_LG, parent=None):
        super().__init__(parent)
        self._palette = THEMES[DEFAULT_THEME]
        self._radius = radius
        self._shadow = True
        self._cache = _GlassCache()

    def set_palette(self, palette):
        self._palette = palette
        self._cache.invalidate()
        self.update()

    def set_radius(self, radius):
        self._radius = radius
        self._cache.invalidate()
        self.update()

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        self._cache.draw(painter, rect, self._palette, self._radius,
                         self._shadow)
        painter.end()


# ------------------------------------------------------------- stylesheet
def build_stylesheet(density=1.0, font=None, theme=DEFAULT_THEME):
    def px(value):
        return "%dpx" % int(round(value * density))

    pal = palette_for(theme)
    ui_font = font or UI_FONT
    return """
QWidget {{
    color: {text};
    font-family: "{font}";
}}
QToolTip {{
    background: {card};
    color: {text};
    border: 1px solid {line};
    border-radius: {r_sm};
    padding: {s_xs} {s_sm};
}}
#Surface {{ background: transparent; }}
/* Header and Sidebar paint their own flat glass in GlassBar.paintEvent; the
   sheet must not put an opaque colour over it or the backdrop blur is lost. */
#Header {{ background: transparent; border: none; }}
#Sidebar {{ background: transparent; border: none; }}
#Brand {{ font-size: {t_head}; font-weight: 600; }}
#BrandTag {{ color: {muted}; font-size: {t_note}; }}
#SectionLabel {{ color: {faint}; font-size: {t_note}; letter-spacing: 1px;
    padding-left: {s_md}; }}
#PageTitle {{ font-size: {t_title}; font-weight: 600; }}
#Footer {{ color: {faint}; font-size: {t_note}; }}
#StateDot {{ color: {green}; font-size: {t_note}; font-weight: 600; }}

QPushButton#Nav {{
    background: transparent;
    border: none;
    border-radius: {r_sm};
    color: {muted};
    font-size: {t_body};
    padding: {s_sm} {s_md};
    text-align: left;
}}
QPushButton#Nav:hover {{ background: {card}; color: {text}; }}
QPushButton#Nav:checked {{
    background: {card};
    color: {accent};
    font-weight: 600;
}}

QPushButton#Chip {{
    background: {field};
    border: 1px solid {line};
    border-radius: {r_sm};
    color: {muted};
    font-size: {t_body};
    padding: {s_xs} {s_md};
}}
QPushButton#Chip:hover {{ border-color: {accent}; color: {text}; }}
QPushButton#Chip:checked {{
    background: {accent};
    border-color: {accent};
    color: {on_accent};
    font-weight: 600;
}}

QPushButton#Ghost {{
    background: {field};
    border: 1px solid {line};
    border-radius: {r_sm};
    color: {text};
    font-size: {t_body};
    padding: {s_sm} {s_lg};
}}
QPushButton#Ghost:hover {{ background: {card_hi}; border-color: {accent}; }}
QPushButton#Ghost:pressed {{ background: {line}; }}
QPushButton#Ghost:disabled {{ color: {faint}; border-color: {line}; }}

QPushButton#Primary {{
    background: {accent};
    border: 1px solid {accent};
    border-radius: {r_sm};
    color: {on_accent};
    font-size: {t_body};
    font-weight: 600;
    padding: {s_sm} {s_lg};
}}
QPushButton#Primary:hover {{ background: {accent_hi}; border-color: {accent_hi}; }}

QPushButton#Caption {{
    background: transparent;
    border: none;
    color: {muted};
    font-size: {t_head};
    padding: 0;
}}
QPushButton#Caption:hover {{ background: {card_hi}; color: {text}; }}
QPushButton#Caption#Close:hover {{ background: {danger}; color: #FFFFFF; }}

QPushButton#Language {{
    background: {field};
    border: 1px solid {line};
    border-radius: {r_sm};
    color: {text};
    font-size: {t_note};
    padding: {s_xs} {s_md};
}}
QPushButton#Language:hover {{ border-color: {accent}; }}

QMenu {{
    background: {card};
    border: 1px solid {line};
    border-radius: {r_md};
    padding: {s_xs};
}}
QMenu::item {{
    color: {text};
    font-size: {t_body};
    padding: {s_sm} {s_xl} {s_sm} {s_md};
    border-radius: {r_sm};
}}
QMenu::item:selected {{ background: {accent}; color: {on_accent}; }}
QMenu::item:checked {{ color: {accent}; }}
QMenu::separator {{ height: 1px; background: {line}; margin: {s_xs} {s_sm}; }}
QMenu::indicator {{ width: {t_body}; height: {t_body}; }}

QScrollArea {{ background: transparent; border: none; }}
QScrollArea > QWidget > QWidget {{ background: transparent; }}
QScrollBar:vertical {{
    background: transparent;
    width: {s_md};
    margin: 0;
}}
QScrollBar::handle:vertical {{
    /* Translucent.  The handle's length is the viewport ratio, so on a page that
       barely scrolls it is very nearly the whole track - at full opacity that is
       a solid 12x534 bar down the right edge, the heaviest thing left in the
       window once the panes went translucent (tools/probe_surface_roles.py
       measured 3980-6408 px of it per page).  At 200 it still reads against a
       card at 1.87:1 in light and 1.20:1 in dark, which is enough to find it,
       and it stops dominating the edge. */
    background: {handle};
    border-radius: {r_inner};
    min-height: {px36};
}}
QScrollBar::handle:vertical:hover {{ background: {accent}; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}

/* Cards paint their own glass in paintEvent; the sheet must stay out of it. */
#Card {{ background: transparent; border: none; }}
#CardTitle {{ font-size: {t_head}; font-weight: 600; }}
#CardNote {{ color: {muted}; font-size: {t_note}; }}
#RowTitle {{ font-size: {t_body}; }}
#RowNote {{ color: {muted}; font-size: {t_note}; }}
#Value {{ color: {accent}; font-size: {t_note}; font-weight: 600; }}
#Hint {{ color: {warn}; font-size: {t_note}; }}
#StatLabel {{ color: {muted}; font-size: {t_note}; }}
#StatValue {{ font-size: {t_stat}; font-weight: 600; }}

QPlainTextEdit#Mono {{
    background: {mono_field};
    border: 1px solid {line};
    border-radius: {r_sm};
    color: {green};
    font-family: "{mono}";
    font-size: {t_note};
    padding: {s_sm};
    selection-background-color: {accent};
    selection-color: {on_accent};
}}
/* QPlainTextEdit draws its text on an internal viewport, which does not inherit
   the frame's background - it keeps the palette default, which is opaque.  That
   viewport is what the two solid plates on the debug page actually were: 712x200
   and 712x130 at fill ratio 1.00, 234780 pixels (tools/probe_surface_roles.py).
   Setting only the frame's background leaves them exactly as they were, so the
   viewport gets the same translucent colour explicitly. */
QPlainTextEdit#Mono > QWidget {{
    background: {mono_field};
}}
""".format(
        bg=pal.bg, panel=pal.panel, card=pal.card, card_hi=pal.card_hi,
        field=pal.field, line=pal.line, text=pal.text, muted=pal.muted,
        faint=pal.faint, accent=pal.accent, accent_hi=pal.accent_hi,
        on_accent=pal.on_accent, green=pal.green, warn=pal.warn,
        danger=pal.danger, font=ui_font, mono=MONO_FONT,
        mono_field=css_rgba(pal.mono_field, pal.mono_field_alpha),
        handle=css_rgba(pal.line, 200),
        t_title=px(SIZE_TITLE), t_stat=px(SIZE_STAT), t_head=px(SIZE_HEAD),
        t_body=px(SIZE_BODY), t_note=px(SIZE_NOTE),
        s_xs=px(SPACE_XS), s_sm=px(SPACE_SM), s_md=px(SPACE_MD),
        s_lg=px(SPACE_LG), s_xl=px(SPACE_XL),
        r_inner=px(RADIUS_INNER), r_sm=px(RADIUS_SM),
        r_md=px(RADIUS_MD), r_lg=px(RADIUS_LG),
        px36=px(36))


# --------------------------------------------------------------- controls
class RoundButton(QWidget):
    """A soft pill button that paints itself and animates one value.

    Why not a QPushButton with a stylesheet: a stylesheet gives a hard cut
    between normal and hover, and the only way to animate it is to re-parse and
    re-apply the sheet.  Here ``_hover`` and ``_press`` are two floats that a
    single QPropertyAnimation drives, and every visual state (fill, rim,
    highlight, glyph colour) is interpolated from them.  One animation per
    state, no per-frame Python work beyond a repaint, and the motion is eased
    rather than stepped.

    ``kind`` selects the palette role: ``"plain"`` tints toward the card colour,
    ``"danger"`` toward the red used by the close button.
    """

    clicked = Signal()

    def __init__(self, text="", kind="plain", parent=None, palette=None):
        super().__init__(parent)
        self._text = text
        self._kind = kind
        self._palette = palette or THEMES[DEFAULT_THEME]
        self._hover = 0.0
        self._press = 0.0
        self._hover_anim = None
        self._press_anim = None
        self._hovering = False
        self._caret = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)

    # ------------------------------------------------------------- api
    def set_caret(self, enabled):
        """Mark this button as opening a menu; draws a vector caret after the
        label instead of relying on a font glyph."""
        enabled = bool(enabled)
        if enabled != self._caret:
            self._caret = enabled
            self.updateGeometry()
            self.update()

    def setText(self, text):
        if text != self._text:
            self._text = text
            self.updateGeometry()
            self.update()

    def text(self):
        return self._text

    def set_palette(self, palette):
        self._palette = palette
        self.update()

    def sizeHint(self):
        # The language button carries a real label ("繁體中文"), so a fixed
        # 44px hint made the text overflow the capsule.  Measure the label and
        # add the same horizontal breathing room the glyph-only buttons have.
        font = QFont(UI_FONT)
        font.setPixelSize(self._label_size())
        width = QFontMetrics(font).horizontalAdvance(self._text)
        if self._caret:
            width += 7 + 7          # gap + caret width, matching paintEvent
        return QSize(max(46, width + 24), 32)

    def minimumSizeHint(self):
        return self.sizeHint()

    def _label_size(self):
        """Label pixel size.  A real word is body size; a 1-2 char tag is head
        size, because at 14px a two-character tag looks lost in the button."""
        return SIZE_HEAD if len(self._text) <= 2 else SIZE_BODY

    # --------------------------------------------------------- animation
    def _get_hover(self):
        return self._hover

    def _set_hover(self, value):
        self._hover = float(value)
        self.update()

    def _get_press(self):
        return self._press

    def _set_press(self, value):
        self._press = float(value)
        self.update()

    hover = Property(float, _get_hover, _set_hover)
    press = Property(float, _get_press, _set_press)

    def _animate(self, name, prop, start, end, duration, curve):
        anim = getattr(self, name)
        if anim is not None:
            anim.stop()
        anim = QPropertyAnimation(self, prop, self)
        anim.setDuration(duration)
        anim.setEasingCurve(curve)
        anim.setStartValue(start)
        anim.setEndValue(end)
        setattr(self, name, anim)
        anim.start()

    def _to_hover(self, target):
        if abs(target - self._hover) < 0.001:
            return
        # Ease out: the pill should arrive quickly and settle, not drift.
        self._animate("_hover_anim", b"hover", self._hover, target, 160,
                      QEasingCurve.Type.OutCubic)

    def _to_press(self, target):
        if abs(target - self._press) < 0.001:
            return
        # Pressing in is fast, releasing eases out over a longer beat so the
        # pill visibly springs back instead of snapping.
        going_in = target > self._press
        self._animate("_press_anim", b"press", self._press, target,
                      90 if going_in else 220,
                      QEasingCurve.Type.OutCubic if going_in
                      else QEasingCurve.Type.OutBack)

    # ------------------------------------------------------------- input
    def enterEvent(self, event):
        self._hovering = True
        self._to_hover(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovering = False
        self._to_hover(0.0)
        self._to_press(0.0)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._to_press(1.0)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        self._to_press(0.0)
        if self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        event.accept()

    # ------------------------------------------------------------- paint
    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pal = self._palette
        h = self._hover
        k = self._press

        # The pill shrinks a little while pressed, which is what makes it read
        # as a physical surface rather than a colour change.  The amounts match
        # CaptionButton exactly (0.5 + k*1.0), so the two button families that
        # sit side by side in the header press the same way.
        inset = 0.5 + k * 1.0
        rect = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        if rect.width() <= 2 or rect.height() <= 2:
            p.end()
            return
        radius = rect.height() / 2.0 if self._kind == "pill" else RADIUS_INNER

        if self._kind == "danger":
            base = pal.alpha("danger", int(255 * (0.16 + 0.84 * h)))
            rim_role, rim_a = "danger", 60 + 150 * h
        else:
            base = pal.alpha("card_hi", int(255 * (0.30 + 0.70 * h)))
            # A control's own edge, not the pane's.  These used to share
            # ``glass_rim_alpha``, and when the light palette's rim went to 0 -
            # a card must not be outlined - the buttons lost their edges too and
            # dissolved into the card.  A control sits ON a pane and does need a
            # boundary; a pane sits on the page and does not.
            rim_role, rim_a = "control_rim", pal.control_rim_alpha + 60 * h

        path = squircle_path(rect, radius)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(base)
        p.drawPath(path)

        # Top sheen, only once the pointer is on it; it is the cue that the
        # surface is lit, so it should not be there at rest.
        if h > 0.01:
            sheen = QLinearGradient(0, rect.top(), 0, rect.bottom())
            sheen.setColorAt(0.0, pal.alpha(
                "glass_sheen", int(pal.glass_sheen_alpha * h)))
            sheen.setColorAt(0.5, pal.alpha("glass_sheen", 0))
            p.setBrush(sheen)
            p.drawPath(path)

        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(pal.alpha(rim_role, int(min(255, rim_a))), 1))
        p.drawPath(path)

        # Glyph: plain colour at rest, white on the danger pill, and always a
        # touch brighter while pressed.
        if self._kind == "danger" and h > 0.5:
            colour = QColor("#FFFFFF")
        else:
            colour = QColor(pal.text if h > 0.5 else pal.muted)
        p.setPen(colour)
        font = QFont(pal.font_hint if hasattr(pal, "font_hint") else UI_FONT)
        font.setPixelSize(self._label_size())
        p.setFont(font)

        # A trailing caret is drawn as vector geometry, not the "▾" character.
        # The character is a font glyph: its weight and style do not match the
        # 1.25px strokes of the caption icons next to it, and the two spaces
        # needed to separate it from the label left an awkward gap.  The caret
        # here uses the same pen as CaptionButton's glyphs.
        label, caret = self._split_caret()
        if caret:
            metrics = QFontMetrics(font)
            gap = 7
            caret_w = 7
            total = metrics.horizontalAdvance(label) + gap + caret_w
            x = (rect.width() - total) / 2.0
            p.drawText(QRectF(rect.left() + x, rect.top(),
                              metrics.horizontalAdvance(label), rect.height()),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                       label)
            cx = rect.left() + x + metrics.horizontalAdvance(label) + gap
            cy = rect.center().y()
            pen = QPen(colour, 1.25)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            # A caret, not a tick: the two arms are 7px apart and 3.4px deep,
            # so it reads as a downward chevron.  At 9px wide by 4.8px deep the
            # arms were close to 45 degrees each and it read as a check mark.
            path = QPainterPath()
            path.moveTo(cx, cy - 1.7)
            path.lineTo(cx + caret_w / 2.0, cy + 1.7)
            path.lineTo(cx + caret_w, cy - 1.7)
            p.drawPath(path)
        else:
            p.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._text)
        p.end()

    def _split_caret(self):
        """Split a trailing caret marker off the label.

        ``set_caret(True)`` marks the button as a menu opener; the marker is
        drawn as vector geometry rather than being part of the text, so the
        label measured for the size hint is the real label.
        """
        if not self._caret:
            return self._text, False
        return self._text, True


class CaptionButton(QWidget):
    """A window caption button that draws its glyph as vector geometry.

    Why not a text character
    ------------------------
    The first version used "–", "□" and "×".  Those are font glyphs, so they
    sit wherever the font's baseline and advance width put them: the dash rides
    high, the square is drawn at cap height, the cross is optically off-centre,
    and none of them is centred on the button's geometric centre.  They also
    render differently per font, which is why they looked inconsistent.

    Here each glyph is built from the button's centre in code, so all three
    are centred by construction and identical in weight and extent.  The
    "restore" glyph (maximized state) is two offset rectangles, drawn the same
    way.

    ``glyph`` is one of ``min`` / ``max`` / ``restore`` / ``close``.
    """

    clicked = Signal()

    def __init__(self, glyph="close", parent=None, palette=None,
                 danger=False):
        super().__init__(parent)
        self._glyph = glyph
        self._danger = danger
        self._palette = palette or THEMES[DEFAULT_THEME]
        self._hover = 0.0
        self._press = 0.0
        self._hover_anim = None
        self._press_anim = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setFixedSize(QSize(46, CONTROL_H))

    def set_glyph(self, glyph):
        if glyph != self._glyph:
            self._glyph = glyph
            self.update()

    def glyph(self):
        return self._glyph

    def set_palette(self, palette):
        self._palette = palette
        self.update()

    def sizeHint(self):
        return QSize(46, CONTROL_H)

    # --------------------------------------------------------- animation
    def _get_hover(self):
        return self._hover

    def _set_hover(self, value):
        self._hover = float(value)
        self.update()

    def _get_press(self):
        return self._press

    def _set_press(self, value):
        self._press = float(value)
        self.update()

    hover = Property(float, _get_hover, _set_hover)
    press = Property(float, _get_press, _set_press)

    def _animate(self, name, prop, start, end, duration, curve):
        anim = getattr(self, name)
        if anim is not None:
            anim.stop()
        anim = QPropertyAnimation(self, prop, self)
        anim.setDuration(duration)
        anim.setEasingCurve(curve)
        anim.setStartValue(start)
        anim.setEndValue(end)
        setattr(self, name, anim)
        anim.start()

    def _to_hover(self, target):
        if abs(target - self._hover) < 0.001:
            return
        self._animate("_hover_anim", b"hover", self._hover, target, 150,
                      QEasingCurve.Type.OutCubic)

    def _to_press(self, target):
        if abs(target - self._press) < 0.001:
            return
        going_in = target > self._press
        self._animate("_press_anim", b"press", self._press, target,
                      80 if going_in else 200,
                      QEasingCurve.Type.OutCubic if going_in
                      else QEasingCurve.Type.OutBack)

    # ------------------------------------------------------------- input
    def enterEvent(self, event):
        self._to_hover(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._to_hover(0.0)
        self._to_press(0.0)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._to_press(1.0)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        self._to_press(0.0)
        if self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        event.accept()

    # ------------------------------------------------------------- paint
    def _draw_glyph(self, painter, cx, cy, colour):
        """Draw the glyph centred on (cx, cy) with a fixed 1.25px stroke.

        Every glyph is built from the same centre and the same half-extent, so
        the three are centred by construction rather than by font metrics.
        """
        half = 5.0            # half the glyph's extent
        pen = QPen(colour, 1.25)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        glyph = self._glyph
        if glyph == "min":
            # A single horizontal line exactly on the centre line.  A dash
            # glyph from a font rides above this, which is what made it look
            # uncentred.
            painter.drawLine(QPointF(cx - half, cy), QPointF(cx + half, cy))
        elif glyph == "max":
            painter.drawRect(QRectF(cx - half, cy - half, half * 2, half * 2))
        elif glyph == "restore":
            # Two offset rectangles: the back one sits up and to the left, the
            # front one down and to the right.  Only the back rectangle's top
            # and left edges are visible - its right and bottom edges fall
            # inside the front rectangle - so it is drawn as an L spanning its
            # full extent.  (An earlier version stopped the L where the front
            # rectangle begins, which left a 2.6px hook instead of a glyph.)
            gap = 2.6
            span = half * 2 - gap
            front = QRectF(cx - half + gap, cy - half + gap, span, span)
            painter.drawRect(front)
            path = QPainterPath()
            path.moveTo(cx - half + span, cy - half)      # back top-right
            path.lineTo(cx - half, cy - half)             # back top-left
            path.lineTo(cx - half, cy - half + span)      # back bottom-left
            painter.drawPath(path)
        else:
            # Close: two diagonals through the centre, so it is symmetric
            # about both axes.
            painter.drawLine(QPointF(cx - half, cy - half),
                             QPointF(cx + half, cy + half))
            painter.drawLine(QPointF(cx - half, cy + half),
                             QPointF(cx + half, cy - half))

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pal = self._palette
        h = self._hover
        k = self._press

        inset = 0.5 + k * 1.0
        rect = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        if rect.width() <= 2 or rect.height() <= 2:
            p.end()
            return

        if self._danger:
            base = pal.alpha("danger", int(255 * (0.16 + 0.84 * h)))
            rim_role, rim_a = "danger", 60 + 150 * h
        else:
            base = pal.alpha("card_hi", int(255 * (0.30 + 0.70 * h)))
            # A control's own edge, not the pane's.  These used to share
            # ``glass_rim_alpha``, and when the light palette's rim went to 0 -
            # a card must not be outlined - the buttons lost their edges too and
            # dissolved into the card.  A control sits ON a pane and does need a
            # boundary; a pane sits on the page and does not.
            rim_role, rim_a = "control_rim", pal.control_rim_alpha + 60 * h

        path = squircle_path(rect, RADIUS_INNER)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(base)
        p.drawPath(path)

        if h > 0.01:
            sheen = QLinearGradient(0, rect.top(), 0, rect.bottom())
            sheen.setColorAt(0.0, pal.alpha(
                "glass_sheen", int(pal.glass_sheen_alpha * h)))
            sheen.setColorAt(0.5, pal.alpha("glass_sheen", 0))
            p.setBrush(sheen)
            p.drawPath(path)

        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(pal.alpha(rim_role, int(min(255, rim_a))), 1))
        p.drawPath(path)

        # White on a hovered danger pill, otherwise the normal text colours.
        if self._danger and h > 0.5:
            colour = QColor("#FFFFFF")
        else:
            colour = QColor(pal.text if h > 0.5 else pal.muted)

        # The glyph is centred on the button, not on the inset rect, so the
        # press animation moves the background under a steady icon.
        self._draw_glyph(p, self.width() / 2.0, self.height() / 2.0, colour)
        p.end()


class SoftButton(QAbstractButton):
    """A button that paints its own squircle background.

    Why this exists instead of a QPushButton with ``border-radius``: Qt's
    stylesheet engine draws every rounded corner as a circular arc, so there is
    no way to get a G2-continuous corner from QSS at all.  Any button that
    needs a soft corner therefore has to paint itself.

    It subclasses QAbstractButton rather than QWidget so the existing
    QButtonGroup wiring keeps working unchanged - QButtonGroup only accepts
    QAbstractButton.  Painting is fully overridden, so none of the native
    button drawing is used.
    """

    def __init__(self, text="", kind="ghost", parent=None, palette=None,
                 radius=RADIUS_SM, icon=None):
        super().__init__(parent)
        self._kind = kind
        self._radius = radius
        self._palette = palette or THEMES[DEFAULT_THEME]
        self._hover = 0.0
        self._press = 0.0
        self._hover_anim = None
        self._press_anim = None
        self._pad_h = SPACE_MD
        self._pad_v = SPACE_XS
        self._align = Qt.AlignmentFlag.AlignCenter
        # An icon name from qtui.icons, drawn in the label's colour.  The
        # reference sidebar puts one to the left of every nav label, and a path
        # keeps it identical on every machine - a font glyph would depend on
        # which face Qt falls back to.
        self._icon = icon
        self._icon_size = 16.0
        self._icon_gap = SPACE_SM
        # 1.0 = expanded, 0.0 = collapsed to icons only.  Driven by the
        # sidebar's collapse animation, so the label fades and the icon slides
        # to the row's centre in step with the width rather than snapping.
        self._expand = 1.0
        # When set, a selected nav row does not paint its own plate - the
        # sidebar paints one shared plate and animates it between rows.  See
        # _colours.
        self._external_plate = False
        self.setText(text)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    # ------------------------------------------------------------- api
    def set_palette(self, palette):
        self._palette = palette
        self.update()

    def set_icon(self, name, size=16.0, gap=SPACE_SM):
        self._icon = name
        self._icon_size = float(size)
        self._icon_gap = float(gap)
        self.updateGeometry()
        self.update()

    def set_padding(self, horizontal, vertical):
        self._pad_h = horizontal
        self._pad_v = vertical
        self.updateGeometry()
        self.update()

    def set_alignment(self, alignment):
        self._align = alignment
        self.update()

    def set_expand(self, value):
        """0.0 = icons only, 1.0 = icon plus label.

        Only repaints; the row's width comes from the sidebar's own animation,
        so this is a pure visual parameter rather than a layout change.
        """
        value = float(max(0.0, min(1.0, value)))
        if abs(value - self._expand) < 0.001:
            return
        self._expand = value
        self.update()

    def set_external_plate(self, enabled):
        """Hand the selected plate over to the parent, which can slide it."""
        self._external_plate = bool(enabled)
        self.update()

    def _icon_width(self):
        """Horizontal room the icon takes, 0 when there is none."""
        if not self._icon:
            return 0.0
        return self._icon_size + self._icon_gap

    def sizeHint(self):
        font = QFont(UI_FONT)
        font.setPixelSize(SIZE_BODY)
        metrics = QFontMetrics(font)
        width = (metrics.horizontalAdvance(self.text()) + self._pad_h * 2
                 + self._icon_width() + 2)
        # The height is the shared control height, not the text height.  It used
        # to be metrics.height() + padding, which came out at 34 for a nav item
        # while the caption buttons were a fixed 32 - two rhythms in one window,
        # and setMinimumHeight could not correct it because minimumSizeHint
        # returned this same value.
        return QSize(max(width, 40), CONTROL_H)

    def minimumSizeHint(self):
        return self.sizeHint()

    # --------------------------------------------------------- animation
    def _get_hover(self):
        return self._hover

    def _set_hover(self, value):
        self._hover = float(value)
        self.update()

    def _get_press(self):
        return self._press

    def _set_press(self, value):
        self._press = float(value)
        self.update()

    hover = Property(float, _get_hover, _set_hover)
    press = Property(float, _get_press, _set_press)

    def _animate(self, name, prop, start, end, duration, curve):
        anim = getattr(self, name)
        if anim is not None:
            anim.stop()
        anim = QPropertyAnimation(self, prop, self)
        anim.setDuration(duration)
        anim.setEasingCurve(curve)
        anim.setStartValue(start)
        anim.setEndValue(end)
        setattr(self, name, anim)
        anim.start()

    def _to_hover(self, target):
        if abs(target - self._hover) < 0.001:
            return
        self._animate("_hover_anim", b"hover", self._hover, target, 150,
                      QEasingCurve.Type.OutCubic)

    def _to_press(self, target):
        if abs(target - self._press) < 0.001:
            return
        going_in = target > self._press
        self._animate("_press_anim", b"press", self._press, target,
                      80 if going_in else 200,
                      QEasingCurve.Type.OutCubic if going_in
                      else QEasingCurve.Type.OutBack)

    # ------------------------------------------------------------- input
    def enterEvent(self, event):
        if self.isEnabled():
            self._to_hover(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._to_hover(0.0)
        self._to_press(0.0)
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if not self.isEnabled() or event.button() != Qt.MouseButton.LeftButton:
            super().mousePressEvent(event)
            return
        self._to_press(1.0)
        event.accept()

    def mouseReleaseEvent(self, event):
        if not self.isEnabled() or event.button() != Qt.MouseButton.LeftButton:
            super().mouseReleaseEvent(event)
            return
        self._to_press(0.0)
        if self.rect().contains(event.position().toPoint()):
            if self.isCheckable():
                self.setChecked(not self.isChecked())
            # QAbstractButton.clicked carries no argument; emitting with one
            # raises TypeError at runtime.  Call sites that used to read the
            # QPushButton argument simply ignore the absence of one.
            self.clicked.emit()
        event.accept()

    # ------------------------------------------------------------- paint
    def _colours(self):
        """(fill, rim, text) for the current state.

        ``kind`` picks the role set; ``checked`` swaps in the accent, and hover
        only moves the rim and text so a selected chip does not wash out.
        """
        pal = self._palette
        h = self._hover
        k = self._press
        if self._kind == "primary":
            fill = pal.alpha("accent_hi" if h > 0.5 else "accent", 255)
            rim = pal.alpha("accent_hi" if h > 0.5 else "accent", 255)
            return fill, rim, QColor(pal.on_accent)
        if self._kind == "nav":
            # A nav item is a plate that appears under the pointer and stays
            # under the selected item.  The reference sidebar measured the
            # selected plate at 245px inside a 254px sidebar - 10px inset on
            # each side - and 40px tall, with a fill of rgb(49,49,49) against
            # a rgb(31,31,31) background (tools/probe_sidebar_ref.py).
            #
            # It is drawn as glass rather than as that flat fill, because the
            # rest of this window is: a translucent body so the blurred desktop
            # comes through, a lit top edge, and a refraction band.  The
            # silhouette and the proportions are the reference's; the material
            # is the window's.
            #
            # A selected row draws NO plate of its own when ``_external_plate``
            # is set: the sidebar paints one shared plate and slides it between
            # rows, so a page change is one moving shape instead of one shape
            # vanishing and another appearing.  Hover still gets its own plate,
            # because a hover is not a selection and must not move the marker.
            if self.isChecked():
                if self._external_plate:
                    fill = QColor(0, 0, 0, 0)
                else:
                    fill = pal.alpha("glass_fill", pal.glass_fill_alpha)
                text = QColor(pal.text)
            else:
                fill = pal.alpha("glass_fill", int(pal.glass_fill_alpha * 0.62 * h))
                text = QColor(pal.text if h > 0.5 else pal.muted)
            return fill, None, text
        if self.isChecked():
            return (pal.alpha("accent", 255), pal.alpha("accent", 255),
                    QColor(pal.on_accent))
        fill = pal.alpha("field" if h <= 0.5 else "card_hi", 255)
        rim = pal.alpha("accent" if h > 0.5 else "line", 255)
        text = QColor(pal.text if h > 0.5 else pal.muted)
        if k > 0.5:
            fill = pal.alpha("line", 255)
        return fill, rim, text

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pal = self._palette
        k = self._press
        # ``h`` has to be read here as well as in _colours(): the nav plate below
        # fades its edge by hover, and a NameError raised inside a paintEvent
        # comes back through a C++ virtual call, where PySide6 aborts the process
        # instead of printing a traceback - the window just dies on show().
        h = self._hover

        inset = 0.5 + k * 1.0
        rect = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        if rect.width() <= 2 or rect.height() <= 2:
            p.end()
            return

        fill, rim, text = self._colours()
        if not self.isEnabled():
            fill = pal.alpha("field", 255)
            rim = pal.alpha("line", 255)
            text = QColor(pal.faint)

        path = squircle_path(rect, self._radius)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(fill)
        p.drawPath(path)
        if rim is not None:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(rim, 1))
            p.drawPath(path)

        # A selected nav plate gets the same edge treatment as a glass pane: a
        # lit top edge and a refraction band that follows the squircle.  Without
        # it the plate is a flat rounded rectangle sitting on a glass sidebar,
        # which reads as a different material from everything around it.
        #
        # With ``_external_plate`` the selected row's edge and band belong to
        # the shared plate the sidebar slides, so this block only runs for the
        # hover plate.  Drawing them here as well would leave a second rim
        # behind at the old row for the length of the slide.
        own_selected = self.isChecked() and not self._external_plate
        if self._kind == "nav" and (own_selected or (h > 0.01
                                                     and not self.isChecked())):
            amount = 1.0 if own_selected else h
            p.setBrush(Qt.BrushStyle.NoBrush)
            edge = QLinearGradient(0, rect.top(), 0, rect.bottom())
            edge.setColorAt(0.0, pal.alpha(
                "glass_bevel_hi", int(pal.glass_bevel_hi_alpha * 0.55 * amount)))
            edge.setColorAt(0.5, pal.alpha("glass_bevel_hi", 0))
            edge.setColorAt(1.0, pal.alpha(
                "glass_bevel_lo", int(pal.glass_bevel_lo_alpha * 0.8 * amount)))
            p.setPen(QPen(edge, 1))
            p.drawPath(path)
            # The prismatic edge.  Only on the selected plate: on a hover it
            # would fire on every row the pointer crosses, and the point of the
            # effect is that it marks where the selection is.
            if own_selected:
                paint_dispersion(p, rect, self._radius, amount=0.85, width=1.1)

        p.setPen(text)
        font = QFont(UI_FONT)
        font.setPixelSize(SIZE_BODY)
        if self.isChecked() or self._kind == "primary":
            font.setWeight(QFont.Weight.DemiBold)
        p.setFont(font)
        # The label is drawn inside the padding box, not the full rect.
        # sizeHint() already reserves _pad_h on each side, so drawing on the
        # whole rect left a left-aligned label sitting 1px from the pill's
        # rounded edge - the text looked like it was cut by the border.
        text_rect = rect.adjusted(self._pad_h, self._pad_v,
                                  -self._pad_h, -self._pad_v)

        if self._icon:
            # Icon first, then the label after it.  The reference puts the icon
            # at 13px from the plate's left edge and the label 20px further on,
            # so the gap is wider than the icon's own inset - which is what
            # stops the pair reading as one blob.
            #
            # Collapsing slides the icon to the row's centre and fades the
            # label out, rather than letting the width squeeze the label into
            # the icon: the sidebar animates its width, so at every frame
            # between the two states the icon is somewhere between the inset
            # position and the centre, and the label is partly transparent.
            size = self._icon_size
            e = self._expand
            inset_left = text_rect.left()
            centre_left = rect.center().x() - size / 2.0
            icon_left = inset_left + (centre_left - inset_left) * (1.0 - e)
            icon_rect = QRectF(icon_left, rect.center().y() - size / 2.0,
                               size, size)
            draw_icon(p, self._icon, icon_rect, text)
            if e < 0.999:
                # The label rides in from the right as the row widens, so it
                # appears to be uncovered rather than faded in place.
                slide = (1.0 - e) * 14.0
                text_rect = QRectF(icon_rect.right() + self._icon_gap + slide,
                                   text_rect.top(),
                                   max(1.0, text_rect.right()
                                       - icon_rect.right() - self._icon_gap),
                                   text_rect.height())
                faded = QColor(text)
                faded.setAlpha(int(text.alpha() * e))
                p.setPen(faded)
            else:
                text_rect = QRectF(icon_rect.right() + self._icon_gap,
                                   text_rect.top(),
                                   max(1.0, text_rect.right()
                                       - icon_rect.right() - self._icon_gap),
                                   text_rect.height())

        if self._expand > 0.02:
            p.drawText(text_rect, self._align, self.text())
        p.end()


class Switch(QWidget):
    """A macOS-style toggle. Painted in one pass, animates only the knob."""

    toggled = Signal(bool)

    def __init__(self, checked=False, parent=None, palette=None):
        super().__init__(parent)
        self._checked = bool(checked)
        self._offset = 1.0 if checked else 0.0
        self._anim = None
        self._palette = palette or THEMES[DEFAULT_THEME]
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._apply_size()

    def set_palette(self, palette):
        self._palette = palette
        self.update()

    def _apply_size(self):
        self.setFixedSize(QSize(46, 26))

    def isChecked(self):
        return self._checked

    def setChecked(self, checked, animate=True):
        checked = bool(checked)
        if checked == self._checked:
            return
        self._checked = checked
        if animate:
            self._animate(1.0 if checked else 0.0)
        else:
            self._offset = 1.0 if checked else 0.0
            self.update()

    def _animate(self, target):
        if self._anim is not None:
            self._anim.stop()
        self._anim = QPropertyAnimation(self, b"progress", self)
        self._anim.setDuration(150)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.setStartValue(self._offset)
        self._anim.setEndValue(target)
        self._anim.start()

    def _get_progress(self):
        return self._offset

    def _set_progress(self, value):
        self._offset = float(value)
        self.update()

    progress = Property(float, _get_progress, _set_progress)

    def sizeHint(self):
        return QSize(46, 26)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.setChecked(not self._checked)
            self.toggled.emit(self._checked)
        super().mouseReleaseEvent(event)

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.setChecked(not self._checked)
            self.toggled.emit(self._checked)
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pal = self._palette
        w, h = self.width(), self.height()
        radius = h / 2.0
        track = QPainterPath()
        track.addRoundedRect(QRectF(0, 0, w, h), radius, radius)
        off = QColor(pal.switch_off)
        on = QColor(pal.accent)
        p.fillPath(track, QColor(
            int(off.red() + (on.red() - off.red()) * self._offset),
            int(off.green() + (on.green() - off.green()) * self._offset),
            int(off.blue() + (on.blue() - off.blue()) * self._offset)))
        p.setPen(QPen(pal.alpha("glass_rim", max(30, pal.glass_rim_alpha // 2)), 1))
        p.drawPath(track)
        knob = h - 6.0
        x = 3.0 + self._offset * (w - knob - 6.0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(pal.knob))
        p.drawEllipse(QRectF(x, 3.0, knob, knob))
        p.end()


class Slider(QWidget):
    """A thin horizontal slider painted directly. No QSlider style overhead."""

    valueChanged = Signal(float)

    def __init__(self, lo, hi, value, step=0.01, parent=None, palette=None):
        super().__init__(parent)
        self.lo, self.hi = float(lo), float(hi)
        self.step = float(step)
        self._value = self._snap(value)
        self._hover = False
        self._palette = palette or THEMES[DEFAULT_THEME]
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedSize(QSize(170, 22))

    def set_palette(self, palette):
        self._palette = palette
        self.update()

    def _snap(self, value):
        value = max(self.lo, min(self.hi, float(value)))
        if self.step > 0:
            steps = round((value - self.lo) / self.step)
            value = self.lo + steps * self.step
        value = max(self.lo, min(self.hi, value))
        return round(value, 4)

    def value(self):
        return self._value

    def setValue(self, value):
        snapped = self._snap(value)
        if snapped != self._value:
            self._value = snapped
            self.update()

    def _at(self, x):
        track = 9.0
        span = max(1.0, self.width() - track * 2)
        ratio = (x - track) / span
        return self._snap(self.lo + ratio * (self.hi - self.lo))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            value = self._at(event.position().x())
            if value != self._value:
                self._value = value
                self.update()
            self.valueChanged.emit(value)
            event.accept()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if event.buttons() & Qt.MouseButton.LeftButton:
            value = self._at(event.position().x())
            if value != self._value:
                self._value = value
                self.update()
            self.valueChanged.emit(value)
        super().mouseMoveEvent(event)

    def keyPressEvent(self, event):
        big = (self.hi - self.lo) / 10.0
        delta = {
            Qt.Key.Key_Left: -self.step, Qt.Key.Key_Down: -self.step,
            Qt.Key.Key_Right: self.step, Qt.Key.Key_Up: self.step,
            Qt.Key.Key_PageDown: -big, Qt.Key.Key_PageUp: big,
        }.get(event.key())
        if delta is not None:
            value = self._snap(self._value + delta)
            self._value = value
            self.update()
            self.valueChanged.emit(value)
            event.accept()
            return
        super().keyPressEvent(event)

    def enterEvent(self, event):
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pal = self._palette
        h = self.height()
        cy = h / 2.0
        track = 9.0
        x0, x1 = track, self.width() - track
        ratio = (self._value - self.lo) / max(1e-9, self.hi - self.lo)
        xk = x0 + ratio * (x1 - x0)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(pal.color("line"))
        p.drawRoundedRect(QRectF(x0, cy - 2, x1 - x0, 4), 2, 2)
        p.setBrush(pal.color("accent"))
        p.drawRoundedRect(QRectF(x0, cy - 2, max(0.0, xk - x0), 4), 2, 2)
        radius = 7.0 if self._hover else 6.0
        p.setBrush(pal.color("knob"))
        p.drawEllipse(QRectF(xk - radius, cy - radius, radius * 2, radius * 2))
        p.end()


class TouchPreview(QWidget):
    """Live touch-point preview. Repaints only when the point set changes."""

    def __init__(self, parent=None, palette=None):
        super().__init__(parent)
        self._points = ()
        self._x_range = (0, 1)
        self._y_range = (0, 1)
        self._hint = ""
        self._palette = palette or THEMES[DEFAULT_THEME]
        self.setMinimumHeight(170)

    def set_palette(self, palette):
        self._palette = palette
        self.update()

    def set_hint(self, text):
        if text != self._hint:
            self._hint = text
            self.update()

    def set_points(self, points, x_range, y_range):
        key = (tuple(points), x_range, y_range)
        if key == self._points:
            return
        self._points = key
        self._x_range = x_range
        self._y_range = y_range
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pal = self._palette
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        p.setPen(Qt.PenStyle.NoPen)
        # Translucent, not ``field`` at 255: this was the largest opaque block
        # left in the window - probe_opaque_owner.py attributed 14261 of 14808
        # fully covered pixels to it, which is what the user kept seeing as
        # "the box elements are not transparent".
        p.setBrush(pal.alpha("preview_field", pal.preview_field_alpha))
        track = squircle_path(rect, RADIUS_INNER)
        p.drawPath(track)
        p.setPen(QPen(pal.color("line"), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(track)
        points = self._points[0] if self._points else ()
        if not points:
            p.setPen(pal.color("muted"))
            p.setFont(make_font(SIZE_NOTE))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._hint)
            p.end()
            return
        pad = 22.0
        w = max(1.0, self.width() - pad * 2)
        h = max(1.0, self.height() - pad * 2)
        xa, xb = self._x_range
        ya, yb = self._y_range
        for index, (x, y) in enumerate(points):
            cx = pad + (x - xa) / max(1.0, xb - xa) * w
            cy = pad + (y - ya) / max(1.0, yb - ya) * h
            halo = QLinearGradient(cx, cy - 26, cx, cy + 26)
            halo.setColorAt(0.0, pal.alpha("accent", 110))
            halo.setColorAt(1.0, pal.alpha("accent", 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo)
            p.drawEllipse(QRectF(cx - 20, cy - 20, 40, 40))
            p.setBrush(pal.color("accent"))
            p.setPen(QPen(pal.color("dot_ring"), 1.5))
            p.drawEllipse(QRectF(cx - 8, cy - 8, 16, 16))
            p.setPen(pal.color("dot_text"))
            p.setFont(make_font(10, QFont.Weight.DemiBold))
            p.drawText(QRectF(cx - 8, cy - 8, 16, 16),
                       Qt.AlignmentFlag.AlignCenter, str(index + 1))
        p.end()
