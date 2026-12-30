"""Private SQLite archive. A connection per operation permits background collection."""

import json
import os
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from .model import Plan, revision, utc


def home():
    folder = os.environ.get("FLOW_HOME") or "~/.network-measurements"
    return Path(folder).expanduser()


def encode(data):
    return json.dumps(data, allow_nan=False, ensure_ascii=False, separators=(",", ":"))


def _text(data):
    """Every value in a record that someone could search for, without its field names."""
    if isinstance(data, dict):
        data = list(data.values())
    if isinstance(data, list):
        for item in data:
            yield from _text(item)
    elif data is not None and not isinstance(data, bool):
        yield str(data).casefold()


def local_time(record, *, sep=" ", zone=None):
    """Display the offset at this instant. Stored timestamps and exports stay in UTC."""
    try:
        started = datetime.fromisoformat(record.get("started"))
        if started.tzinfo is None:
            return "Unknown time"
        return started.astimezone(zone).isoformat(sep=sep, timespec="seconds")
    except (TypeError, ValueError, OverflowError, OSError):
        return "Unknown time"


def _av_summary(raw):
    """A damaged index entry must not prevent access to the original evidence."""
    from .av.plan import PROFILES
    from .exchange import _timestamp

    if not raw:
        return None
    try:
        item = json.loads(raw.decode("utf-8"))
        if (
            isinstance(item, dict)
            and item["source"] in ("live", "simulated")
            and item["profile"] in PROFILES
            and type(item["reverse"]) is bool
            and item["outcome"] in ("completed", "inconclusive", "cancelled", "stopped")
            and _timestamp(item["kept"])
        ):
            return item
    except (ValueError, TypeError, KeyError, RecursionError):
        pass
    return None


class Store:
    LIMIT = 512 << 20
    RAW_LIMIT = 64 << 20

    def __init__(self, root=None):
        root = Path(root or home())
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = root / "measurements.sqlite3"
        if self.path.is_symlink():
            raise ValueError("Choose a private data directory")
        self.path.touch(mode=0o600, exist_ok=True)
        if os.name != "nt":
            self.path.chmod(0o600)
        with self.db(write=True) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > 2:
                raise ValueError("Archive is from a newer application version.")
            if version < 1:
                db.execute("CREATE TABLE meta (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
                db.execute(
                    "CREATE TABLE runs (id TEXT PRIMARY KEY, body TEXT NOT NULL, raw TEXT)"
                )
                db.execute("INSERT INTO meta VALUES ('endpoint',?)", (str(uuid4()),))
                db.execute("INSERT INTO meta VALUES ('retain','10')")
            if version < 2:
                db.execute("CREATE TABLE profiles (name TEXT PRIMARY KEY, body TEXT NOT NULL)")
                db.execute("ALTER TABLE runs ADD COLUMN summary TEXT")
                for rid, body in db.execute("SELECT id,body FROM runs"):
                    db.execute(
                        "UPDATE runs SET summary=? WHERE id=?",
                        (self.summary(json.loads(body)), rid),
                    )
            db.execute("PRAGMA user_version=2")
            # Additive only. Older v2 readers can still open the ordinary runs.
            db.execute(
                "CREATE TABLE IF NOT EXISTS av_results ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, body BLOB NOT NULL, summary TEXT NOT NULL)"
            )
            self.endpoint = db.execute(
                "SELECT value FROM meta WHERE name='endpoint'"
            ).fetchone()[0]

    @contextmanager
    def db(self, write=False):
        try:
            db = sqlite3.connect(self.path, timeout=3)
            try:
                db.execute("PRAGMA secure_delete=ON")
                # SQLite only waits for another writer if this lock comes before any read.
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db
                db.commit()
            finally:
                db.close()
        except sqlite3.IntegrityError as e:
            raise ValueError("Run ID already in history.") from e
        except sqlite3.Error as e:
            raise ValueError(f"Local archive error. {e}") from e

    @staticmethod
    def summary(r):
        return encode(
            {
                k: r.get(k)
                for k in (
                    "id",
                    "profile",
                    "label",
                    "started",
                    "outcome",
                    "source",
                    "config",
                    "summaries",
                    "notes",
                    "experiment_id",
                    "beacon_code",
                    "endpoint_id",
                    "group_id",
                    "observed",
                    "engine",
                )
            }
        )

    def list_runs(self, query="", outcome=""):
        query = query.casefold()
        with self.db() as db:
            items = (
                json.loads(s)
                for (s,) in db.execute("SELECT summary FROM runs ORDER BY rowid DESC")
            )
            return [
                i
                for i in items
                if (
                    not query
                    or query in local_time(i).casefold()
                    or any(query in text for text in _text(i))
                )
                and (not outcome or i["outcome"] == outcome)
            ]

    def read(self, id):
        with self.db() as db:
            row = db.execute("SELECT body,raw FROM runs WHERE id=?", (id,)).fetchone()
            if not row:
                raise ValueError("Run is unavailable")
            return {**json.loads(row[0]), "raw": json.loads(row[1]) if row[1] else []}

    def _check_limit(self, db, body, summary, *, replacing=None):
        """Count the incoming record once, under the same write lock as the change."""
        usage = db.execute(
            "SELECT coalesce(sum(length(cast(body as blob))+length(cast(summary as blob))),0) "
            "FROM runs WHERE id IS NOT ?",
            (replacing,),
        ).fetchone()[0]
        usage += db.execute(
            "SELECT coalesce(sum(length(body)+length(cast(summary as blob))),0) FROM av_results"
        ).fetchone()[0]
        size = len(body) if isinstance(body, bytes) else len(body.encode())
        if usage + size + len(summary.encode()) > self.LIMIT:
            raise ValueError("History limit reached. Export and remove older runs.")

    def save_av(self, data: bytes) -> int:
        """Retain the exact validated file. No path, commands or reusable plan."""
        from .av_history import parse_result

        record = parse_result(data)
        summary = encode(
            dict(
                source=record["source"],
                profile=record["settings"]["profile"],
                reverse=record["settings"]["reverse"],
                outcome=record["outcome"],
                kept=utc(),
            )
        )
        with self.db(write=True) as db:
            self._check_limit(db, data, summary)
            return db.execute(
                "INSERT INTO av_results (body,summary) VALUES (?,?)", (data, summary)
            ).lastrowid

    @staticmethod
    def _av_rows(db, offset, limit, *, bodies=False):
        from .av_history import AV_MAX_BYTES

        # Read summaries as bounded bytes so even bad UTF-8 affects only its own ID.
        rows = db.execute(
            "SELECT id, CASE WHEN length(cast(summary AS blob)) <= 1024 "
            "THEN cast(summary AS blob) END, "
            "CASE WHEN ? AND typeof(body)='blob' AND length(body) BETWEEN 1 AND ? "
            "THEN body END FROM av_results ORDER BY id DESC LIMIT ? OFFSET ?",
            (bodies, AV_MAX_BYTES, limit, offset),
        )
        return [(key, _av_summary(raw), data) for key, raw, data in rows]

    def list_av(self, offset=0, limit=25):
        with self.db() as db:
            total = db.execute("SELECT count(*) FROM av_results").fetchone()[0]
            rows = self._av_rows(db, offset, limit)
            return [(key, summary) for key, summary, _ in rows], total

    def av_page(self, page, limit, select=None):
        """Seek and read a bounded page in one snapshot, including after removals."""
        if not 1 <= limit <= 25 or page < 0:
            raise ValueError("Invalid AV history page.")
        with self.db() as db:
            total = db.execute("SELECT count(*) FROM av_results").fetchone()[0]
            if select is not None and select > 0:
                newer = db.execute(
                    "SELECT count(*) FROM av_results WHERE id > ?", (select,)
                ).fetchone()[0]
                page = newer // limit
            page = min(page, max(0, total - 1) // limit)
            rows = self._av_rows(db, page * limit, limit, bodies=True)
            return page, rows, total

    def read_av(self, key: int) -> bytes:
        from .av_history import AV_MAX_BYTES

        with self.db() as db:
            row = db.execute(
                "SELECT body FROM av_results WHERE id=? AND length(body) BETWEEN 1 AND ?",
                (key, AV_MAX_BYTES),
            ).fetchone()
            if row is None or not isinstance(row[0], bytes):
                raise ValueError("AV evidence is unavailable.")
            return row[0]

    def delete_av(self, key: int):
        with self.db(write=True) as db:
            db.execute("DELETE FROM av_results WHERE id=?", (key,))

    def save(self, r):
        from .exchange import validate

        validate(r)
        body = encode({k: v for k, v in r.items() if k != "raw"})
        raw = encode(r["raw"]) if r.get("raw") else None
        summary = self.summary(r)
        with self.db(write=True) as db:
            self._check_limit(db, body, summary)
            db.execute("INSERT INTO runs VALUES (?,?,?,?)", (r["id"], body, raw, summary))
            self._prune(db)
        return r["id"]

    def annotate(self, id, **details):
        """Add details to a run that is already here. Its raw output stays with it."""
        from .exchange import validate

        with self.db(write=True) as db:
            row = db.execute("SELECT body FROM runs WHERE id=?", (id,)).fetchone()
            if row:
                r = {**json.loads(row[0]), **details}
                validate(r)
                body, summary = encode(r), self.summary(r)
                self._check_limit(db, body, summary, replacing=id)
                db.execute(
                    "UPDATE runs SET body=?,summary=? WHERE id=?",
                    (body, summary, id),
                )

    def delete(self, id):
        with self.db(write=True) as db:
            db.execute("DELETE FROM runs WHERE id=?", (id,))

    def retention(self, count=None):
        with self.db(write=count is not None) as db:
            if count is not None:
                if type(count) is not int or not 0 <= count <= 50:
                    raise ValueError("Choose 0 to 50 captures.")
                db.execute("UPDATE meta SET value=? WHERE name='retain'", (str(count),))
                self._prune(db)
            return int(db.execute("SELECT value FROM meta WHERE name='retain'").fetchone()[0])

    def _prune(self, db):
        n = int(db.execute("SELECT value FROM meta WHERE name='retain'").fetchone()[0])
        size = 0
        for i, (rid, length) in enumerate(
            db.execute(
                "SELECT id,length(cast(raw as blob)) FROM runs WHERE raw IS NOT NULL ORDER BY rowid DESC"
            ).fetchall()
        ):
            size += length
            if i >= n or size > self.RAW_LIMIT:
                db.execute("UPDATE runs SET raw=NULL WHERE id=?", (rid,))

    def profiles(self):
        with self.db() as db:
            return {
                k: Plan(**json.loads(v))
                for k, v in db.execute("SELECT name,body FROM profiles ORDER BY name")
            }

    def save_profile(self, name, plan):
        plan.validate()
        if not 1 <= len(name.strip()) <= 64:
            raise ValueError("Use a profile name of 1 to 64 characters.")
        with self.db(write=True) as db:
            db.execute(
                "INSERT OR REPLACE INTO profiles VALUES (?,?)",
                (name.strip(), encode(asdict(plan))),
            )
        return revision(plan)
