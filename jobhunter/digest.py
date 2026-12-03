"""Daily digest: what's worth applying to, what needs you, and how to approve."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from .config import Settings
from .db import days_ago
from .models import State
from .urls import detect_ats

ROUTE_LABELS = {"comeet": "Comeet", "lever": "Lever", "greenhouse": "Greenhouse"}


def route(row: sqlite3.Row) -> str:
    ats = detect_ats(row["apply_url"] or row["url"])
    if ats in ROUTE_LABELS:
        return f"direct ({ROUTE_LABELS[ats]})"
    if row["apply_type"] == "easy_apply":
        return "LinkedIn Easy Apply (manual)"
    if row["apply_type"] == "external":
        return "LinkedIn → company site"
    if ats == "linkedin":
        return "LinkedIn"
    return ats


def _cell(s: str | None, n: int = 160) -> str:
    s = (s or "").replace("|", "/").replace("\n", " ").strip()
    return s if len(s) <= n else s[: n - 1] + "…"


def scored_rows(conn: sqlite3.Connection, min_fit: int) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT j.*, s.fit, s.cv_variant, s.why, s.must_have_gaps, s.location_note, s.role_family AS s_family
           FROM jobs j JOIN scores s ON s.job_id = j.id
           WHERE j.state = ? AND s.fit >= ? ORDER BY s.fit DESC, j.prerank DESC""",
        (State.SCORED.value, min_fit),
    ).fetchall()


def build(conn: sqlite3.Connection, settings: Settings, out_dir: Path | None = None) -> tuple[Path, list[sqlite3.Row]]:
    sc = settings.scoring
    strong_min, digest_min = int(sc.get("strong_min", 80)), int(sc.get("digest_min", 60))
    rows = scored_rows(conn, digest_min)
    strong = [r for r in rows if r["fit"] >= strong_min]
    good = [r for r in rows if r["fit"] < strong_min]
    counts = dict(conn.execute("SELECT state, COUNT(*) FROM jobs GROUP BY state").fetchall())
    today = datetime.now().strftime("%Y-%m-%d")

    lines = [
        f"# Job digest: {today}",
        "",
        "Pipeline: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda kv: -kv[1])),
        "",
        "**Approve:** `uv run jobhunter approve <id> <id> ...` (or `--min-score 85`), then run `/job-apply` in Claude Code.",
        "**Skip:** `uv run jobhunter reject <id> ...`. Details: `uv run jobhunter show <id>`.",
        "",
    ]

    def table(title: str, items: list[sqlite3.Row]) -> None:
        lines.extend([f"## {title} ({len(items)})", ""])
        if not items:
            lines.extend(["_none_", ""])
            return
        lines.append("| id | fit | company | title | where | CV | route | why | gaps |")
        lines.append("|---|---|---|---|---|---|---|---|---|")
        for r in items:
            gaps = ", ".join(json.loads(r["must_have_gaps"] or "[]"))
            where = " / ".join(x for x in (r["city"], r["workplace"]) if x)
            lines.append(
                f"| {r['id']} | **{r['fit']}** | {_cell(r['company'], 40)} | [{_cell(r['title'], 70)}]({r['apply_url'] or r['url']}) "
                f"| {_cell(where, 40)} | {r['cv_variant']} | {route(r)} | {_cell(r['why'])} | {_cell(gaps, 100)} |"
            )
        lines.append("")

    table(f"Strong matches (≥ {strong_min})", strong)
    table(f"Good matches ({digest_min}–{strong_min - 1})", good)

    def listing(title: str, state: State) -> None:
        items = conn.execute(
            "SELECT id, company, title, url, apply_url, state_reason FROM jobs WHERE state = ? ORDER BY updated_at DESC LIMIT 50",
            (state.value,),
        ).fetchall()
        if not items:
            return
        lines.extend([f"## {title} ({len(items)})", ""])
        for r in items:
            lines.append(f"- #{r['id']} {r['company']}: [{r['title']}]({r['apply_url'] or r['url']}). {_cell(r['state_reason'], 200)}")
        lines.append("")

    applied = conn.execute(
        """SELECT j.id, j.company, j.title, j.url, j.apply_url, j.state_reason AS how, a.cv_variant, a.evidence, a.created_at
           FROM applications a JOIN jobs j ON j.id = a.job_id
           WHERE a.status = 'applied' AND a.created_at >= ? ORDER BY a.created_at DESC""",
        (days_ago(7),),
    ).fetchall()
    if applied:
        lines.extend([f"## Applied in the last 7 days ({len(applied)})", ""])
        for r in applied:
            auto = " (auto)" if conn.execute(
                "SELECT 1 FROM events WHERE job_id = ? AND event = 'auto_approved'", (r["id"],)
            ).fetchone() else ""
            lines.append(
                f"- #{r['id']} {r['company']}: [{r['title']}]({r['apply_url'] or r['url']}), CV `{r['cv_variant']}`{auto}, "
                f"{r['created_at'][:16]}. Evidence: {r['evidence'] or '-'}"
            )
        lines.append("")

    listing("Needs your input (add the answer to config/answers.yaml, then re-approve)", State.NEEDS_INPUT)
    listing("Apply by hand (Easy Apply)", State.EASY_APPLY_MANUAL)
    listing("Apply by hand (CAPTCHA / account required / unusual form)", State.NEEDS_MANUAL)
    listing("Approved, waiting for /job-apply", State.APPROVED)

    out_dir = out_dir or settings.data_dir / "digests"
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{today}.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path, rows
