"""gui/genui_charts.py — Native QPainter bar and line chart widgets for GenUI."""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QFont, QPainter, QPen
from PyQt6.QtWidgets import QWidget

from gui.theme import C

_MAX_DRAW_POINTS = 2400
_SERIES_COLORS = ("#00e5ff", "#7cff6b", "#ffb74d", "#ff6b8b", "#b388ff")


class _BaseChartWidget(QWidget):
    def __init__(self, labels: list[str], series: list[dict], title: str = "", parent=None):
        super().__init__(parent)
        self._labels = labels[:200]
        self._series = series[:12]
        self._title = title
        self.setMinimumHeight(180)
        self.setMinimumWidth(260)


class BarChartWidget(_BaseChartWidget):
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor("#040c10"))

        if self._title:
            p.setPen(QColor(C.PRI))
            p.setFont(QFont("Montserrat", 9, QFont.Weight.Bold))
            p.drawText(10, 18, self._title)

        all_vals = [v for s in self._series for v in s.get("values", [])]
        if not all_vals or not self._labels:
            p.setPen(QColor(C.TEXT_DIM))
            p.drawText(10, h // 2, "No chart data")
            return

        mn, mx = min(0.0, min(all_vals)), max(all_vals)
        span = (mx - mn) or 1.0
        pad_l, pad_r, pad_t, pad_b = 30, 14, 28, 24
        cw = max(1, w - pad_l - pad_r)
        ch = max(1, h - pad_t - pad_b)

        n_groups = len(self._labels)
        n_ser = max(1, len(self._series))
        group_w = cw / max(1, n_groups)
        bar_w = max(2.0, (group_w * 0.75) / n_ser)

        drawn = 0
        for gi in range(n_groups):
            for si, ser in enumerate(self._series):
                vals = ser.get("values", [])
                if gi >= len(vals) or drawn >= _MAX_DRAW_POINTS:
                    continue
                drawn += 1
                val = vals[gi]
                bh = int(((val - mn) / span) * ch)
                bx = int(pad_l + gi * group_w + si * bar_w)
                by = int(pad_t + ch - bh)
                p.fillRect(bx, by, max(2, int(bar_w - 1)), max(1, bh), QColor(_SERIES_COLORS[si % len(_SERIES_COLORS)]))


class LineChartWidget(_BaseChartWidget):
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        p.fillRect(0, 0, w, h, QColor("#040c10"))

        if self._title:
            p.setPen(QColor(C.PRI))
            p.setFont(QFont("Montserrat", 9, QFont.Weight.Bold))
            p.drawText(10, 18, self._title)

        all_vals = [v for s in self._series for v in s.get("values", [])]
        if not all_vals or len(all_vals) < 1:
            p.setPen(QColor(C.TEXT_DIM))
            p.drawText(10, h // 2, "No chart data")
            return

        mn, mx = min(all_vals), max(all_vals)
        span = (mx - mn) or 1.0
        pad_l, pad_r, pad_t, pad_b = 30, 14, 28, 24
        cw = max(1, w - pad_l - pad_r)
        ch = max(1, h - pad_t - pad_b)

        drawn = 0
        for si, ser in enumerate(self._series):
            vals = ser.get("values", [])
            if len(vals) < 2:
                continue
            pen = QPen(QColor(_SERIES_COLORS[si % len(_SERIES_COLORS)]), 2)
            p.setPen(pen)
            n = len(vals)
            for i in range(n - 1):
                if drawn >= _MAX_DRAW_POINTS:
                    break
                drawn += 1
                x1 = int(pad_l + (i / max(1, n - 1)) * cw)
                y1 = int(pad_t + ch - ((vals[i] - mn) / span) * ch)
                x2 = int(pad_l + ((i + 1) / max(1, n - 1)) * cw)
                y2 = int(pad_t + ch - ((vals[i + 1] - mn) / span) * ch)
                p.drawLine(x1, y1, x2, y2)
