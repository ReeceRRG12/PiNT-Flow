"""Shared elapsed-time view of measured iPerf3 intervals and independent probes."""

import math
from collections import defaultdict, deque
from html import escape

from PySide6.QtCore import QLineF, QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import QToolTip, QWidget

_MAX_POINTS = 4096
_SERIES = {
    "upload": ("#69BCFF", "#075DC0"),
    "download": ("#56DFC6", "#007660"),
    "rtt": ("#FFC472", "#A45400"),
    "timeout": ("#FF979B", "#B92545"),
    "text": ("#C0CDE0", "#425973"),
    "grid": ("#39516C", "#CBD7E5"),
}


def _valid(n):
    return type(n) in (float, int) and 0 <= n <= 1e15 and math.isfinite(n)


def _ceiling(values):
    peak = max(values, default=0)
    step = 10 ** math.floor(math.log10(max(peak, 0.001)))
    return max(step, math.ceil(peak / step) * step) if peak else 1


class Timeline(QWidget):
    """Feed from UI slots. The bounded plot is independent of the saved record."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(440, 230)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.setAccessibleName("Throughput and round-trip time by elapsed second")
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.update)
        self._light = None
        self.clear()

    def set_light(self, light: bool):
        self._light = light
        self.update()

    def clear(self):
        self._timer.stop()
        self.setAccessibleDescription("Use the left and right arrows to inspect measurements.")
        self.intervals = deque(maxlen=_MAX_POINTS)
        self.probes = deque(maxlen=_MAX_POINTS)
        self.phases = deque(maxlen=512)
        self._first = self._last = 0.0
        self._cursor = None
        self.update()

    def elapsed(self, seconds: float):
        if _valid(seconds):
            self._last = max(self._last, seconds)
            if not self._timer.isActive():
                self._timer.start(200)

    def _append(self, items, item, time_key):
        if len(items) == items.maxlen:
            self._first = max(self._first, items[0][time_key])
        items.append(item.copy())
        self.elapsed(item[time_key])

    def point(self, interval: dict):
        if (
            interval.get("direction") in ("upload", "download")
            and interval.get("role") in ("sender", "receiver")
            and all(_valid(interval.get(k)) for k in ("start", "end", "mbps"))
            and isinstance(interval.get("omitted", False), bool)
            and interval["end"] > interval["start"]
        ):
            self._append(self.intervals, interval, "end")

    def sample(self, probe: dict):
        if (
            _valid(probe.get("time"))
            and "rtt_ms" in probe
            and (probe["rtt_ms"] is None or _valid(probe["rtt_ms"]))
        ):
            self._append(self.probes, probe, "time")

    def phase(self, name: str, at: float):
        if _valid(at) and isinstance(name, str) and name:
            self.phases.append((at, name))
            self.elapsed(at)

    def _x(self, at):
        return 58 + (at - self._first) * (self.width() - 78) / self._span

    @property
    def _span(self):
        return max(1.0, self._last - self._first)

    def _at(self, x):
        return self._first + (x - 58) * self._span / (self.width() - 78)

    def _phase_at(self, at):
        return next((name for start, name in reversed(self.phases) if start <= at), "")

    def _readout(self, at):
        values = [f"{at:.2f} s   {self._phase_at(at)}".strip()]
        for item in self.intervals:
            if item["start"] <= at < item["end"] or at == item["end"] == self._last:
                suffix = " (omitted)" if item.get("omitted") else ""
                values.append(
                    f"{item['direction'].title()} · {item['role']}   {item['mbps']:.4g} Mbps"
                    f"   {item['start']:.2f} to {item['end']:.2f} s{suffix}"
                )
        if len(values) == 1:
            values.append("No throughput interval")
        if self.probes:
            nearest = min(self.probes, key=lambda v: abs(v["time"] - at))
            if abs(self._x(nearest["time"]) - self._x(at)) <= 8:
                value = nearest["rtt_ms"]
                text = (
                    f"{value:.4g} ms"
                    if value is not None
                    else {
                        "timeout": "Timeout",
                        "error": "Probe error",
                        "below_resolution": "Below timer resolution",
                    }.get(nearest.get("status", "timeout"), "Unavailable")
                )
                values.append(f"RTT   {text} at {nearest['time']:.2f} s")
            else:
                values.append("No nearby probe")
        return "\n".join(values)

    def _inspect(self, x, y):
        self._cursor = x
        text = self._readout(self._at(x))
        self.setAccessibleDescription(text)
        QToolTip.showText(
            self.mapToGlobal(QPoint(x, y)), "<pre>" + escape(text) + "</pre>", self
        )
        self.update()

    def mouseMoveEvent(self, event):
        pos = event.position().toPoint()
        if 58 <= pos.x() <= self.width() - 20 and 26 <= pos.y() <= self.height() - 20:
            self._inspect(pos.x(), pos.y())
        else:
            self._hide_cursor()

    def keyPressEvent(self, event):
        if event.key() in (Qt.Key_Left, Qt.Key_Right):
            step = 1 if event.key() == Qt.Key_Right else -1
            pos = (self._cursor or 58) + step
            self._inspect(min(max(58, pos), self.width() - 20), 48)
        else:
            super().keyPressEvent(event)

    def _hide_cursor(self):
        if self._cursor is not None:
            self._cursor = None
            QToolTip.hideText()
            self.update()

    def leaveEvent(self, event):
        self._hide_cursor()
        super().leaveEvent(event)

    def focusOutEvent(self, event):
        self._hide_cursor()
        super().focusOutEvent(event)

    def paintEvent(self, event):
        light = self._light
        if light is None:
            light = self.palette().windowText().color().lightness() < 128
        colors = {name: QColor(pair[int(light)]) for name, pair in _SERIES.items()}
        painter = QPainter(self)
        try:
            font = self.font()
            font.setPixelSize(12)
            painter.setFont(font)
            painter.setRenderHint(QPainter.Antialiasing)
            self._legend(painter, colors)
            self._plot(painter, colors)
            if self.hasFocus():
                painter.setPen(QPen(colors["upload"], 1))
                painter.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 6, 6)
        finally:
            painter.end()

    def _legend(self, p, colors):
        keys = [
            ("upload", "Upload"),
            ("download", "Download"),
            ("rtt", "RTT"),
            ("timeout", "Timeout"),
            ("text", "Receiver"),
            ("text", "Sender"),
        ]
        widths = [p.fontMetrics().horizontalAdvance(title) + 23 for _, title in keys]
        gap = max(3, min(24, (self.width() - 12 - sum(widths)) // (len(keys) - 1)))
        x = 6
        for (series, title), width in zip(keys, widths):
            p.setPen(QPen(colors[series], 2))
            if series == "rtt":
                p.drawEllipse(QPointF(x + 8, 12), 2.5, 2.5)
            elif series == "timeout":
                self._cross(p, x + 8, 12)
            else:
                if title == "Sender":
                    p.setPen(QPen(colors[series], 2, Qt.DashLine))
                p.drawLine(x, 12, x + 17, 12)
            p.setPen(colors["text"])
            p.drawText(x + 23, 16, title)
            x += width + gap

    @staticmethod
    def _cross(p, x, y):
        p.drawLine(QLineF(x - 3, y - 3, x + 3, y + 3))
        p.drawLine(QLineF(x - 3, y + 3, x + 3, y - 3))

    def _bands(self, p, colors, bottom):
        phases = list(self.phases)
        for (start, title), (end, _) in zip(phases, phases[1:] + [(self._last, "")]):
            left = self._x(max(start, self._first))
            width = self._x(end) - left
            if width <= 0:
                continue
            name = title.lower()
            key = (
                "download"
                if "recov" in name
                else "rtt"
                if "warm" in name
                else "text"
                if name in ("idle", "cooldown")
                else "upload"
            )
            band = QColor(colors[key])
            band.setAlpha(28)
            p.fillRect(QRectF(left, 26, width, bottom - 26), band)
            p.setPen(colors[key])
            if p.fontMetrics().horizontalAdvance(title) + 8 <= width:
                p.drawText(QRectF(left, 26, width, 20), Qt.AlignCenter, title.capitalize())

    @staticmethod
    def _axis(p, colors, area, unit, peak, empty):
        p.setPen(colors["grid"])
        for y in (
            [area.top(), area.bottom()]
            if empty
            else [area.top(), area.center().y(), area.bottom()]
        ):
            p.drawLine(QLineF(area.left(), y, area.right(), y))
        p.setPen(colors["text"])
        if empty:
            p.drawText(
                QRectF(0, area.center().y() - 8, 51, 16), Qt.AlignRight | Qt.AlignVCenter, unit
            )
            p.drawText(area, Qt.AlignCenter, empty)
            return
        for y, text in [
            (area.top(), f"{peak:g}"),
            (area.center().y(), unit),
            (area.bottom(), "0"),
        ]:
            p.drawText(QRectF(0, y - 8, 51, 16), Qt.AlignRight | Qt.AlignVCenter, text)

    def _plot(self, p, colors):
        bottom = self.height() - 26
        divider = round(0.62 * self.height())
        rate = QRectF(58, 48, self.width() - 78, divider - 58)
        latency = QRectF(58, divider + 10, rate.width(), bottom - divider - 10)
        self._bands(p, colors, bottom)
        samples = [v for v in self.intervals if v["end"] > self._first]
        probes = [v for v in self.probes if v["time"] >= self._first]
        visible_probes = [
            v
            for v in probes
            if v["rtt_ms"] is not None or v.get("status", "timeout") == "timeout"
        ]
        ticks = min(8, max(3, int(rate.width() / 95)))
        for i in range(ticks + 1):
            at = self._first + self._span * i / ticks
            x = self._x(at)
            p.setPen(colors["grid"])
            if samples:
                p.drawLine(QLineF(x, rate.top(), x, rate.bottom()))
            if visible_probes:
                p.drawLine(QLineF(x, latency.top(), x, bottom))
            if not self._last:
                continue
            p.setPen(colors["text"])
            text = f"{at:.2f}".rstrip("0").rstrip(".") + " s"
            tx = min(x, self.width() - p.fontMetrics().horizontalAdvance(text) / 2) - 40
            p.drawText(QRectF(tx, bottom + 4, 80, 20), Qt.AlignCenter, text)

        # iPerf3 can end on a sliver of an interval. Its rate means little, so leave it out of
        # the scale.
        longest = max((v["end"] - v["start"] for v in samples), default=0)
        mbps = _ceiling(v["mbps"] for v in samples if v["end"] - v["start"] >= longest / 10)
        rtt = _ceiling(v["rtt_ms"] for v in probes if v["rtt_ms"] is not None)
        self._axis(p, colors, rate, "Mbps", mbps, "" if samples else "No throughput intervals")
        self._axis(
            p,
            colors,
            latency,
            "ms",
            rtt,
            ""
            if visible_probes
            else "No numeric latency or timeout samples"
            if probes
            else "No latency samples",
        )

        # Each segment covers only its observed time window. No interpolation over gaps.
        groups = defaultdict(list)
        for item in samples:
            start = self._x(max(self._first, item["start"]))
            end = self._x(item["end"])
            y = rate.bottom() - rate.height() * min(1, item["mbps"] / mbps)
            groups[item["direction"], item["role"], item.get("omitted", False)].append(
                QLineF(start, y, end, y)
            )
        for (direction, role, omitted), segments in groups.items():
            p.setOpacity(0.6 if omitted else 1)
            pen = QPen(colors[direction], 2.5, Qt.SolidLine, Qt.FlatCap)
            if role != "sender":
                p.setPen(pen)
                p.drawLines(segments)
                continue
            pen.setStyle(Qt.DashLine)
            for segment in segments:
                # Every line starts its own dashes, so a short one would look solid.
                pen.setDashOffset(segment.x1() / pen.widthF())
                p.setPen(pen)
                p.drawLine(segment)
        p.setOpacity(1)
        p.setPen(QPen(colors["rtt"], 1.8))
        for item in visible_probes:
            x = self._x(item["time"])
            if item["rtt_ms"] is None:
                p.setPen(QPen(colors["timeout"], 2))
                self._cross(p, x, latency.center().y())
                p.setPen(QPen(colors["rtt"], 1.8))
            else:
                y = latency.bottom() - latency.height() * item["rtt_ms"] / rtt
                p.drawEllipse(QPointF(x, y), 2.4, 2.4)
        if self._cursor is not None:
            p.setPen(QPen(colors["text"], 1, Qt.DotLine))
            p.drawLine(self._cursor, 26, self._cursor, bottom)
