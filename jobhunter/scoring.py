"""Validation and storage of Claude's scores, plus the guards on what may leave the machine."""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from pydantic import ValidationError

from . import db
from .config import Settings
from .filters import Filters
from .models import Score, State


def blocked_private_names(settings: Settings, profile: dict[str, Any]) -> list[str]:
    ignore = {n.lower() for n in settings.profile.get("github", {}).get("leak_check_ignore", [])}
    return [n for n in profile.get("private_repo_names", []) if n.lower() not in ignore]


def leaked_names(text: str, names: list[str]) -> list[str]:
    hits = []
    for name in names:
        parts = [re.escape(p) for p in re.split(r"[-_ ]+", name) if p]
        if not parts:
            continue
        pattern = r"(?<![\w-])" + r"[-_ ]?".join(parts) + r"(?![\w-])"
        if re.search(pattern, text, re.I):
            hits.append(name)
    return hits


def validate_score(conn: sqlite3.Connection, s: Score, settings: Settings, filters: Filters, blocked: list[str]) -> list[str]:
    errors = []
    row = db.get_job(conn, s.job_id)
    if row is None:
        return [f"#{s.job_id}: unknown job id"]
    if row["state"] not in (State.DESCRIBED.value, State.SCORED.value):
        errors.append(f"#{s.job_id}: state is {row['state']} (only described/scored jobs can be scored)")
    if reason := filters.excluded_company(row["company"]):
        errors.append(f"#{s.job_id}: {reason}")
    if s.role_family not in settings.families:
        errors.append(f"#{s.job_id}: unknown role_family '{s.role_family}' (use one of {sorted(settings.families)})")
    if s.cv_variant not in settings.cv_variants:
        errors.append(f"#{s.job_id}: unknown cv_variant '{s.cv_variant}' (use one of {sorted(settings.cv_variants)})")
    if leaks := leaked_names(s.cover_note, blocked):
        errors.append(f"#{s.job_id}: cover_note names private repo(s) {leaks}; rewrite without them")
    return errors


AUTO_APPROVED_EVENT = "auto_approved"


def auto_approve(conn: sqlite3.Connection, settings: Settings) -> tuple[list[sqlite3.Row], list[str]]:
    """Approve high-scoring jobs without asking, within the daily and per-company caps.

    Easy Apply jobs are skipped: they are never submitted automatically.
    """
    cfg = settings.profile.get("auto_apply", {})
    if not cfg.get("enabled"):
        return [], ["auto_apply is disabled in config/profile.yaml"]
    min_fit = int(cfg.get("min_fit", 85))
    budget = int(cfg.get("max_per_day", 10)) - db.events_since(conn, AUTO_APPROVED_EVENT, db.start_of_local_day())
    cap = int(settings.limits.get("max_apps_per_company_30d", 2))
    filters = Filters(settings)
    approved, notes = [], []
    rows = conn.execute(
        """SELECT j.*, s.fit FROM jobs j JOIN scores s ON s.job_id = j.id
           WHERE j.state = ? AND s.fit >= ? ORDER BY s.fit DESC, j.prerank DESC""",
        (State.SCORED.value, min_fit),
    ).fetchall()
    with db.transaction(conn):
        for r in rows:
            if budget <= 0:
                notes.append(f"daily auto-apply limit reached; #{r['id']} and later wait for approval")
                break
            if r["apply_type"] == "easy_apply":
                notes.append(f"#{r['id']}: Easy Apply, left for you")
                continue
            if reason := filters.excluded_company(r["company"]):
                notes.append(f"#{r['id']}: {reason}")
                continue
            if db.approved_or_applied_count(conn, r["company_norm"], 30) >= cap:
                notes.append(f"#{r['id']}: {r['company']} already has {cap} approved/applied in 30 days")
                continue
            if prev := db.already_sent(conn, r["id"], r["company_norm"], r["title_norm"]):
                notes.append(f"#{r['id']}: CV already sent for this role (#{prev['job_id']}, {prev['created_at'][:10]})")
                continue
            db.set_state(conn, r["id"], State.APPROVED, f"auto-approved (fit {r['fit']} >= {min_fit})")
            db.log_event(conn, AUTO_APPROVED_EVENT, r["id"], r["fit"])
            approved.append(r)
            budget -= 1
    return approved, notes


def write_scores(conn: sqlite3.Connection, payload: Any, settings: Settings, profile: dict[str, Any]) -> tuple[int, list[str]]:
    items = payload if isinstance(payload, list) else [payload]
    filters = Filters(settings)
    blocked = blocked_private_names(settings, profile)
    ok, errors = 0, []
    with db.transaction(conn):
        for raw in items:
            try:
                s = Score.model_validate(raw)
            except ValidationError as e:
                jid = raw.get("job_id", "?") if isinstance(raw, dict) else "?"
                errors.append(f"#{jid}: " + "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()))
                continue
            problems = validate_score(conn, s, settings, filters, blocked)
            if problems:
                errors.extend(problems)
                continue
            conn.execute(
                """INSERT INTO scores(job_id, fit, role_family, cv_variant, seniority_ok, location_note, must_have_gaps,
                       why, cover_note, scored_at) VALUES (?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(job_id) DO UPDATE SET fit=excluded.fit, role_family=excluded.role_family,
                       cv_variant=excluded.cv_variant, seniority_ok=excluded.seniority_ok,
                       location_note=excluded.location_note, must_have_gaps=excluded.must_have_gaps,
                       why=excluded.why, cover_note=excluded.cover_note, scored_at=excluded.scored_at""",
                (
                    s.job_id, s.fit, s.role_family, s.cv_variant, int(s.seniority_ok), s.location_note,
                    json.dumps(s.must_have_gaps, ensure_ascii=False), s.why, s.cover_note, db.now(),
                ),
            )
            conn.execute("UPDATE jobs SET role_family = ? WHERE id = ?", (s.role_family, s.job_id))
            db.set_state(conn, s.job_id, State.SCORED, f"fit {s.fit}")
            ok += 1
    return ok, errors
