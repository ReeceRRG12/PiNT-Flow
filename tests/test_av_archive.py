"""Exercise AV retention against a synthetic ordinary v2 archive."""

import sqlite3

import pytest

from flow.storage import Store
from tests.test_av_history import EXAMPLE
from tests.test_storage import record


def test_keep_original_av_in_existing_archive_and_preserve_runs(tmp_path):
    store = Store(tmp_path)
    ordinary = record()
    store.save(ordinary)
    # Recreate the exact v2 table set before this version.
    with store.db(write=True) as db:
        db.execute("DROP TABLE av_results")
    store = Store(tmp_path)
    data = EXAMPLE.read_bytes() + b"  \n"
    first = store.save_av(data)
    second = store.save_av(data)
    with sqlite3.connect(store.path) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (2,)
    restarted = Store(tmp_path)
    rows, count = restarted.list_av(limit=1)
    assert count == 2 and rows[0][0] == second
    assert rows[0][1]["source"] == "simulated"
    assert restarted.list_av(offset=1)[0][0][0] == first
    restarted.delete_av(second)
    assert restarted.read_av(first) == data
    with pytest.raises(ValueError):
        restarted.read_av(second)
    assert restarted.read(ordinary["id"]) == ordinary
    assert len(restarted.list_runs()) == 1


def test_av_rejects_damaged_or_over_budget_import_without_mutating_archive(tmp_path):
    store = Store(tmp_path)
    data = EXAMPLE.read_bytes()
    key = store.save_av(data)
    ordinary = record()
    store.save(ordinary)
    with store.db() as db:
        size = db.execute("SELECT length(body) FROM av_results").fetchone()[0]
    before = store.path.read_bytes()
    for broken in (b"junk", data[:-20], b'{"schema":"pint.av.result/2"}'):
        with pytest.raises(ValueError):
            store.save_av(broken)
    store.LIMIT = size
    with pytest.raises(ValueError, match="limit"):
        store.save_av(data)
    with pytest.raises(ValueError, match="limit"):
        store.annotate(ordinary["id"], notes="Change")
    assert store.path.read_bytes() == before and store.read_av(key) == data
    assert store.read(ordinary["id"]) == ordinary
