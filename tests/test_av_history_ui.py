"""No app entry point. Review saved files and in-memory results in offscreen Qt."""

import json
import os
import threading
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6")
import shiboken6
from PySide6.QtCore import Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from flow.av_history_ui import open_evidence
from flow.history_ui import History
from flow.storage import Store
from tests.test_av_history import EXAMPLE, live_shape, sample
from tests.test_ui import wait_for


def idle(av):
    wait_for(QApplication.instance(), lambda: not av.busy)
    QApplication.processEvents()


@pytest.fixture
def history(tmp_path):
    app = QApplication.instance() or QApplication([])
    view = History(SimpleNamespace(store=Store(tmp_path), notice=Mock(), reuse=Mock()))
    view.tabs.setCurrentIndex(1)
    view.show()
    app.processEvents()
    idle(view.av)
    yield view
    idle(view.av)
    view.close()
    shiboken6.delete(view)


def choose(monkeypatch, av, *paths):
    monkeypatch.setattr(QFileDialog, "getOpenFileNames", lambda *_: (list(map(str, paths)), ""))
    av.open.click()
    idle(av)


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
    idle(av)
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
    idle(av)
    assert history.store.read_av(av.current.key) == other.read_bytes()
    saved = tmp_path / "export.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(saved), ""))
    av.export.click()
    idle(av)
    assert saved.read_bytes() == other.read_bytes()
    assert not history.store.list_runs() and not history.owner.reuse.called


def test_kept_time_is_local_and_distinct_from_recorded_utc_start(history, monkeypatch):
    av = history.av
    kept = "2026-12-02T12:00:00+00:00"
    monkeypatch.setattr("flow.storage.utc", lambda: kept)
    record = live_shape(sample())
    raw = json.dumps(record).encode()
    key = history.store.save_av(raw)
    av.refresh()
    idle(av)
    local = datetime.fromisoformat(kept).astimezone().isoformat(" ", "seconds")
    assert local in av.listing.item(0, 0).text().replace("\n", " ")
    assert "Local times show when kept" in av.notice.text()
    assert av.listing.item(0, 1).text() == "Live as recorded"
    fields = {
        av.details.item(i, 0).text(): av.details.item(i, 1).text()
        for i in range(av.details.rowCount())
    }
    assert fields["Start (UTC)"] == record["measurement"]["started_utc"]
    assert history.store.read_av(key) == raw


def test_sequential_open_and_keep_finished_av(history, tmp_path, monkeypatch):
    av = history.av
    other = tmp_path / "reverse.json"
    other.write_text(json.dumps(sample(reverse=True)))
    choose(monkeypatch, av, EXAMPLE)
    assert av.details.isColumnHidden(2)
    choose(monkeypatch, av, other)
    assert "withheld" in av.summary.text() and "direction" in av.summary.text()
    av.clear.click()
    kept, failed = Mock(), Mock()
    history.keep_av(sample("missing"), kept, failed)
    idle(av)
    kept.assert_called_once_with()
    failed.assert_not_called()
    assert av.current.result["outcome"] == "inconclusive"
    assert not av.keep.isEnabled()
    assert history.store.list_av()[1] == 1
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.No)
    av.remove.click()
    assert history.store.list_av()[1] == 1
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.Yes)
    av.remove.click()
    idle(av)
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
    monkeypatch.setattr(history.store, "av_page", Mock(side_effect=ValueError("busy")))
    choose(monkeypatch, av, EXAMPLE, other)
    assert "busy" in av.notice.text() and old not in av.keys
    av.remove.click()
    idle(av)
    assert av.current.key == av.baseline.key and av.current.name == EXAMPLE.name


def test_same_name_files_have_stable_numbers_through_swap(history, tmp_path, monkeypatch):
    av = history.av
    for folder in ("first", "second"):
        path = tmp_path / folder / "simulated-av.json"
        path.parent.mkdir()
        path.write_bytes(EXAMPLE.read_bytes())
        choose(monkeypatch, av, path)
    assert av.listing.item(0, 0).text() == "File 2\nsimulated-av.json"
    assert av.listing.item(1, 0).text() == "File 1\nsimulated-av.json"
    assert "Baseline · File 1" in av.baseline_name.text()
    assert "Selected · File 2" in av.baseline_name.text()
    av.pin.click()
    assert "Baseline · File 2" in av.baseline_name.text()
    assert "Selected · File 1" in av.baseline_name.text()
    assert str(tmp_path) not in av.baseline_name.text()


def test_swap_across_pages_uses_saved_id_even_after_new_insert(history):
    av = history.av
    data = EXAMPLE.read_bytes()
    for _ in range(26):
        history.store.save_av(data)
    av.refresh()
    idle(av)
    av.pin.click()
    av.next.click()
    idle(av)
    assert av.page == 1 and av.current.key == 1 and av.baseline.key == 26
    history.store.save_av(data)
    for page, selected, baseline in ((0, 26, 1), (1, 1, 26)):
        av.pin.click()
        idle(av)
        assert (av.page, av.current.key, av.baseline.key) == (page, selected, baseline)
        assert av.keys[av.listing.currentRow()] == selected
        assert not av.details.isColumnHidden(2) and "Identical" in av.summary.text()


def test_damaged_rows_are_isolated_and_removal_requires_confirmation(history, monkeypatch):
    av, store = history.av, history.store
    data = EXAMPLE.read_bytes()
    good, bad_index, bad_body = [store.save_av(data) for _ in range(3)]
    with store.db(write=True) as db:
        db.execute("UPDATE av_results SET summary='{}' WHERE id=?", (bad_index,))
        db.execute("UPDATE av_results SET body=? WHERE id=?", (b"{", bad_body))
    av.refresh()
    idle(av)
    assert av.keys == [bad_body, bad_index, good]
    assert f"#{bad_body}" in av.notice.text() and av.current is None
    assert av.remove.isEnabled() and not av.export.isEnabled() and not av.pin.isEnabled()
    ask = Mock(side_effect=[QMessageBox.No, QMessageBox.Yes])
    monkeypatch.setattr(QMessageBox, "question", ask)
    av.remove.click()
    assert f"#{bad_body}" in ask.call_args.args[2]
    assert store.list_av()[1] == 3
    av.remove.click()
    idle(av)
    assert av.keys == [bad_index, good]
    assert "Damaged summary" in av.notice.text() and av.current.data == data
    assert av.export.isEnabled()
    av.listing.setCurrentCell(1, 0)
    assert av.current.key == good and av.current.data == data
    assert "Damaged" not in av.notice.text()


def test_locked_archive_keeps_events_moving_and_queues_finished_result(history, monkeypatch):
    av, store = history.av, history.store
    choose(monkeypatch, av, EXAMPLE)
    started, stop = threading.Event(), threading.Event()
    original = store.save_av
    main = threading.get_ident()
    calls = []

    def delayed(data):
        calls.append(threading.get_ident())
        started.set()
        return original(data)

    monkeypatch.setattr(store, "save_av", delayed)
    kept, failed = Mock(), Mock()
    with store.db(write=True):
        av.keep.click()
        wait_for(QApplication.instance(), started.is_set)
        assert av.busy and not av.keep.isEnabled()
        history.keep_av(sample("missing"), kept, failed)
        QTimer.singleShot(0, stop.set)
        wait_for(QApplication.instance(), stop.is_set)
        assert av.busy and not kept.called and not failed.called
    idle(av)
    assert len(calls) == 2 and main not in calls
    assert store.read_av(1) == EXAMPLE.read_bytes()
    assert av.current.key == 2 and av.current.result["outcome"] == "inconclusive"
    kept.assert_called_once_with()
    failed.assert_not_called()


def test_write_failure_preserves_comparison_and_reports_finished_save(history, monkeypatch):
    av, store = history.av, history.store
    choose(monkeypatch, av, EXAMPLE, EXAMPLE)
    before = (av.current, av.baseline, av.summary.text())
    monkeypatch.setattr(store, "save_av", Mock(side_effect=ValueError("Locked")))
    av.keep.click()
    idle(av)
    assert av.keep.isEnabled() and "Locked" in av.notice.text()
    kept, failed = Mock(), Mock()
    history.keep_av(sample(), kept, failed)
    idle(av)
    failed.assert_called_once_with("Locked")
    kept.assert_not_called()
    assert before == (av.current, av.baseline, av.summary.text())
    assert store.list_av()[1] == 0
