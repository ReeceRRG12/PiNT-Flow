import os
import socket
import sqlite3
import threading
from dataclasses import replace
from datetime import UTC, timedelta, timezone

import pytest

from flow.comparison import compare
from flow.engine import Engine, discover
from flow.model import Plan, new_run, utc
from flow.profiles import DEFAULTS
from flow.runner import run
from flow.server import Server
from flow.storage import Store, home, local_time


def record():
    r = new_run(Plan(), Engine("", "fixture", frozenset()))
    r.update(
        source="simulated",
        ended=utc(),
        elapsed=0,
        raw=[{"format": "json", "text": "{}", "truncated": False}],
    )
    return r


def test_private_restart_duplicate_quota(tmp_path):
    store = Store(tmp_path)
    if os.name != "nt":
        assert not store.path.stat().st_mode & 0o077
    store.retention(1)
    first, second = record(), record()
    store.save(first)
    store.save(second)
    with pytest.raises(ValueError, match="already"):
        store.save(first)
    other = Store(tmp_path)
    assert not other.read(first["id"])["raw"] and other.read(second["id"]) == second
    assert store.endpoint == other.endpoint
    store.retention(0)
    assert not other.read(second["id"])["raw"]
    store.LIMIT = 1
    with pytest.raises(ValueError, match="limit"):
        store.save(record())
    assert len(other.list_runs()) == 2


def test_interrupted_write(tmp_path, monkeypatch):
    store = Store(tmp_path)

    def crash(db):
        raise RuntimeError("interrupted")

    monkeypatch.setattr(store, "_prune", crash)
    with pytest.raises(RuntimeError):
        store.save(record())
    assert not Store(tmp_path).list_runs()


def test_overlapping_save_waits_instead_of_losing_the_run(tmp_path):
    store, r = Store(tmp_path), record()
    for operation in (lambda: store.save(r), lambda: Store(tmp_path)):
        other = sqlite3.connect(store.path, check_same_thread=False)
        try:
            other.execute("BEGIN IMMEDIATE")
            other.execute("UPDATE meta SET value='9' WHERE name='retain'")
            # The other writer still holds the lock when this one starts.
            finish = threading.Timer(0.2, other.commit)
            finish.start()
            operation()
            finish.join()
        finally:
            other.close()
    assert store.read(r["id"]) == r and store.retention() == 9


def test_migration(tmp_path):
    store = Store(tmp_path)
    r = record()
    store.save(r)
    with store.db() as db:
        db.execute("ALTER TABLE runs DROP COLUMN summary")
        db.execute("DROP TABLE profiles")
        db.execute("PRAGMA user_version=1")
    upgraded = Store(tmp_path)
    assert upgraded.list_runs()[0]["id"] == r["id"]
    with store.db() as db:
        db.execute("PRAGMA user_version=100")
    with pytest.raises(ValueError, match="newer"):
        Store(tmp_path)


def test_search_looks_at_values_and_not_field_names(tmp_path):
    store = Store(tmp_path)
    labels = ("Port 12", 'Say "hi" to it', r"C:\Users\Lab", "Straße")
    for label in labels:
        store.save({**record(), "label": label})

    def found(query):
        return [r["label"] for r in reversed(store.list_runs(query))]

    for query in ("port", "PORT 12", "t 1"):
        assert found(query) == ["Port 12"]
    for query in ('say "HI" to', 'y "h', '"'):
        assert found(query) == [labels[1]]
    for query in (r"c:\users\lab", "\\", r"\Lab"):
        assert found(query) == [labels[2]]
    assert found("strasse") == ["Straße"]
    for query in ("payload", "null", "false", '","', "{"):
        assert not found(query)
    # Settings are searchable by value.
    assert found("5201") == found("") == list(labels)


def test_search_finds_the_time_that_history_shows(tmp_path):
    store = Store(tmp_path)
    for started in ("2026-07-01T23:30:00+00:00", "2026-07-02T11:59:00+00:00"):
        store.save({**record(), "started": started})
    late, early = store.list_runs()
    shown = local_time(early)
    assert shown[10] == " "  # Results have a T here, and their times are in UTC.
    for query in (shown, shown[:16], shown[5:]):
        assert store.list_runs(query) == [early]
    # A time from a result file or an export still works.
    assert store.list_runs("07-02t11") == [late]


def test_local_offsets_distinguish_repeated_hours_and_keep_unknown_times():
    # Same local wall clock on the two sides of the UK autumn clock change.
    first = {"started": "2026-10-25T00:30:00Z"}
    second = {"started": "2026-10-25T01:30:00+00:00"}
    assert local_time(first, zone=timezone(timedelta(hours=1))) == "2026-10-25 01:30:00+01:00"
    assert local_time(second, zone=UTC) == "2026-10-25 01:30:00+00:00"
    west = timezone(-timedelta(hours=3, minutes=30))
    assert local_time(first, zone=west, sep="\n") == "2026-10-24\n21:00:00-03:30"
    for value in (None, "", "bad date", "2026-10-25T01:30:00"):
        assert local_time({"started": value}) == "Unknown time"


def test_details_can_be_added_to_a_saved_run(tmp_path):
    store = Store(tmp_path)
    r = record()
    assert r["raw"]
    store.save(r)
    store.annotate(r["id"], beacon_code="LAB-1", notes="Bench")
    assert store.read(r["id"]) == {**r, "beacon_code": "LAB-1", "notes": "Bench"}
    assert [x["id"] for x in store.list_runs("lab-1")] == [r["id"]]
    with pytest.raises(ValueError):
        store.annotate(r["id"], notes=5)
    assert store.read(r["id"])["notes"] == "Bench"
    # The run may have been removed in the meantime.
    store.delete(r["id"])
    store.annotate(r["id"], notes="Late")
    assert not store.list_runs()


def test_annotation_respects_history_quota(tmp_path):
    store = Store(tmp_path)
    store.save(record())
    r = record()
    store.save(r)
    before = store.list_runs()
    with store.db() as db:
        used = sum(
            len(text.encode())
            for row in db.execute("SELECT body,summary FROM runs")
            for text in row
        )
    # The notes and code grow in both the record and its searchable summary.
    details = dict(notes="Café", beacon_code="LAB-1")
    exact = used + 2 * sum(len(value.encode()) for value in details.values())
    store.LIMIT = exact - 1
    with pytest.raises(ValueError, match="History limit"):
        store.annotate(r["id"], **details)
    assert store.read(r["id"]) == r
    assert store.list_runs() == before

    # Retrying at the exact limit replaces the old entry and preserves its raw capture.
    store.LIMIT = exact
    store.annotate(r["id"], **details)
    assert store.read(r["id"]) == {**r, **details}
    assert store.list_runs() == [{**before[0], **details}, before[1]]


def test_home_folder(monkeypatch, tmp_path):
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    usual = tmp_path / ".network-measurements"
    monkeypatch.delenv("FLOW_HOME", raising=False)
    assert home() == usual
    # Empty means unset, not the folder that Flow happened to start in.
    monkeypatch.setenv("FLOW_HOME", "")
    assert home() == usual
    monkeypatch.setenv("FLOW_HOME", "~/lab results")
    assert home() == tmp_path / "lab results"


def test_profiles(tmp_path):
    store = Store(tmp_path)
    for name, p in DEFAULTS.items():
        store.save_profile(name, p)
    p = store.profiles()["Quick Test"]
    old = store.save_profile("My profile", p)
    changed = store.save_profile("My profile", replace(p, duration=2))
    assert old != changed and Store(tmp_path).profiles()["My profile"].duration == 2


def test_real_pair(tmp_path, live_io):
    from flow.exchange import export, load

    path = os.getenv("FLOW_TEST_ENGINE")
    if not path:
        pytest.skip("Set FLOW_TEST_ENGINE")
    e = discover(path)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    server = Server(e, port=port, mode="timed", seconds=30)
    store = Store(tmp_path)
    store.save_profile("Test", Plan(port=port, rate=3, duration=2, probe="127.0.0.1", warmup=1))
    ids = []
    try:
        server.start()
        for _ in range(2):
            r = run(store.profiles()["Test"], e, threading.Event(), endpoint_id=store.endpoint)
            assert r["outcome"] == "completed", r["warnings"]
            ids.append(store.save(r))
    finally:
        server.stop()
    a, b = [Store(tmp_path).read(uid) for uid in ids]
    assert a["intervals"][0]["start_utc"]
    assert a["profile_revision"] == b["profile_revision"]
    result = compare(a, b)
    assert result["reasons"] == []
    row = result["rows"][0]
    # A busy computer can stretch iPerf3's window. Flow then says so and compares nothing.
    seconds = row["baseline"]["seconds"] + row["selected"]["seconds"]
    on_time = all(abs(s - 2) <= 0.05 for s in seconds)
    assert (row["delta"] is not None) == on_time, row
    assert on_time or row["reason"] == "Incompatible measured windows", row
    f = tmp_path / "test.json"
    export(a, f, "json")
    assert load(f)["summaries"] == a["summaries"]
