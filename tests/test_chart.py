import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from flow.chart import Timeline
from flow.widgets import theme


@pytest.fixture
def plot():
    app = QApplication.instance() or QApplication([])
    widget = Timeline()
    widget.resize(500, 230)
    widget.show()
    app.processEvents()
    yield widget
    widget.close()
    app.processEvents()


def segment(**kw):
    return {"start": 0, "end": 1, "mbps": 12.5, "direction": "upload", "role": "sender", **kw}


@pytest.mark.parametrize("light", [False, True])
def test_timeline_roles_gaps_and_hover(plot, light):
    plot.setStyleSheet(theme(light))
    plot.set_light(light)
    assert not plot.grab().isNull()
    plot.phase("warm-up", 0)
    plot.point(segment(omitted=True))
    plot.phase("measured", 1)
    plot.point(segment(start=2, end=3, role="receiver", direction="download"))
    plot.sample({"time": 0.5, "rtt_ms": None, "phase": "warm-up"})
    plot.sample({"time": 2, "rtt_ms": 0.75, "phase": "measured"})
    assert "sender   12.5 Mbps" in plot._readout(0.5)
    assert "(omitted)" in plot._readout(0.5)
    assert "Timeout" in plot._readout(0.5)
    assert "No throughput interval" in plot._readout(1.5)
    assert "No nearby probe" in plot._readout(1.5)
    assert "Download · receiver" in plot._readout(2)
    assert "0.75 ms" in plot._readout(2)
    assert "measured" in plot._readout(2)
    image = plot.grab().toImage()
    assert not image.isNull()
    QTest.keyClick(plot, Qt.Key_Right)
    assert "Upload" in plot.accessibleDescription()
    plot.clear()
    assert not (plot.intervals or plot.probes or plot.phases)
    assert not plot._timer.isActive()


def test_sender_line_stays_dashed_on_a_long_run(plot):
    """Each interval is a line of its own, and a short one must carry on the dashes."""
    images = []
    for role in ("sender", "receiver"):
        plot.clear()
        for second in range(300):
            plot.point(segment(start=second, end=second + 1, role=role))
        images.append(plot.grab().toImage())
    assert images[0] != images[1]


def test_sliver_of_an_interval_does_not_set_the_scale(plot, monkeypatch):
    scales = []
    draw = plot._axis
    monkeypatch.setattr(plot, "_axis", lambda *a: (scales.append(a[3:5]), draw(*a)))
    for second in range(10):
        plot.point(segment(start=second, end=second + 1, mbps=50))
    # 128 KB that arrives in a fifth of a millisecond.
    plot.point(segment(start=10, end=10.0002, mbps=5243))
    plot.grab()
    assert ("Mbps", 50) in scales
    assert "5,243 Mbps" in plot._readout(10.0001) or "5243 Mbps" in plot._readout(10.0001)
    # A short last interval still counts if it is a fair sample.
    scales.clear()
    plot.point(segment(start=10.0002, end=10.2, mbps=90))
    plot.grab()
    assert ("Mbps", 90) in scales


def test_bounded_feed_and_invalid_samples(plot):
    plot.point(segment(mbps=float("nan")))
    plot.point(segment(start=1))
    plot.point(segment(role="sum"))
    plot.sample({"time": 1, "rtt_ms": -1})
    plot.sample({"time": 1})
    assert not plot.intervals and not plot.probes
    plot.elapsed(2)
    timer_id = plot._timer.timerId()
    for i in range(plot.intervals.maxlen + 1):
        plot.point(segment(start=i, end=i + 1))
        plot.sample({"time": i, "rtt_ms": None, "status": "below_resolution"})
    assert len(plot.intervals) == plot.intervals.maxlen
    assert len(plot.probes) == plot.probes.maxlen
    assert plot._at(58) == 1
    assert plot._timer.timerId() == timer_id
    assert "Below timer resolution" in plot._readout(2)
    assert "Timeout" not in plot._readout(2)
    assert not plot.grab().isNull()
