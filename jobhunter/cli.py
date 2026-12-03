"""`uv run jobhunter ...`: the only interface between Claude Code commands and the pipeline state."""

from __future__ import annotations

import json
import logging
import sys
from collections import Counter
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer

from . import db, digest as digest_mod, pipeline, scoring
from . import profile as profile_mod
from .config import DatabaseNotConfigured, database_target, db_path, settings
from .digest import route
from .filters import Filters, normalize_company
from .models import MARKABLE, DescriptionIn, State
from .text import normalize_title, role_excerpt, truncate

app = typer.Typer(no_args_is_help=True, add_completion=False, help=__doc__)
profile_app = typer.Typer(no_args_is_help=True, help="Candidate profile from GitHub + CVs.")
app.add_typer(profile_app, name="profile")


def _conn():
    try:
        return db.connect(database_target())
    except DatabaseNotConfigured as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(2)
    except Exception as e:  # psycopg.OperationalError: wrong password, network, paused project
        if type(e).__name__ != "OperationalError":
            raise
        last = str(e).strip().splitlines()[-1] if str(e).strip() else type(e).__name__
        typer.echo(f"Cannot connect to Supabase: {last}", err=True)
        typer.echo("Check SUPABASE_DB_PASSWORD in .env and that the project is not paused.", err=True)
        raise typer.Exit(2)


def _read_json(file: str) -> Any:
    text = sys.stdin.read() if file == "-" else Path(file).read_text(encoding="utf-8-sig")
    return json.loads(text)


def _echo_json(obj: Any) -> None:
    typer.echo(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


# ---- profile -------------------------------------------------------------------------------------
@profile_app.command("build")
def profile_build() -> None:
    """Scan all GitHub repos (incl. private, via `gh`) and the CV PDFs -> data/profile.{json,md}."""
    p = profile_mod.build(settings())
    pub = sum(1 for r in p["repos"] if not r["private"])
    typer.echo(f"Repos: {len(p['repos'])} ({pub} public, {len(p['private_repo_names'])} private). CVs: {', '.join(p['cvs'])}")
    typer.echo("Top skills: " + ", ".join(f"{k} ({v['weight']})" for k, v in list(p["skills"].items())[:15]))
    typer.echo(f"Wrote {profile_mod.profile_path(settings())}")


# ---- discover / enrich ---------------------------------------------------------------------------
@app.command()
def discover(
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Compute everything, write nothing.")] = False,
    skip_ats: Annotated[bool, typer.Option("--skip-ats", help="Only the techmap CSVs, no company boards.")] = False,
) -> None:
    """Pull techmap + company boards, filter, dedup, store new jobs."""
    with _conn() as conn:
        r = pipeline.discover(conn, settings(), use_boards=not skip_ats, dry_run=dry_run)
    typer.echo(f"{'[dry-run] ' if dry_run else ''}Seen {r.seen} jobs ({dict(r.sources)}); new {r.new}, already known {r.updated}, closed {r.closed}.")
    typer.echo(f"New by state: {dict(r.states)}")
    typer.echo(f"New targets by family: {dict(r.families)}")
    for company, title, reason in r.excluded:
        typer.echo(f"  EXCLUDED: {company}: {title} ({reason})")


@app.command()
def enrich(limit: int = 300) -> None:
    """Fetch descriptions over HTTP for Comeet/Lever/Greenhouse/other non-LinkedIn candidates."""
    with _conn() as conn:
        res = pipeline.enrich(conn, settings(), limit=limit)
    typer.echo(f"Enriched: {dict(res)}")


@app.command()
def refilter() -> None:
    """Re-apply config/roles.yaml + exclusions.yaml to stored jobs that are not approved yet."""
    with _conn() as conn:
        dropped = pipeline.refilter(conn, settings())
    for jid, company, title, reason in dropped:
        typer.echo(f"#{jid} dropped: {company}: {title} ({reason})")
    typer.echo(f"Dropped {len(dropped)} job(s).")


class QueueState(StrEnum):
    needs_description = "needs-description"
    unscored = "unscored"
    scored = "scored"
    approved = "approved"


@app.command()
def queue(
    state: Annotated[QueueState, typer.Option(help="Which work queue to list.")],
    source: Annotated[str | None, typer.Option(help="Filter by ats, e.g. linkedin.")] = None,
    limit: Annotated[int | None, typer.Option(help="Max items (defaults come from config limits).")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False,
) -> None:
    """Work queues for Claude: LinkedIn pages to read, jobs to score, approved jobs to apply to."""
    st = settings()
    lim = st.limits
    with _conn() as conn:
        if state is QueueState.needs_description:
            n = limit or int(lim.get("linkedin_page_views_per_run", 40))
            sql = "SELECT * FROM jobs WHERE state = 'candidate' AND description IS NULL AND apply_url IS NULL"
            params: list[Any] = []
            if source:
                sql += " AND ats = ?"
                params.append(source)
            rows = conn.execute(sql + " ORDER BY prerank DESC, id LIMIT ?", (*params, n)).fetchall()
            items = [
                {"id": r["id"], "company": r["company"], "title": r["title"], "city": r["city"], "url": r["url"], "family": r["role_family"]}
                for r in rows
            ]
        elif state is QueueState.unscored:
            n = limit or int(lim.get("score_batch_per_run", 40))
            rows = conn.execute(
                """SELECT j.* FROM jobs j LEFT JOIN scores s ON s.job_id = j.id
                   WHERE j.state = 'described' AND s.job_id IS NULL ORDER BY j.prerank DESC, j.id LIMIT ?""",
                (n,),
            ).fetchall()
            items = [
                {
                    "id": r["id"], "company": r["company"], "title": r["title"], "city": r["city"], "workplace": r["workplace"],
                    "level": r["level"], "family_hint": r["role_family"],
                    "cv_hint": st.families.get(r["role_family"] or "", {}).get("cv"), "route": route(r),
                    "description": role_excerpt(r["description"], 4000),
                }
                for r in rows
            ]
        elif state is QueueState.scored:
            rows = digest_mod.scored_rows(conn, 0)[: limit or 200]
            items = [{"id": r["id"], "fit": r["fit"], "company": r["company"], "title": r["title"], "cv": r["cv_variant"], "route": route(r)} for r in rows]
        else:  # approved
            n = limit or int(lim.get("apply_per_run", 15))
            cap = int(lim.get("max_apps_per_company_30d", 2))
            rows = conn.execute(
                """SELECT j.*, s.cv_variant, s.cover_note, s.fit FROM jobs j JOIN scores s ON s.job_id = j.id
                   WHERE j.state = 'approved' ORDER BY s.fit DESC, j.id""",
            ).fetchall()
            items, skipped = [], []
            filters = Filters(st)
            for r in rows:
                if reason := filters.excluded_company(r["company"]):
                    skipped.append(f"#{r['id']}: {reason}")
                    continue
                if db.applications_last_days(conn, r["company_norm"], 30) >= cap:
                    skipped.append(f"#{r['id']}: already {cap} applications to {r['company']} in 30 days")
                    continue
                if prev := db.already_sent(conn, r["id"], r["company_norm"], r["title_norm"]):
                    skipped.append(f"#{r['id']}: CV already sent for {r['company']}: {r['title']} (#{prev['job_id']}, {prev['created_at'][:10]})")
                    continue
                items.append(
                    {
                        "id": r["id"], "company": r["company"], "title": r["title"], "fit": r["fit"],
                        "open_url": r["apply_url"] or r["url"], "listing_url": r["url"], "route": route(r),
                        "cv_variant": r["cv_variant"], "cv_path": str(st.cv_path(r["cv_variant"])),
                        "cover_note": r["cover_note"],
                    }
                )
                if len(items) >= n:
                    break
            for s in skipped:
                typer.echo(f"SKIP {s}", err=True)
    if as_json:
        _echo_json(items)
    else:
        for it in items:
            typer.echo(" | ".join(str(v) for k, v in it.items() if k not in {"description", "cover_note"}))
        typer.echo(f"({len(items)} items)")


@app.command("ingest-description")
def ingest_description(file: Annotated[str, typer.Option(help="JSON file (object or list), or - for stdin.")]) -> None:
    """Store job descriptions that Claude read from LinkedIn pages."""
    payload = _read_json(file)
    items = [DescriptionIn.model_validate(x) for x in (payload if isinstance(payload, list) else [payload])]
    with _conn() as conn:
        for line in pipeline.ingest_descriptions(conn, settings(), items):
            typer.echo(line)


@app.command("score-write")
def score_write(file: Annotated[str, typer.Option(help="JSON file with a list of scores, or - for stdin.")]) -> None:
    """Validate and store Claude's scores. Invalid items are reported and skipped (exit code 1)."""
    st = settings()
    payload = _read_json(file)
    with _conn() as conn:
        ok, errors = scoring.write_scores(conn, payload, st, profile_mod.load(st))
    typer.echo(f"Stored {ok} score(s).")
    for e in errors:
        typer.echo(f"REJECTED {e}", err=True)
    if errors:
        raise typer.Exit(1)


@app.command()
def digest() -> None:
    """Write data/digests/<today>.md and print the top matches."""
    with _conn() as conn:
        path, rows = digest_mod.build(conn, settings())
    typer.echo(f"Digest: {path}")
    for r in rows[:10]:
        typer.echo(f"  #{r['id']:<5} {r['fit']:>3}  {r['company']}: {r['title']} [{r['cv_variant']}, {route(r)}]")
    if not rows:
        typer.echo("  (no scored matches above the digest threshold yet)")


# ---- decisions -----------------------------------------------------------------------------------
_REAPPROVABLE = {State.SCORED, State.NEEDS_INPUT, State.NEEDS_MANUAL, State.FAILED, State.REJECTED}


@app.command()
def approve(
    ids: Annotated[list[int] | None, typer.Argument(help="Job ids from the digest.")] = None,
    min_score: Annotated[int | None, typer.Option(help="Approve every scored job with fit >= this.")] = None,
) -> None:
    """Allow /job-apply to submit these jobs."""
    st = settings()
    filters = Filters(st)
    cap = int(st.limits.get("max_apps_per_company_30d", 2))
    with _conn() as conn, db.transaction(conn):
        targets = list(ids or [])
        if min_score is not None:
            targets += [r["id"] for r in digest_mod.scored_rows(conn, min_score)]
        if not targets:
            typer.echo("Nothing to approve (pass ids or --min-score).")
            raise typer.Exit(1)
        for jid in dict.fromkeys(targets):
            row = db.get_job(conn, jid)
            if row is None:
                typer.echo(f"#{jid}: unknown id")
                continue
            if State(row["state"]) not in _REAPPROVABLE:
                typer.echo(f"#{jid}: state is {row['state']}; cannot approve")
                continue
            if not conn.execute("SELECT 1 FROM scores WHERE job_id = ?", (jid,)).fetchone():
                typer.echo(f"#{jid}: not scored yet")
                continue
            if reason := filters.excluded_company(row["company"]):
                typer.echo(f"#{jid}: {reason}")
                continue
            if db.approved_or_applied_count(conn, row["company_norm"], 30) >= cap:
                typer.echo(f"#{jid}: {row['company']} already has {cap} approved/applied in 30 days")
                continue
            if prev := db.already_sent(conn, jid, row["company_norm"], row["title_norm"]):
                typer.echo(f"#{jid}: CV already sent for this role (#{prev['job_id']}, {prev['created_at'][:10]})")
                continue
            db.set_state(conn, jid, State.APPROVED)
            typer.echo(f"#{jid}: approved: {row['company']}: {row['title']}")


@app.command("auto-approve")
def auto_approve_cmd() -> None:
    """Approve jobs at or above auto_apply.min_fit (daily cap, no Easy Apply) so /job-apply submits them."""
    with _conn() as conn:
        approved, notes = scoring.auto_approve(conn, settings())
    for r in approved:
        typer.echo(f"#{r['id']}: auto-approved (fit {r['fit']}): {r['company']}: {r['title']}")
    for n in notes:
        typer.echo(f"  {n}")
    typer.echo(f"Auto-approved {len(approved)} job(s).")


@app.command()
def reject(ids: list[int]) -> None:
    """Hide jobs from the digest."""
    with _conn() as conn, db.transaction(conn):
        for jid in ids:
            if db.get_job(conn, jid):
                db.set_state(conn, jid, State.REJECTED, "rejected by you")
                typer.echo(f"#{jid}: rejected")


@app.command()
def mark(
    job_id: int,
    status: Annotated[str, typer.Argument(help="applied | needs_manual | needs_input | easy_apply_manual | failed | closed")],
    evidence: Annotated[str | None, typer.Option(help="Screenshot path(s), comma-separated.")] = None,
    note: Annotated[str | None, typer.Option(help="What happened / the unanswered question.")] = None,
    force: Annotated[bool, typer.Option(help="Allow marking applied for a job that was not approved.")] = False,
) -> None:
    """Record the result of an application attempt."""
    try:
        new_state = State(status)
    except ValueError:
        raise typer.BadParameter(f"unknown status {status}")
    if new_state not in MARKABLE:
        raise typer.BadParameter(f"{status} cannot be set with mark")
    with _conn() as conn, db.transaction(conn):
        row = db.get_job(conn, job_id)
        if row is None:
            typer.echo(f"#{job_id}: unknown id")
            raise typer.Exit(1)
        if new_state is State.APPLIED and row["state"] != State.APPROVED.value and not force:
            typer.echo(f"#{job_id}: state is {row['state']}, not approved. Refusing to mark applied.")
            raise typer.Exit(1)
        if new_state is State.APPLIED and conn.execute(
            "SELECT 1 FROM applications WHERE job_id = ? AND status = 'applied'", (job_id,)
        ).fetchone():
            typer.echo(f"#{job_id}: already recorded as applied. Refusing to record a second submission.")
            raise typer.Exit(1)
        score = conn.execute("SELECT cv_variant FROM scores WHERE job_id = ?", (job_id,)).fetchone()
        conn.execute(
            "INSERT INTO applications(job_id, status, company_norm, cv_variant, evidence, note, created_at) VALUES (?,?,?,?,?,?,?)",
            (job_id, new_state.value, row["company_norm"], score["cv_variant"] if score else None, evidence, note, db.now()),
        )
        db.set_state(conn, job_id, new_state, note)
    typer.echo(f"#{job_id}: {new_state.value}")


@app.command()
def sent(
    company: Annotated[str | None, typer.Option(help="Only this company (matched after normalization).")] = None,
    title: Annotated[str | None, typer.Option(help="With --company: only this job title.")] = None,
    job_id: Annotated[int | None, typer.Option("--id", help="Check one stored job: was its CV (or a repost's) already sent?")] = None,
    days: Annotated[int | None, typer.Option(help="Only the last N days.")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False,
) -> None:
    """CVs already sent (from Supabase). Check this before applying so no company gets the same CV twice."""
    if title and not company:
        raise typer.BadParameter("--title needs --company")
    with _conn() as conn:
        if job_id is not None:
            row = db.get_job(conn, job_id)
            if row is None:
                typer.echo(f"#{job_id}: unknown id")
                raise typer.Exit(1)
            prev = db.already_sent(conn, job_id, row["company_norm"], row["title_norm"])
            company_rows = db.sent_applications(conn, row["company_norm"])
            result = {
                "job_id": job_id, "company": row["company"], "title": row["title"],
                "already_sent": dict(prev) if prev else None,
                "sent_to_company_30d": sum(1 for r in company_rows if r["sent_at"] >= db.days_ago(30)),
                "sent_to_company_total": len(company_rows),
            }
            if as_json:
                _echo_json(result)
            elif prev:
                typer.echo(f"#{job_id}: ALREADY SENT: {prev['company']}: {prev['title']} (#{prev['job_id']}, {prev['created_at'][:16]})")
            else:
                typer.echo(f"#{job_id}: not sent yet. {row['company']}: {result['sent_to_company_30d']} sent in 30 days, {result['sent_to_company_total']} total.")
            return
        rows = db.sent_applications(
            conn, normalize_company(company) if company else None, normalize_title(title) if title else None, days
        )
    if as_json:
        _echo_json([dict(r) for r in rows])
        return
    for r in rows:
        typer.echo(f"{r['sent_at'][:16]}  #{r['job_id']:<5} {r['company']}: {r['title']}  [CV {r['cv_variant'] or '-'}]  {r['url']}")
    typer.echo(f"({len(rows)} sent)")


@app.command("migrate-to-supabase")
def migrate_to_supabase(
    sqlite_file: Annotated[Path | None, typer.Option(help="Source SQLite file (default data/jobs.db).")] = None,
) -> None:
    """One-off copy of the local SQLite state into Supabase (upsert by id, safe to re-run). Uses SUPABASE_URL + SUPABASE_SECRET_KEY."""
    from . import migrate

    for line in migrate.copy_sqlite_to_supabase(sqlite_file or db_path()):
        typer.echo(line)


# ---- inspection ----------------------------------------------------------------------------------
@app.command()
def show(job_id: int) -> None:
    """Everything known about one job."""
    with _conn() as conn:
        row = db.get_job(conn, job_id)
        if row is None:
            typer.echo("unknown id")
            raise typer.Exit(1)
        score = conn.execute("SELECT * FROM scores WHERE job_id = ?", (job_id,)).fetchone()
        apps = conn.execute("SELECT status, evidence, note, created_at FROM applications WHERE job_id = ? ORDER BY id", (job_id,)).fetchall()
    data = dict(row)
    data["description"] = truncate(data.get("description"), 1500)
    data["route"] = route(row)
    if score:
        data["score"] = {**dict(score), "must_have_gaps": json.loads(score["must_have_gaps"] or "[]")}
    data["applications"] = [dict(a) for a in apps]
    _echo_json(data)


@app.command()
def report(
    excluded: Annotated[bool, typer.Option("--excluded", help="List jobs dropped because of excluded companies.")] = False,
    state: Annotated[str | None, typer.Option(help="List jobs in this state.")] = None,
    limit: int = 50,
) -> None:
    """Funnel counts, recent applications, exclusions."""
    with _conn() as conn:
        if excluded:
            rows = conn.execute(
                "SELECT id, company, title, state_reason FROM jobs WHERE state_reason LIKE 'excluded company%' ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            for r in rows:
                typer.echo(f"#{r['id']} {r['company']}: {r['title']} ({r['state_reason']})")
            typer.echo(f"({len(rows)} excluded)")
            return
        if state:
            rows = conn.execute(
                "SELECT id, company, title, state_reason FROM jobs WHERE state = ? ORDER BY updated_at DESC LIMIT ?", (state, limit)
            ).fetchall()
            for r in rows:
                typer.echo(f"#{r['id']} {r['company']}: {r['title']} ({r['state_reason'] or ''})")
            return
        states = Counter(dict(conn.execute("SELECT state, COUNT(*) FROM jobs GROUP BY state").fetchall()))
        fams = conn.execute(
            "SELECT role_family, COUNT(*) FROM jobs WHERE state NOT IN ('filtered_out','closed') GROUP BY role_family ORDER BY 2 DESC"
        ).fetchall()
        apps7 = conn.execute("SELECT COUNT(*) FROM applications WHERE status='applied' AND created_at >= ?", (db.days_ago(7),)).fetchone()[0]
        apps30 = conn.execute("SELECT COUNT(*) FROM applications WHERE status='applied' AND created_at >= ?", (db.days_ago(30),)).fetchone()[0]
    typer.echo("Jobs by state: " + ", ".join(f"{k} {v}" for k, v in states.most_common()))
    typer.echo("Active by family: " + ", ".join(f"{f or '-'} {n}" for f, n in fams))
    typer.echo(f"Applied: {apps7} in the last 7 days, {apps30} in the last 30 days")


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # Hebrew titles on Windows consoles
        except (AttributeError, ValueError):
            pass
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    app()


if __name__ == "__main__":
    main()
