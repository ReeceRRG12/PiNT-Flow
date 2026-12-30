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


@pytest.mark.parametrize(
    "summary",
    ["{", "{}", "[]", '{"source":"live","profile":[]}', b"\xff", " " * 1025],
)
def test_one_unreadable_summary_leaves_healthy_rows_and_original_bytes(tmp_path, summary):
    store = Store(tmp_path)
    data = EXAMPLE.read_bytes()
    healthy, damaged = store.save_av(data), store.save_av(data)
    with store.db(write=True) as db:
        db.execute(
            "UPDATE av_results SET summary=cast(? AS text) WHERE id=?", (summary, damaged)
        )
    before = store.path.read_bytes()
    rows, total = store.list_av()
    assert total == 2 and rows[0] == (damaged, None)
    assert rows[1][0] == healthy and rows[1][1]["source"] == "simulated"
    page, saved, total = store.av_page(0, 25)
    assert page == 0 and total == 2 and saved[0] == (damaged, None, data)
    assert saved[1] == (*rows[1], data)
    assert store.path.read_bytes() == before


def test_av_page_bounds_and_selection_after_deletion(tmp_path):
    store = Store(tmp_path)
    data = EXAMPLE.read_bytes()
    first, second, third = [store.save_av(data) for _ in range(3)]
    store.delete_av(second)
    page, rows, total = store.av_page(0, 1, select=first)
    assert page == 1 and total == 2 and rows[0][0] == first
    store.delete_av(first)
    page, rows, total = store.av_page(1, 1)
    assert page == 0 and total == 1 and rows[0][0] == third
    with pytest.raises(ValueError):
        store.av_page(0, 26)
