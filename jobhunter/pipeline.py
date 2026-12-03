"""discover / enrich / ingest: moving jobs from sources into the database and through the early states."""

from __future__ import annotations

import logging
import sqlite3
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

import httpx

from . import db
from .config import Settings
from .filters import Filters, normalize_company
from .models import OPEN_STATES, DescriptionIn, RawJob, State
from .sources import ats, techmap
from .text import normalize_title
from .urls import canonical_url, detect_ats

log = logging.getLogger(__name__)


def http_client(settings: Settings) -> httpx.Client:
    return httpx.Client(
        headers={"User-Agent": settings.profile["sources"].get("user_agent", "jobhunter/0.1")},
        timeout=httpx.Timeout(20.0),
        follow_redirects=True,
    )


@dataclass
class DiscoverReport:
    seen: int = 0
    new: int = 0
    updated: int = 0
    states: Counter = field(default_factory=Counter)
    families: Counter = field(default_factory=Counter)
    excluded: list[tuple[str, str, str]] = field(default_factory=list)
    closed: int = 0
    sources: Counter = field(default_factory=Counter)


def merge_sources(board_jobs: list[RawJob], csv_jobs: list[RawJob]) -> list[RawJob]:
    """Prefer board (direct-apply) versions of jobs that techmap lists via LinkedIn."""
    by_linkedin = {j.linkedin_id: j for j in board_jobs if j.linkedin_id}
    by_key = {(normalize_company(j.company), normalize_title(j.title)): j for j in board_jobs}
    merged = list(board_jobs)
    for j in csv_jobs:
        twin = by_linkedin.get(j.linkedin_id or "") or by_key.get((normalize_company(j.company), normalize_title(j.title)))
        if twin:
            if not twin.level:
                twin.level = j.level
            if not twin.category:
                twin.category = j.category
            continue
        merged.append(j)
    return merged


def _insert(conn: sqlite3.Connection, job: RawJob, url: str, verdict, ts: str) -> int:
    ats_name = detect_ats(url)
    apply_type = "direct" if ats_name in {"comeet", "lever", "greenhouse"} else None
    cur = conn.execute(
        """INSERT INTO jobs(url, source, ats, company, company_norm, title, title_norm, level, city, category,
               workplace, linkedin_id, apply_url, apply_type, description, role_family, prerank, state,
               state_reason, first_seen, last_seen, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id""",
        (
            url, job.source, ats_name, job.company, normalize_company(job.company), job.title,
            normalize_title(job.title), job.level, job.city, job.category, job.workplace, job.linkedin_id,
            job.apply_url, apply_type, job.description, verdict.role_family, verdict.prerank,
            verdict.state.value, verdict.reason, ts, ts, ts,
        ),
    )
    return int(cur.fetchone()[0])


def upsert(
    conn: sqlite3.Connection,
    filters: Filters,
    job: RawJob,
    settings: Settings,
    report: DiscoverReport,
    known: tuple[dict[str, int], dict[str, int]] | None = None,
    seen_ids: list[int] | None = None,
) -> None:
    """Store one job. With `known` (from db.known_jobs) and `seen_ids`, lookups and last_seen updates are batched
    by the caller, which matters on a remote database."""
    ts = db.now()
    url = canonical_url(job.url)
    if known is not None:
        by_url, by_li = known
        existing_id = by_url.get(url) or (by_li.get(job.linkedin_id) if job.linkedin_id else None)
    else:
        row = conn.execute("SELECT id FROM jobs WHERE url = ?", (url,)).fetchone()
        if row is None and job.linkedin_id:
            row = conn.execute("SELECT id FROM jobs WHERE linkedin_id = ?", (job.linkedin_id,)).fetchone()
        existing_id = row["id"] if row else None
    if existing_id:
        if seen_ids is not None:
            seen_ids.append(existing_id)
        else:
            conn.execute("UPDATE jobs SET last_seen = ? WHERE id = ?", (ts, existing_id))
        report.updated += 1
        return

    verdict = filters.evaluate(job)
    if verdict.state in (State.CANDIDATE, State.DESCRIBED):
        dup = db.find_duplicate(
            conn, normalize_company(job.company), normalize_title(job.title), settings.limits.get("dedup_days", 30)
        )
        if dup:
            # Same job under another URL. If ours is a direct application page and the old one is
            # LinkedIn-only, give the old row the direct link (fewer LinkedIn page views).
            if dup["ats"] == "linkedin" and not dup["apply_url"] and detect_ats(url) != "linkedin" and dup["state"] in {
                s.value for s in OPEN_STATES
            }:
                conn.execute(
                    "UPDATE jobs SET apply_url = ?, apply_type = 'direct', description = COALESCE(description, ?), "
                    "state = CASE WHEN state = 'candidate' AND CAST(? AS TEXT) IS NOT NULL THEN 'described' ELSE state END, "
                    "last_seen = ?, updated_at = ? WHERE id = ?",
                    (url, job.description, job.description, ts, ts, dup["id"]),
                )
            verdict = verdict.model_copy(update={"state": State.FILTERED_OUT, "reason": f"duplicate of #{dup['id']}"})

    job_id = _insert(conn, job, url, verdict, ts)
    if known is not None:
        known[0][url] = job_id
        if job.linkedin_id:
            known[1].setdefault(job.linkedin_id, job_id)
    report.new += 1
    report.states[verdict.state.value] += 1
    if verdict.state in (State.CANDIDATE, State.DESCRIBED) and verdict.role_family:
        report.families[verdict.role_family] += 1
    if verdict.reason and verdict.reason.startswith("excluded company"):
        report.excluded.append((job.company, job.title, verdict.reason))
        db.log_event(conn, "excluded", job_id, verdict.reason)


def close_stale(conn: sqlite3.Connection, settings: Settings, sources: set[str]) -> int:
    """Close open jobs from the given sources that have not been listed for a few days."""
    if not sources:
        return 0
    days = int(settings.limits.get("close_after_unseen_days", 3))
    states = tuple(s.value for s in OPEN_STATES)
    srcs = tuple(sorted(sources))
    rows = conn.execute(
        f"SELECT id FROM jobs WHERE state IN ({','.join('?' * len(states))}) "
        f"AND source IN ({','.join('?' * len(srcs))}) AND last_seen < ?",
        (*states, *srcs, db.days_ago(days)),
    ).fetchall()
    for r in rows:
        db.set_state(conn, r["id"], State.CLOSED, f"not listed for {days}+ days")
    return len(rows)


def discover(conn: sqlite3.Connection, settings: Settings, *, use_boards: bool = True, dry_run: bool = False) -> DiscoverReport:
    filters = Filters(settings)
    report = DiscoverReport()
    with http_client(settings) as client:
        repo = techmap.sync(settings)
        csv_jobs = techmap.load_jobs(settings, repo, client)
        board_jobs: list[RawJob] = []
        if use_boards and settings.profile["sources"].get("ats_boards", True):
            companies = [c for c in techmap.ats_companies(techmap.load_companies(repo)) if not filters.excluded_company(c.get("name", ""))]
            board_jobs = ats.fetch_boards(client, companies, settings.profile["sources"].get("http_workers", 6))
    jobs = merge_sources(board_jobs, csv_jobs)
    report.sources = Counter(j.source for j in jobs)
    report.seen = len(jobs)
    with db.transaction(conn, dry_run=dry_run):
        known = db.known_jobs(conn)
        seen_ids: list[int] = []
        for job in jobs:
            upsert(conn, filters, job, settings, report, known, seen_ids)
        db.touch_last_seen(conn, list(dict.fromkeys(seen_ids)), db.now())
        # Only close jobs from sources that were actually read; an empty fetch must not close everything.
        fetched_sources = {"techmap"} if csv_jobs else set()
        if board_jobs:
            fetched_sources |= {"comeet", "greenhouse", "lever"}
        report.closed = close_stale(conn, settings, fetched_sources)
        db.log_event(conn, "discover", detail={"seen": report.seen, "new": report.new, "dry_run": dry_run})
    return report


def refilter(conn: sqlite3.Connection, settings: Settings) -> list[tuple[int, str, str, str]]:
    """Re-apply the current config filters to jobs not yet approved (after editing roles/exclusions)."""
    filters = Filters(settings)
    dropped = []
    rows = conn.execute(
        "SELECT * FROM jobs WHERE state IN (?,?,?)", (State.CANDIDATE.value, State.DESCRIBED.value, State.SCORED.value)
    ).fetchall()
    with db.transaction(conn):
        for r in rows:
            job = RawJob(source=r["source"], company=r["company"], title=r["title"], url=r["url"], level=r["level"],
                         city=r["city"], description=r["description"], apply_url=r["apply_url"], workplace=r["workplace"])
            v = filters.evaluate(job)
            if v.state is State.FILTERED_OUT:
                db.set_state(conn, r["id"], State.FILTERED_OUT, f"refilter: {v.reason}")
                dropped.append((r["id"], r["company"], r["title"], v.reason or ""))
            elif v.role_family != r["role_family"] or v.prerank != r["prerank"]:
                conn.execute("UPDATE jobs SET prerank = ?, role_family = ? WHERE id = ?", (v.prerank, v.role_family, r["id"]))
    return dropped


# ---- enrich (HTTP descriptions) ---------------------------------------------------------------------
def apply_description(conn: sqlite3.Connection, filters: Filters, row: sqlite3.Row, info: dict[str, Any]) -> str:
    """Store a fetched description and re-run the description-dependent filters. Returns the new state."""
    job_id = row["id"]
    if info.get("closed"):
        db.set_state(conn, job_id, State.CLOSED, info.get("reason") or "posting closed")
        return State.CLOSED.value
    description = (info.get("description") or "").strip() or None
    company = info.get("company") or row["company"]
    conn.execute(
        """UPDATE jobs SET description = COALESCE(?, description), workplace = COALESCE(?, workplace),
               city = COALESCE(?, city), apply_url = COALESCE(?, apply_url), apply_type = COALESCE(?, apply_type),
               updated_at = ? WHERE id = ?""",
        (description, info.get("workplace"), info.get("city"), info.get("apply_url"), info.get("apply_type"), db.now(), job_id),
    )
    reason = filters.excluded_company(company) or filters.excluded_domain(info.get("apply_url")) or filters.excluded_by_description(company, description)
    if reason:
        db.set_state(conn, job_id, State.FILTERED_OUT, reason)
        return State.FILTERED_OUT.value
    if filters.description_requirement_fails(row["title"], description):
        db.set_state(conn, job_id, State.FILTERED_OUT, "generic title; description has no Python")
        return State.FILTERED_OUT.value
    if description and row["state"] == State.CANDIDATE.value:
        db.set_state(conn, job_id, State.DESCRIBED)
        return State.DESCRIBED.value
    return row["state"]


def enrich(conn: sqlite3.Connection, settings: Settings, limit: int = 300) -> Counter:
    filters = Filters(settings)
    rows = conn.execute(
        "SELECT * FROM jobs WHERE state = ? AND ats != 'linkedin' ORDER BY prerank DESC LIMIT ?",
        (State.CANDIDATE.value, limit),
    ).fetchall()
    # LinkedIn rows that also have a direct application link can be described over HTTP too.
    rows += conn.execute(
        "SELECT * FROM jobs WHERE state = ? AND ats = 'linkedin' AND apply_url IS NOT NULL ORDER BY prerank DESC LIMIT ?",
        (State.CANDIDATE.value, limit),
    ).fetchall()
    conn.commit()  # end the read transaction before the slow HTTP phase
    results: Counter = Counter()
    with http_client(settings) as client:
        def fetch(row: sqlite3.Row) -> tuple[sqlite3.Row, dict[str, Any] | None]:
            try:
                return row, ats.fetch_description(client, row["apply_url"] or row["url"])
            except (httpx.HTTPError, ValueError) as e:
                log.warning("enrich failed for #%s: %s", row["id"], e)
                return row, None

        with ThreadPoolExecutor(max_workers=settings.profile["sources"].get("http_workers", 6)) as pool:
            fetched = list(pool.map(fetch, rows))
    with db.transaction(conn):
        for row, info in fetched:
            if info is None:
                results["unavailable"] += 1
                continue
            results[apply_description(conn, filters, row, info)] += 1
    return results


def ingest_descriptions(conn: sqlite3.Connection, settings: Settings, items: list[DescriptionIn]) -> list[str]:
    filters = Filters(settings)
    out = []
    with db.transaction(conn):
        for item in items:
            row = db.get_job(conn, item.id)
            if row is None:
                out.append(f"#{item.id}: unknown job id")
                continue
            info: dict[str, Any] = {
                "description": item.description,
                "workplace": item.workplace,
                "city": item.city,
                "company": item.company,
            }
            if item.apply_type == "closed":
                info = {"closed": True, "reason": "LinkedIn: no longer accepting applications"}
            elif item.apply_type == "easy_apply":
                info["apply_type"] = "easy_apply"
            elif item.apply_type == "external":
                info["apply_type"] = "external"
                info["apply_url"] = item.apply_url
            state = apply_description(conn, filters, row, info)
            out.append(f"#{item.id}: {state}")
    return out
