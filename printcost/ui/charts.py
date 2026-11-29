import math

from PyQt6.QtCore import Qt, QPointF, QRectF, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QToolTip, QWidget

from printcost.ui.style import MUTED, SOFT, TEXT

GRID = "#e8edf3"
TRACK = "#eef2f7"
HOVER = "#f4f7fb"
LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
CENTER = Qt.AlignmentFlag.AlignCenter
TOP_CENTER = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop


def compact(value):
    a = abs(value)
    if a >= 1_000_000:
        text = f"{value / 1_000_000:.1f}M"
    elif a >= 1000:
        text = f"{value / 1000:.1f}k"
    else:
        text = f"{value:.0f}"
    return text.replace(".0M", "M").replace(".0k", "k")


def axis(vmax):
    if vmax <= 0:
        return 1.0, 1.0
    exp = math.floor(math.log10(vmax / 5))
    for m in (1, 2, 2.5, 5, 10):
        step = m * 10 ** exp
        if vmax / step <= 5.0001:
            return step, step * math.ceil(vmax / step - 1e-9)
    return vmax, vmax


def _font(p, size, bold=False):
    f = p.font()
    f.setPixelSize(size)
    f.setBold(bold)
    p.setFont(f)


class Sparkline(QWidget):
    def __init__(self, color, parent=None):
        super().__init__(parent)
        self._values = []
        self._color = QColor(color)
        self.setFixedSize(96, 34)

    def set_values(self, values):
        self._values = list(values)
        self.update()

    def paintEvent(self, _event):
        vals = self._values
        if len(vals) < 2:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        lo, hi = min(vals), max(vals)
        span = hi - lo
        w, h = self.width() - 6, self.height() - 10
        pts = []
        for i, v in enumerate(vals):
            x = 3 + w * i / (len(vals) - 1)
            y = 5 + (h / 2 if span == 0 else h - (v - lo) / span * h)
            pts.append(QPointF(x, y))
        area = QPainterPath(QPointF(pts[0].x(), self.height() - 2))
        for q in pts:
            area.lineTo(q)
        area.lineTo(pts[-1].x(), self.height() - 2)
        area.closeSubpath()
        fill = QColor(self._color)
        fill.setAlpha(34)
        p.fillPath(area, fill)
        line = QPainterPath(pts[0])
        for q in pts[1:]:
            line.lineTo(q)
        p.setPen(QPen(self._color, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(line)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._color)
        p.drawEllipse(pts[-1], 2.8, 2.8)


class StackedBars(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._bars = []
        self._legend = []
        self._hover = -1
        self.setMouseTracking(True)
        self.setMinimumHeight(260)

    def set_data(self, bars, legend):
        self._bars = bars
        self._legend = legend
        self._hover = -1
        self.update()

    def _plot(self):
        return QRectF(46, 30, max(10, self.width() - 54), max(10, self.height() - 30 - 40))

    def _slot_at(self, x):
        plot = self._plot()
        if not self._bars or x < plot.left() or x > plot.right():
            return -1
        return min(len(self._bars) - 1, int((x - plot.left()) / (plot.width() / len(self._bars))))

    def mouseMoveEvent(self, event):
        i = self._slot_at(event.position().x())
        if i != self._hover:
            self._hover = i
            self.update()
        if i < 0:
            QToolTip.hideText()
            return
        b = self._bars[i]
        lines = [f"<b>{b['title']}</b>", f"Revenue: <b>{b['total']:,.2f}</b>"]
        for name, color, value in b["parts"]:
            if value > 0.004:
                lines.append(f"<span style='color:{color}'>&#9679;</span> {name}: {value:,.2f}")
        QToolTip.showText(event.globalPosition().toPoint(), "<br>".join(lines), self)

    def leaveEvent(self, _event):
        self._hover = -1
        self.update()
        QToolTip.hideText()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        plot = self._plot()
        vmax = max((b["total"] for b in self._bars), default=0.0)
        step, top = axis(vmax)
        ticks = int(round(top / step))
        _font(p, 11)

        x = 2.0
        for name, color in self._legend:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(color))
            p.drawEllipse(QPointF(x + 4, 11), 4, 4)
            p.setPen(QColor(MUTED))
            width = p.fontMetrics().horizontalAdvance(name)
            p.drawText(QRectF(x + 13, 3, width + 4, 16), LEFT, name)
            x += width + 30

        for i in range(ticks + 1):
            y = plot.bottom() - plot.height() * i / ticks
            p.setPen(QPen(QColor(GRID), 1))
            p.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            p.setPen(QColor(MUTED))
            p.drawText(QRectF(0, y - 8, plot.left() - 8, 16), RIGHT, compact(step * i))

        if not self._bars:
            return
        slot = plot.width() / len(self._bars)
        bar_w = min(slot * 0.56, 46)
        for i, b in enumerate(self._bars):
            sx = plot.left() + slot * i
            if i == self._hover:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(HOVER))
                p.drawRoundedRect(QRectF(sx + 2, plot.top(), slot - 4, plot.height() + 36), 6, 6)
            bx = sx + (slot - bar_w) / 2
            height = b["total"] / top * plot.height() if top else 0
            if height < 0.5:
                p.setPen(QPen(QColor("#d5dce6"), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
                p.drawLine(QPointF(bx + 4, plot.bottom() - 1), QPointF(bx + bar_w - 4, plot.bottom() - 1))
            else:
                yt = plot.bottom() - height
                r = min(5.0, height / 2, bar_w / 2)
                path = QPainterPath()
                path.moveTo(bx, plot.bottom())
                path.lineTo(bx, yt + r)
                path.quadTo(bx, yt, bx + r, yt)
                path.lineTo(bx + bar_w - r, yt)
                path.quadTo(bx + bar_w, yt, bx + bar_w, yt + r)
                path.lineTo(bx + bar_w, plot.bottom())
                path.closeSubpath()
                p.save()
                p.setClipPath(path)
                y = plot.bottom()
                for _name, color, value in b["parts"]:
                    if value <= 0:
                        continue
                    seg = value / top * plot.height()
                    p.fillRect(QRectF(bx, y - seg, bar_w, seg), QColor(color))
                    y -= seg
                    p.setPen(QPen(QColor("white"), 1))
                    p.drawLine(QPointF(bx, y), QPointF(bx + bar_w, y))
                p.restore()
            _font(p, 11, i == self._hover)
            p.setPen(QColor(TEXT if i == self._hover else MUTED))
            p.drawText(QRectF(sx, plot.bottom() + 6, slot, 16), TOP_CENTER, b["label"])
            if b.get("sub"):
                _font(p, 10)
                p.setPen(QColor("#94a3b8"))
                p.drawText(QRectF(sx, plot.bottom() + 21, slot, 14), TOP_CENTER, b["sub"])
            _font(p, 11)

        if vmax <= 0:
            p.setPen(QColor(MUTED))
            p.drawText(plot, CENTER, "No sales yet")


class Donut(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._slices = []
        self._title = ""
        self._value = ""
        self.setMinimumSize(190, 190)
        self.setMaximumWidth(230)

    def set_data(self, slices, title, value):
        self._slices = slices
        self._title = title
        self._value = value
        self.update()

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        side = min(self.width(), self.height()) - 10
        rect = QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)
        t = side * 0.17
        ring = rect.adjusted(t / 2, t / 2, -t / 2, -t / 2)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(TRACK), t))
        p.drawEllipse(ring)
        total = sum(v for _n, _c, v in self._slices)
        if total > 0:
            gap = 1.6 if len(self._slices) > 1 else 0.0
            start = 90 * 16
            for _name, color, value in self._slices:
                span = value / total * 360
                p.setPen(QPen(QColor(color), t, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
                p.drawArc(ring, start, -int(max(span - gap, 0.5) * 16))
                start -= int(span * 16)
        _font(p, 11)
        p.setPen(QColor(MUTED))
        p.drawText(QRectF(rect.left(), rect.center().y() - 22, rect.width(), 16), CENTER, self._title)
        _font(p, 19, True)
        p.setPen(QColor(TEXT))
        p.drawText(QRectF(rect.left(), rect.center().y() - 4, rect.width(), 26), CENTER, self._value)


class HBars(QWidget):
    clicked = pyqtSignal(int)

    def __init__(self, label_width=150, row_height=40, selectable=False, parent=None):
        super().__init__(parent)
        self._rows = []
        self._lw = label_width
        self._rh = row_height
        self._selectable = selectable
        self._selected = -1
        self.setMinimumHeight(row_height)
        if selectable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def set_rows(self, rows, selected=-1):
        self._rows = rows
        self._selected = selected
        self.setFixedHeight(max(1, len(rows)) * self._rh + 2)
        self.update()

    def mousePressEvent(self, event):
        i = int(event.position().y() // self._rh)
        if self._selectable and 0 <= i < len(self._rows):
            self._selected = i
            self.update()
            self.clicked.emit(i)

    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        value_w, note_w = 96, 42
        x0 = self._lw
        x1 = self.width() - 6 - value_w - note_w
        for i, row in enumerate(self._rows):
            top = i * self._rh
            if i == self._selected:
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QColor(SOFT))
                p.drawRoundedRect(QRectF(0, top + 2, self.width(), self._rh - 4), 8, 8)
            label = row["label"]
            if row.get("sub"):
                _font(p, 13, True)
                p.setPen(QColor(TEXT))
                p.drawText(QRectF(10, top + 5, self._lw - 16, 18), LEFT, p.fontMetrics().elidedText(
                    label, Qt.TextElideMode.ElideRight, int(self._lw - 16)))
                _font(p, 11)
                p.setPen(QColor(MUTED))
                p.drawText(QRectF(10, top + 23, self._lw - 16, 15), LEFT, p.fontMetrics().elidedText(
                    row["sub"], Qt.TextElideMode.ElideRight, int(self._lw - 16)))
            else:
                _font(p, 13)
                p.setPen(QColor(TEXT))
                p.drawText(QRectF(10, top, self._lw - 16, self._rh), LEFT, label)

            track = QRectF(x0, top + self._rh / 2 - 5, max(10.0, x1 - x0), 10)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(TRACK))
            p.drawRoundedRect(track, 5, 5)
            clip = QPainterPath()
            clip.addRoundedRect(track, 5, 5)
            p.save()
            p.setClipPath(clip)
            x = track.left()
            for frac, color in row.get("segments", []):
                w = max(0.0, min(1.0, frac)) * track.width()
                p.fillRect(QRectF(x, track.top(), w, track.height()), QColor(color))
                x += w
            p.restore()

            _font(p, 13, True)
            p.setPen(QColor(row.get("value_color") or TEXT))
            p.drawText(QRectF(x1 + 8, top, value_w, self._rh), RIGHT, row["value"])
            if row.get("note"):
                _font(p, 11)
                p.setPen(QColor(MUTED))
                p.drawText(QRectF(self.width() - 6 - note_w, top, note_w, self._rh), RIGHT, row["note"])