import pytest

from flow.comparison import compare, summarise


def _run(*rates, **changes):
    return {
        "config": {
            "direction": "upload",
            "protocol": "TCP",
            "warmup": 0,
            "duration": 5,
            **changes,
        },
        "outcome": "completed",
        "source": "live",
        "summaries": [
            {"direction": "upload", "role": "receiver", "seconds": 5.01, "mbps": r}
            for r in rates
        ],
    }


def test_spread_and_deltas():
    result = compare(_run(10, 20, 30, 40, host="a"), _run(20, 40, host="b"))
    assert result["changes"] == {"host": ("a", "b")}
    row = result["rows"][0]
    assert row["baseline"]["median"] == 25
    assert row["baseline"]["low"] == 10
    assert row["baseline"]["high"] == 40
    assert row["selected"]["count"] == 2
    assert row["delta"] == 5
    assert row["percent"] == 20


def test_missing_zero_and_unmatched_roles():
    assert compare(_run(0), _run(1))["rows"][0]["percent"] is None
    assert compare(_run(0), _run(1))["rows"][0]["delta"] == 1
    assert compare(_run(None, 2), _run(1))["rows"][0]["delta"] is None
    rec = _run(3, 4, 5)
    rec["summaries"][0]["role"] = "sender"
    rec["summaries"][1]["direction"] = "download"
    assert len(summarise(rec)) == 3
    assert sum(r["delta"] is not None for r in compare(_run(1), rec)["rows"]) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"direction": "download"},
        {"direction": "bidir"},
        {"protocol": "UDP"},
        {"duration": 7},
        {"duration": None},
        {"warmup": 1},
    ],
)
def test_incompatible(changes):
    result = compare(_run(5), _run(30, **changes))
    assert result["reasons"]
    assert result["rows"][0]["delta"] is None


def test_real_windows_and_provenance():
    for seconds in (None, 0, 3, 7):
        rec = _run(3)
        rec["summaries"][0]["seconds"] = seconds
        assert compare(_run(4), rec)["rows"][0]["delta"] is None
    for changes in [{"source": "simulated"}, {"outcome": "partial"}, {"outcome": "cancelled"}]:
        assert compare(_run(3), {**_run(2), **changes})["rows"][0]["delta"] is None


def test_history_offline_inspect_compare_replay_and_export(tmp_path, monkeypatch):
    import time
    from pathlib import Path
    from uuid import uuid4

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication, QFileDialog

    from flow.exchange import load
    from flow.history_ui import History
    from flow.storage import Store
    from flow.widgets import theme

    app = QApplication.instance() or QApplication([])

    class Owner:
        store = Store(tmp_path)
        messages = []

        def notice(self, message):
            self.messages.append(message)

    fixture = Path(__file__).parent / "fixtures/v1/tcp-forward.json"
    record = load(fixture)
    record.update(label="<b>inert</b>", source="simulated")
    record["config"]["warmup"] = 0
    Owner.store.save(record)
    record.update(id=str(uuid4()), label="Fixture B")
    Owner.store.save(record)
    page = History(Owner())
    page.setStyleSheet(theme(False))
    page.resize(760, 1260)
    page.show()

    def wait():
        until = time.monotonic() + 4
        while page.job or page.debounce.isActive():
            assert time.monotonic() < until
            app.processEvents()
            time.sleep(0.005)
        for _ in range(5):
            app.processEvents()

    try:
        page.refresh()
        wait()
        assert page.current["label"] == "Fixture B"
        page.pin.click()
        page.table.setCurrentCell(1, 0)
        wait()
        assert page.title.text() == "<b>inert</b>"
        assert "0 Mbps" in page.delta.item(0, 3).text()
        assert not page.reuse.isEnabled()
        page.replay.click()
        assert page.playback.isActive()
        page.replay.click()
        assert not page.playback.isActive()
        dest = tmp_path / "report.json"
        monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_: (str(dest), ""))
        page.export_button.click()
        wait()
        assert "<b>inert</b>" not in dest.read_text()
        assert load(dest)["summaries"]
        page.search.setText("fixture b")
        wait()
        assert page.table.rowCount() == 1
        page.search.setText("no such run")
        wait()
        assert not page.current
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(fixture), ""))
        page.import_button.click()
        wait()
        assert "already" in Owner.messages[-1]
    finally:
        page.close()
        app.processEvents()
