"""techmap (github.com/mluggy/techmap): daily-updated Israeli tech job CSVs and company metadata."""

from __future__ import annotations

import csv
import io
import json
import logging
import subprocess
from pathlib import Path
from typing import Any, Iterable

import httpx

from ..config import Settings
from ..models import RawJob
from ..urls import linkedin_job_id

log = logging.getLogger(__name__)


def _git(*args: str, cwd: Path | None = None) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, timeout=300)


def sync(settings: Settings) -> Path | None:
    """Shallow, sparse clone (jobs/ + companies/ only) kept in data/techmap. Returns None if git fails."""
    cfg = settings.profile["sources"]["techmap"]
    dest = settings.data_dir / "techmap"
    try:
        if not (dest / ".git").exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            _git("clone", "--depth", "1", "--filter=blob:none", "--sparse", cfg["repo"], str(dest))
            _git("sparse-checkout", "init", "--cone", cwd=dest)
            _git("sparse-checkout", "set", "jobs", "companies", cwd=dest)
        else:
            _git("fetch", "--depth", "1", "origin", "main", cwd=dest)
            _git("reset", "--hard", "origin/main", cwd=dest)  # cache directory owned by this tool
        return dest
    except (subprocess.SubprocessError, FileNotFoundError) as e:
        log.warning("techmap git sync failed (%s); falling back to raw CSV download", e)
        return None


def parse_csv(text: str, category: str) -> list[RawJob]:
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    jobs: list[RawJob] = []
    for row in reader:
        url = (row.get("url") or "").strip()
        title = (row.get("title") or "").strip()
        company = (row.get("company") or "").strip()
        if not (url and title and company):
            continue
        jobs.append(
            RawJob(
                source="techmap",
                company=company,
                title=title,
                url=url,
                level=(row.get("level") or "").strip() or None,
                city=(row.get("city") or "").strip() or None,
                category=category,
                linkedin_id=linkedin_job_id(url),
            )
        )
    return jobs


def load_jobs(settings: Settings, repo_dir: Path | None, client: httpx.Client | None = None) -> list[RawJob]:
    cfg = settings.profile["sources"]["techmap"]
    jobs: list[RawJob] = []
    for cat in cfg["categories"]:
        if repo_dir and (repo_dir / "jobs" / f"{cat}.csv").exists():
            text = (repo_dir / "jobs" / f"{cat}.csv").read_text(encoding="utf-8")
        elif client is not None:
            r = client.get(f"{cfg['raw_base']}/{cat}.csv")
            r.raise_for_status()
            text = r.text
        else:
            continue
        jobs.extend(parse_csv(text, cat))
    return jobs


def load_companies(repo_dir: Path | None) -> list[dict[str, Any]]:
    if not repo_dir or not (repo_dir / "companies").exists():
        return []
    out: list[dict[str, Any]] = []
    for f in (repo_dir / "companies").glob("*.json"):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if d.get("isActive", True):
            out.append(d)
    return out


def ats_companies(companies: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for c in companies if c.get("comeetId") or c.get("greenhouseId") or c.get("leverId")]
