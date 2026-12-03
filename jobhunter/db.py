from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from .models import OPEN_STATES, State

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    url           TEXT NOT NULL UNIQUE,      -- canonical URL (identity)
    source        TEXT NOT NULL,             -- techmap | comeet | greenhouse | lever
    ats           TEXT NOT NULL,             -- where `url` points: linkedin | comeet | lever | greenhouse | other
    company       TEXT NOT NULL,
    company_norm  TEXT NOT NULL,
    title         TEXT NOT NULL,
    title_norm    TEXT NOT NULL,
    level         TEXT,
    city          TEXT,
    category      TEXT,
    workplace     TEXT,
    linkedin_id   TEXT,
    apply_url     TEXT,                      -- direct application page, if known
    apply_type    TEXT,                      -- easy_apply | external | direct | unknown
    description   TEXT,
    role_family   TEXT,
    prerank       REAL NOT NULL DEFAULT 0,
    state         TEXT NOT NULL,
    state_reason  TEXT,
    first_seen    TEXT NOT NULL,
    last_seen     TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state);
CREATE INDEX IF NOT EXISTS jobs_key ON jobs(company_norm, title_norm);
CREATE INDEX IF NOT EXISTS jobs_linkedin ON jobs(linkedin_id);

CREATE TABLE IF NOT EXISTS scores (
    job_id          INTEGER PRIMARY KEY REFERENCES jobs(id),
    fit             INTEGER NOT NULL,
    role_family     TEXT NOT NULL,
    cv_variant      TEXT NOT NULL,
    seniority_ok    INTEGER NOT NULL,
    location_note   TEXT,
    must_have_gaps  TEXT,                    -- JSON list
    why             TEXT,
    cover_note      TEXT,
    scored_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS applications (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id       INTEGER NOT NULL REFERENCES jobs(id),
    status       TEXT NOT NULL,
    company_norm TEXT NOT NULL,
    cv_variant   TEXT,
    evidence     TEXT,
    note         TEXT,
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS applications_company ON applications(company_norm, status);

CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    job_id  INTEGER,
    event   TEXT NOT NULL,
    detail  TEXT
);
"""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def days_ago(days: int) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")


def start_of_local_day() -> str:
    local_midnight = datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    return local_midnight.astimezone(UTC).isoformat(timespec="seconds")


def events_since(conn: sqlite3.Connection, event: str, since: str) -> int:
    return int(conn.execute("SELECT COUNT(*) FROM events WHERE event = ? AND ts >= ?", (event, since)).fetchone()[0])


class Row(tuple):
    """Postgres row that behaves like sqlite3.Row: r[0], r["col"], dict(r), tuple unpacking."""

    _keys: tuple[str, ...] = ()

    def __getitem__(self, key):  # type: ignore[override]
        if isinstance(key, str):
            try:
                return tuple.__getitem__(self, self._keys.index(key))
            except ValueError:
                raise IndexError(f"No item with that key: {key}") from None
        return tuple.__getitem__(self, key)

    def keys(self) -> list[str]:
        return list(self._keys)


def _row_factory(cursor):
    names = tuple(c.name for c in cursor.description or ())
    cls = type("Row", (Row,), {"_keys": names})
    return lambda values: cls(values)


def _to_pg(sql: str) -> str:
    """sqlite paramstyle (?) -> psycopg (%s); literal % must be doubled."""
    return sql.replace("%", "%%").replace("?", "%s")


class PgConnection:
    """The slice of the sqlite3.Connection API that jobhunter uses, on top of psycopg (Supabase Postgres)."""

    def __init__(self, url: str):
        import psycopg

        self.raw = psycopg.connect(url, autocommit=False, prepare_threshold=None, connect_timeout=20)

    def execute(self, sql: str, params: Any = ()):
        cur = self.raw.cursor(row_factory=_row_factory)
        cur.execute(_to_pg(sql), tuple(params) or None)
        return cur

    def commit(self) -> None:
        self.raw.commit()

    def rollback(self) -> None:
        self.raw.rollback()

    def close(self) -> None:
        self.raw.close()

    def __enter__(self) -> "PgConnection":
        return self

    def __exit__(self, exc_type, *_) -> None:
        try:
            if exc_type is None:
                self.raw.commit()
            else:
                self.raw.rollback()
        finally:
            self.raw.close()


def connect(target: Path | str) -> Any:
    """SQLite for a Path (tests, local runs); Supabase Postgres for a postgres:// URL (schema in supabase/migrations)."""
    if isinstance(target, str) and target.startswith(("postgres://", "postgresql://")):
        return PgConnection(target)
    path = Path(target)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


@contextmanager
def transaction(conn: sqlite3.Connection, dry_run: bool = False) -> Iterator[sqlite3.Connection]:
    try:
        yield conn
    except BaseException:
        conn.rollback()
        raise
    if dry_run:
        conn.rollback()
    else:
        conn.commit()


def log_event(conn: sqlite3.Connection, event: str, job_id: int | None = None, detail: Any = None) -> None:
    if detail is not None and not isinstance(detail, str):
        detail = json.dumps(detail, ensure_ascii=False)
    conn.execute("INSERT INTO events(ts, job_id, event, detail) VALUES (?,?,?,?)", (now(), job_id, event, detail))


def get_job(conn: sqlite3.Connection, job_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()


def set_state(conn: sqlite3.Connection, job_id: int, state: State, reason: str | None = None) -> None:
    conn.execute(
        "UPDATE jobs SET state = ?, state_reason = ?, updated_at = ? WHERE id = ?",
        (state.value, reason, now(), job_id),
    )
    log_event(conn, f"state:{state.value}", job_id, reason)


def applications_last_days(conn: sqlite3.Connection, company_norm: str, days: int) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE company_norm = ? AND status = ? AND created_at >= ?",
        (company_norm, State.APPLIED.value, days_ago(days)),
    ).fetchone()
    return int(row[0])


def approved_or_applied_count(conn: sqlite3.Connection, company_norm: str, days: int) -> int:
    applied = applications_last_days(conn, company_norm, days)
    approved = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE company_norm = ? AND state = ?",
        (company_norm, State.APPROVED.value),
    ).fetchone()[0]
    return applied + int(approved)


def known_jobs(conn) -> tuple[dict[str, int], dict[str, int]]:
    """url -> id and linkedin_id -> id for every stored job (one round trip instead of one per job)."""
    by_url, by_li = {}, {}
    for r in conn.execute("SELECT id, url, linkedin_id FROM jobs").fetchall():
        by_url[r["url"]] = r["id"]
        if r["linkedin_id"]:
            by_li.setdefault(r["linkedin_id"], r["id"])
    return by_url, by_li


def touch_last_seen(conn, ids: list[int], ts: str, chunk: int = 500) -> None:
    for i in range(0, len(ids), chunk):
        part = ids[i : i + chunk]
        conn.execute(f"UPDATE jobs SET last_seen = ? WHERE id IN ({','.join('?' * len(part))})", (ts, *part))


def sent_applications(conn, company_norm: str | None = None, title_norm: str | None = None, days: int | None = None):
    """Every CV actually sent (status applied), newest first. The anti-spam lookup."""
    sql = """SELECT a.created_at AS sent_at, a.job_id, j.company, j.company_norm, j.title, j.title_norm, a.cv_variant,
                    COALESCE(j.apply_url, j.url) AS url, a.evidence
             FROM applications a JOIN jobs j ON j.id = a.job_id WHERE a.status = 'applied'"""
    params: list[Any] = []
    if company_norm:
        sql += " AND j.company_norm = ?"
        params.append(company_norm)
    if title_norm:
        sql += " AND j.title_norm = ?"
        params.append(title_norm)
    if days is not None:
        sql += " AND a.created_at >= ?"
        params.append(days_ago(days))
    return conn.execute(sql + " ORDER BY a.created_at DESC", params).fetchall()


SIMILAR_TITLE_MIN = 95  # rapidfuzz token_sort_ratio on normalized titles


def already_sent(conn, job_id: int, company_norm: str, title_norm: str):
    """A previous application for this job, or for the same or a near-identical title at the same company
    (a repost, a typo variant). None if clear."""
    from rapidfuzz import fuzz

    rows = conn.execute(
        """SELECT a.job_id, a.created_at, j.company, j.title, j.title_norm FROM applications a JOIN jobs j ON j.id = a.job_id
           WHERE a.status = 'applied' AND (a.job_id = ? OR j.company_norm = ?) ORDER BY a.created_at DESC""",
        (job_id, company_norm),
    ).fetchall()
    for r in rows:
        if r["job_id"] == job_id or fuzz.token_sort_ratio(r["title_norm"], title_norm) >= SIMILAR_TITLE_MIN:
            return r
    return None


def find_duplicate(conn: sqlite3.Connection, company_norm: str, title_norm: str, days: int) -> sqlite3.Row | None:
    """A job with the same company and title, either still open or seen recently."""
    open_states = tuple(s.value for s in OPEN_STATES) + (State.APPLIED.value,)
    placeholders = ",".join("?" * len(open_states))
    return conn.execute(
        f"""SELECT * FROM jobs WHERE company_norm = ? AND title_norm = ?
            AND (state IN ({placeholders}) OR last_seen >= ?)
            ORDER BY id LIMIT 1""",
        (company_norm, title_norm, *open_states, days_ago(days)),
    ).fetchone()
