"""One-off copy of data/jobs.db into Supabase over the REST API (secret key from .env).

Rows keep their ids, so job numbers in digests and screenshots stay valid. Re-running only inserts rows that are
missing in Supabase; it never overwrites a row (the local file is stale once Supabase is in use).
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path
from typing import Iterator

import httpx

# Parents first (foreign keys).
TABLES = (("jobs", "id"), ("scores", "job_id"), ("applications", "id"), ("events", "id"))
BATCH = 250


def _client() -> httpx.Client:
    url, key = os.environ.get("SUPABASE_URL"), os.environ.get("SUPABASE_SECRET_KEY")
    if not url or not key:
        raise SystemExit("SUPABASE_URL and SUPABASE_SECRET_KEY must be set in .env")
    return httpx.Client(
        base_url=url.rstrip("/") + "/rest/v1",
        headers={"apikey": key, "Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        timeout=120,
    )


def copy_sqlite_to_supabase(sqlite_file: Path) -> Iterator[str]:
    if not sqlite_file.exists():
        raise SystemExit(f"{sqlite_file} not found")
    src = sqlite3.connect(sqlite_file)
    src.row_factory = sqlite3.Row
    with _client() as api:
        for table, pk in TABLES:
            rows = [dict(r) for r in src.execute(f"SELECT * FROM {table} ORDER BY {pk}")]
            for i in range(0, len(rows), BATCH):
                resp = api.post(
                    f"/{table}",
                    params={"on_conflict": pk},
                    json=rows[i : i + BATCH],
                    headers={"Prefer": "resolution=ignore-duplicates,return=minimal"},
                )
                if resp.status_code >= 300:
                    raise SystemExit(f"{table} rows {i}-{i + BATCH}: HTTP {resp.status_code} {resp.text[:500]}")
            remote = api.get(f"/{table}", params={"select": pk}, headers={"Prefer": "count=exact", "Range": "0-0"})
            total = remote.headers.get("content-range", "?/?").split("/")[-1]
            yield f"{table}: copied {len(rows)} local rows; Supabase now has {total}"
    src.close()
    yield (
        "Next: advance the id sequences so new rows don't collide (run once):\n"
        "  supabase db query --remote --yes -f supabase/sql/reset_sequences.sql"
    )
