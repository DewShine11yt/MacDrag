"""Sidebar icons, drawn as geometry rather than font glyphs.

Why geometry
------------
The reference sidebar puts a small line icon to the left of every nav label.
There are two ways to get one: a font glyph, or a path.  A font glyph depends on
a face that has the glyph and on Qt's fallback picking the same one on every
machine - a machine without it renders a box, or worse, a different icon from
the same code point.  A path is the same on every machine by construction.

So every icon here is a small set of strokes on a 16x16 grid, drawn with a round
cap and a round join, at 1.5px.  The grid is what keeps them consistent: an icon
that ignores it reads as a different weight from its neighbours even when the
stroke width matches.

They are drawn in the current text colour, so a nav item's icon follows its
label through hover, selection and the disabled state without any extra wiring.

Run:  python tools/probe_nav_icons.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
for path in (os.path.join(ROOT, "src"), ROOT):
    if path not in sys.path:
        sys.path.insert(0, path)

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication

# The drawing grid.  Icons are authored in this box and scaled to whatever the
# caller asks for, so the stroke stays proportional at any size.
GRID = 16.0
STROKE = 1.5


def _pen(colour, width):
    pen = QPen(colour, width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def _poly(points, close=False):
    path = QPainterPath()
    path.moveTo(*points[0])
    for point in points[1:]:
        path.lineTo(*point)
    if close:
        path.closeSubpath()
    return path


# Every icon is a list of primitives on the 16x16 grid.  "line" takes a list of
# points, "rect" a rounded rect, "circle" a centre and radius, "arc" a rect plus
# start and sweep angles.  Keeping them declarative means one painter handles
# all of them and the stroke settings cannot drift between icons.
ICONS = {
    # A gauge: the overview.  An arc with a needle, which reads as "status at a
    # glance" rather than as a generic circle.
    #
    # Qt measures arc angles counter-clockwise from 3 o'clock, so 200 is just
    # below west and 340 just below east.  Sweeping +140 from 200 runs through
    # 270 - due south - which draws the BOTTOM of the circle.  A gauge is the
    # top, so the sweep is negative: 200 -> 90 -> 340, i.e. -220.  Measured on
    # the rendered sidebar, the positive version put the ink 2.5px below the
    # row's centre line and the icon read as a bowl.
    "gauge": [
        ("arc", (2.0, 4.0, 12.0, 12.0), 200, -220),
        ("line", [(8.0, 10.0), (11.0, 7.0)]),
        ("circle", (8.0, 10.0), 1.1),
    ],
    # A hand with a swipe trail: the gesture page.
    "gesture": [
        ("line", [(2.5, 11.5), (6.0, 8.0), (8.5, 10.5), (13.5, 5.5)]),
        ("line", [(11.0, 5.5), (13.5, 5.5), (13.5, 8.0)]),
    ],
    # Sliders: the advanced page.
    "sliders": [
        ("line", [(3.0, 5.0), (13.0, 5.0)]),
        ("circle", (6.0, 5.0), 1.8),
        ("line", [(3.0, 11.0), (13.0, 11.0)]),
        ("circle", (10.0, 11.0), 1.8),
    ],
    # A terminal prompt: the debug page.
    "terminal": [
        ("rect", (2.0, 3.0, 12.0, 10.0), 2.5),
        ("line", [(5.0, 6.5), (7.5, 8.5), (5.0, 10.5)]),
        ("line", [(9.0, 10.5), (11.5, 10.5)]),
    ],
    # An info circle: the about page.
    "info": [
        ("circle", (8.0, 8.0), 6.0),
        ("line", [(8.0, 7.5), (8.0, 11.0)]),
        ("circle", (8.0, 5.2), 0.6),
    ],
    # A touchpad: the engine / device entry.
    "touchpad": [
        ("rect", (2.0, 4.0, 12.0, 8.0), 2.0),
        ("line", [(2.0, 9.5), (14.0, 9.5)]),
        ("circle", (8.0, 6.8), 0.9),
    ],
    # A panel with a filled left column: the collapse toggle.  The left column
    # is the sidebar itself, so the glyph says which part of the window the
    # button acts on, and the chevron inside it is the direction it will move.
    "sidebar": [
        ("rect", (2.0, 3.0, 12.0, 10.0), 2.5),
        ("line", [(6.0, 3.0), (6.0, 13.0)]),
        ("line", [(9.6, 6.5), (8.0, 8.0), (9.6, 9.5)]),
    ],
    # The same panel with the chevron mirrored, for when the sidebar is already
    # collapsed and the button now expands it.  A toggle whose glyph does not
    # change with its state says nothing about what clicking it will do; and
    # with the arrow still pointing left the collapsed sidebar's only button
    # read as the letter K.
    "sidebar_open": [
        ("rect", (2.0, 3.0, 12.0, 10.0), 2.5),
        ("line", [(6.0, 3.0), (6.0, 13.0)]),
        ("line", [(3.6, 6.5), (5.2, 8.0), (3.6, 9.5)]),
    ],
}


def draw_icon(painter, name, rect, colour, stroke=STROKE):
    """Draw ``name`` into ``rect``, scaled from the 16x16 grid.

    ``rect`` is a square in the caller's coordinates.  The scale is taken from
    the shorter side so a non-square rect never distorts the icon.
    """
    prims = ICONS.get(name)
    if not prims:
        return
    size = min(rect.width(), rect.height())
    if size <= 0:
        return
    scale = size / GRID
    # Centre the grid in the rect, so a rect larger than the icon still centres.
    ox = rect.left() + (rect.width() - size) / 2.0
    oy = rect.top() + (rect.height() - size) / 2.0

    def pt(x, y):
        return QPointF(ox + x * scale, oy + y * scale)

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    # The stroke scales with the icon, so a 20px icon is not a 16px icon with a
    # relatively thinner line.
    painter.setPen(_pen(colour, stroke * scale))
    painter.setBrush(Qt.BrushStyle.NoBrush)

    for prim in prims:
        kind = prim[0]
        if kind == "line":
            painter.drawPath(_poly([(pt(*p).x(), pt(*p).y())
                                    for p in prim[1]]))
        elif kind == "rect":
            x, y, w, h = prim[1]
            radius = prim[2] * scale
            painter.drawRoundedRect(
                QRectF(ox + x * scale, oy + y * scale, w * scale, h * scale),
                radius, radius)
        elif kind == "circle":
            cx, cy = prim[1]
            r = prim[2] * scale
            centre = pt(cx, cy)
            painter.drawEllipse(QRectF(centre.x() - r, centre.y() - r,
                                       r * 2, r * 2))
        elif kind == "arc":
            x, y, w, h = prim[1]
            start, sweep = prim[2], prim[3]
            painter.drawArc(
                QRectF(ox + x * scale, oy + y * scale, w * scale, h * scale),
                int(start * 16), int(sweep * 16))
    painter.restore()


def main():
    app = QApplication(sys.argv[:1])
    from qtui import theme as T

    names = sorted(ICONS)
    cell = 72
    cols = 4
    rows = (len(names) + cols - 1) // cols
    image = QImage(cols * cell, rows * cell + 24,
                   QImage.Format.Format_ARGB32)
    image.fill(QColor(T.DARK.bg))
    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    for index, name in enumerate(names):
        cx = (index % cols) * cell
        cy = (index // cols) * cell
        box = QRectF(cx + 8, cy + 8, cell - 16, cell - 16)
        # The grid, so any icon that ignores it is obvious.
        p.setPen(QPen(QColor(255, 255, 255, 26), 1))
        p.drawRect(box)
        draw_icon(p, name, box, QColor(T.DARK.muted))

    p.setPen(QColor(T.DARK.muted))
    p.drawText(QRectF(0, rows * cell, image.width(), 24),
               Qt.AlignmentFlag.AlignCenter,
               "  ".join(names))
    p.end()

    out = os.path.join(ROOT, "tools", "out", "nav_icons.png")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    image.save(out)
    print("wrote %s" % out)
    print("  %d icons: %s" % (len(names), ", ".join(names)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
