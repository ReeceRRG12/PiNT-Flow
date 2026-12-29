"""No app entry point. Review saved files and in-memory results in offscreen Qt."""

import json
import os
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from flow.av_history_ui import open_evidence
from flow.history_ui import History
from flow.storage import Store
from tests.test_av_history import EXAMPLE, sample


@pytest.fixture
def history(tmp_path):
    app = QApplication.instance() or QApplication([])
    view = History(SimpleNamespace(store=Store(tmp_path), notice=Mock(), reuse=Mock()))
    view.tabs.setCurrentIndex(1)
    view.show()
    app.processEvents()
    yield view
    view.close()
    shiboken6.delete(view)


def choose(monkeypatch, av, *paths):
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *_: (list(map(str, paths)), ""))
    av.open.click()
    QApplication.processEvents()


def test_pair_is_temporary_and_failed_open_keeps_both_columns(history, tmp_path, monkeypatch):
    av = history.av
    other = tmp_path / "copy.json"
    other.write_bytes(EXAMPLE.read_bytes() + b"   \n")
    choose(monkeypatch, av, EXAMPLE, other)
    assert "Identical" in av.summary.text() and av.current.name == other.name
    assert av.baseline.name == EXAMPLE.name
    assert av.details.columnCount() == 4 and not av.details.isColumnHidden(3)
    assert not history.store.list_av()[1]
    av.pin.click()
    assert av.baseline.name == other.name and av.current.name == EXAMPLE.name
    av.keep.click()
    assert history.store.list_av()[1] == 1 and av.current.key > 0
    before = (av.current, av.baseline, av.summary.text(), history.store.path.read_bytes())
    broken = tmp_path / "damaged.json"
    broken.write_text('{"schema":')
    choose(monkeypatch, av, EXAMPLE, broken)
    assert "Nothing opened" in av.notice.text()
    assert before == (
        av.current,
        av.baseline,
        av.summary.text(),
        history.store.path.read_bytes(),
    )
    av.listing.setFocus()
    QTest.keyClick(av.listing, Qt.Key_Up)
    assert av.current.name == other.name
    av.keep.click()
    assert history.store.read_av(av.current.key) == other.read_bytes()
    saved = tmp_path / "export.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(saved), ""))
    av.export.click()
    assert saved.read_bytes() == other.read_bytes()
    assert not history.store.list_runs() and not history.owner.reuse.called


def test_sequential_open_and_keep_finished_av(history, tmp_path, monkeypatch):
    av = history.av
    other = tmp_path / "reverse.json"
    other.write_text(json.dumps(sample(reverse=True)))
    choose(monkeypatch, av, EXAMPLE)
    assert av.details.isColumnHidden(2)
    choose(monkeypatch, av, other)
    assert "withheld" in av.summary.text() and "direction" in av.summary.text()
    av.clear.click()
    history.keep_av(sample("missing"))
    assert av.current.result["outcome"] == "inconclusive"
    assert not av.keep.isEnabled()
    assert history.store.list_av()[1] == 1
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.No)
    av.remove.click()
    assert history.store.list_av()[1] == 1
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
    av.remove.click()
    assert history.store.list_av()[1] == 0 and other.exists()


def test_non_regular_input_is_refused(tmp_path):
    with pytest.raises(ValueError, match="regular"):
        open_evidence(tmp_path, -1)


def test_temporary_pair_survives_archive_listing_failure(history, tmp_path, monkeypatch):
    av = history.av
    choose(monkeypatch, av, EXAMPLE)
    old = av.current.key
    other = tmp_path / "second.json"
    other.write_bytes(EXAMPLE.read_bytes())
    monkeypatch.setattr(history.store, "list_av", Mock(side_effect=ValueError("busy")))
    choose(monkeypatch, av, EXAMPLE, other)
    assert "busy" in av.notice.text() and old not in av.keys
    av.remove.click()
    assert av.current.key == av.baseline.key and av.current.name == EXAMPLE.name
