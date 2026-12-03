"""Build the candidate profile from GitHub (public + private repos via the authenticated `gh` CLI) and the CV PDFs."""

from __future__ import annotations

import json
import logging
import re
import subprocess
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pypdf import PdfReader

from .config import Settings

log = logging.getLogger(__name__)

# skill -> regex searched in a repo's file paths, manifests, topics and README.
SKILLS: dict[str, str] = {
    "CrewAI": r"crewai",
    "Claude / Anthropic API": r"anthropic|\bclaude\b",
    "Claude Code skills & plugins": r"(^|/)\.claude/|claude code|\bskill\.md\b",
    "MCP servers": r"\bmcp\b|model context protocol|fastmcp",
    "OpenAI API": r"\bopenai\b",
    "LangChain / LangGraph": r"langchain|langgraph",
    "RAG / vector search": r"\brag\b|chromadb|qdrant|pgvector|faiss|pinecone|weaviate|embeddings?",
    "FastAPI": r"fastapi",
    "Flask / Django": r"\bflask\b|\bdjango\b",
    "Pydantic": r"pydantic",
    "Playwright": r"playwright",
    "Selenium": r"selenium",
    "pytest": r"pytest|conftest\.py",
    "Docker": r"dockerfile|docker-compose|compose\.ya?ml",
    "Kubernetes": r"kubernetes|\bk8s\b|kubectl|(^|/)k8s/|deployment\.ya?ml",
    "Helm": r"(^|/)chart\.yaml|\bhelm\b",
    "GitHub Actions": r"\.github/workflows/",
    "Terraform": r"terraform|\.tf$",
    "AWS": r"\bboto3\b|\baws\b|\bec2\b",
    "GCP": r"\bgcp\b|google-cloud|cloudbuild",
    "Azure": r"\bazure\b",
    "Supabase": r"supabase",
    "PostgreSQL": r"postgres|psycopg|asyncpg|plpgsql|\.sql$",
    "Redis": r"\bredis\b",
    "React": r"\"react\"|\breact\b",
    "React Native / Expo": r"react-native|\bexpo\b",
    "Next.js": r"\bnext\"|nextjs|next\.config",
    "Vite": r"\bvite\b",
    "Tailwind": r"tailwind",
    "Computer vision": r"opencv|\bcv2\b|yolo|ultralytics|mediapipe|computer vision",
    "Drones / MAVLink / PX4": r"mavlink|pymavlink|mavsdk|dronekit|\bpx4\b|ardupilot|betaflight|\buav\b|\bdrone",
    "Nginx": r"nginx",
    "Jenkins": r"jenkins",
    "Telegram bots": r"telegram",
    "Streamlit": r"streamlit",
    "WebSockets": r"websocket",
    "uv / modern Python packaging": r"\buv\.lock\b|uv\.lock",
}
_SKILL_RE = {k: re.compile(v, re.I | re.M) for k, v in SKILLS.items()}
_MANIFESTS = re.compile(r"(^|/)(pyproject\.toml|requirements[^/]*\.txt|package\.json|chart\.yaml)$", re.I)
_SKIP_PATH = re.compile(r"node_modules/|\.venv/|/dist/|/build/|vendor/")


def _gh(*args: str) -> str | None:
    try:
        r = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8", timeout=60)
    except (subprocess.SubprocessError, FileNotFoundError) as e:
        log.warning("gh failed: %s", e)
        return None
    return r.stdout if r.returncode == 0 else None


def list_repos(user: str) -> list[dict[str, Any]]:
    out = _gh(
        "repo", "list", user, "--limit", "500", "--json",
        "name,visibility,isFork,isArchived,description,primaryLanguage,pushedAt,repositoryTopics,url",
    )
    if out is None:
        raise RuntimeError("`gh repo list` failed. Is `gh auth status` logged in with the `repo` scope?")
    return json.loads(out)


def _recency_weight(pushed_at: str | None) -> float:
    if not pushed_at:
        return 0.4
    age_days = (datetime.now(UTC) - datetime.fromisoformat(pushed_at.replace("Z", "+00:00"))).days
    return 1.0 if age_days <= 180 else 0.7 if age_days <= 365 else 0.4


def _readme_head(text: str, n: int) -> str:
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)          # images/badges
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text[:n]


def inspect_repo(owner: str, repo: dict[str, Any], readme_chars: int) -> dict[str, Any]:
    name = repo["name"]
    full = f"{owner}/{name}"
    languages = json.loads(_gh("api", f"repos/{full}/languages") or "{}")
    tree = json.loads(_gh("api", f"repos/{full}/git/trees/HEAD?recursive=1") or "{}")
    paths = [t["path"] for t in tree.get("tree", []) if not _SKIP_PATH.search(t["path"])]
    manifests = [p for p in paths if _MANIFESTS.search(p)][:6]
    manifest_text = "\n".join(
        _gh("api", f"repos/{full}/contents/{p}", "-H", "Accept: application/vnd.github.raw") or "" for p in manifests
    )
    readme = _gh("api", f"repos/{full}/readme", "-H", "Accept: application/vnd.github.raw") or ""
    topics = [t["name"] for t in (repo.get("repositoryTopics") or [])]
    haystack = "\n".join([*paths, manifest_text, readme, " ".join(topics), repo.get("description") or ""])
    skills = sorted(k for k, rx in _SKILL_RE.items() if rx.search(haystack))
    return {
        "name": name,
        "private": repo.get("visibility", "").upper() != "PUBLIC",
        "description": repo.get("description") or "",
        "url": repo.get("url"),
        "pushed_at": repo.get("pushedAt"),
        "archived": repo.get("isArchived", False),
        "languages": languages,
        "topics": topics,
        "skills": skills,
        "readme_head": _readme_head(readme, readme_chars),
        "file_count": len(paths),
    }


def cv_texts(settings: Settings) -> dict[str, dict[str, str]]:
    out = {}
    for variant, rel in settings.cv_variants.items():
        path = settings.cv_path(variant)
        if not path.exists():
            log.warning("CV %s not found at %s", variant, path)
            continue
        text = "\n".join((page.extract_text() or "") for page in PdfReader(str(path)).pages)
        out[variant] = {"file": rel, "text": text.strip()}
    return out


def build(settings: Settings) -> dict[str, Any]:
    gh_cfg = settings.profile.get("github", {})
    owner = gh_cfg["user"]
    repos = [r for r in list_repos(owner) if gh_cfg.get("include_forks") or not r.get("isFork")]
    readme_chars = int(gh_cfg.get("readme_chars", 900))
    with ThreadPoolExecutor(max_workers=6) as pool:
        inspected = list(pool.map(lambda r: inspect_repo(owner, r, readme_chars), repos))
    inspected.sort(key=lambda r: r.get("pushed_at") or "", reverse=True)

    skills: dict[str, dict[str, Any]] = defaultdict(lambda: {"weight": 0.0, "public": [], "private_count": 0})
    lang_bytes: dict[str, int] = defaultdict(int)
    for r in inspected:
        w = _recency_weight(r["pushed_at"])
        for s in r["skills"]:
            skills[s]["weight"] = round(skills[s]["weight"] + w, 2)
            if r["private"]:
                skills[s]["private_count"] += 1
            else:
                skills[s]["public"].append(r["name"])
        for lang, b in r["languages"].items():
            lang_bytes[lang] += b

    profile = {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "github_user": owner,
        "candidate": settings.profile.get("candidate", {}),
        "repos": inspected,
        "private_repo_names": sorted(r["name"] for r in inspected if r["private"]),
        "skills": dict(sorted(skills.items(), key=lambda kv: -kv[1]["weight"])),
        "languages": dict(sorted(lang_bytes.items(), key=lambda kv: -kv[1])),
        "cvs": cv_texts(settings),
    }
    out_dir = settings.data_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "profile.json").write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "profile.md").write_text(render_markdown(profile), encoding="utf-8")
    return profile


def render_markdown(p: dict[str, Any]) -> str:
    c = p["candidate"]
    lines = [
        f"# Candidate profile: {c.get('full_name', '')}",
        f"_Generated {p['generated_at']} from github.com/{p['github_user']} (public + private repos) and the CV PDFs._",
        "",
        "## Rules for anything sent to employers (cover notes, form answers)",
        "- Use only facts from **CV facts** below and from **public** repositories.",
        "- Never name, link or describe a private repository. Private repos below are evidence that skills exist; nothing more.",
        f"- Blocked private repo names: {', '.join(p['private_repo_names']) or '(none)'}",
        "- Never claim a skill, title, year count or employer that is not in the CV facts.",
        "",
        "## Basics",
        f"- Home: {c.get('home_city', '')}, Israel. Experience: {c.get('years_experience', '?')} years.",
        f"- Contact: {c.get('email', '')}, {c.get('phone', '')}",
        "",
        "## Skill evidence from GitHub (weight = sum of repo recency; 1.0 = pushed in the last 6 months)",
        "| Skill | Weight | Public repos | Private repos |",
        "|---|---|---|---|",
    ]
    for skill, s in p["skills"].items():
        lines.append(f"| {skill} | {s['weight']} | {', '.join(s['public'][:6]) or '-'} | {s['private_count']} |")
    top_langs = ", ".join(f"{k} ({v // 1024} KB)" for k, v in list(p["languages"].items())[:8])
    lines += ["", f"Languages by code volume: {top_langs}", "", "## Public repositories"]
    for r in p["repos"]:
        if r["private"]:
            continue
        desc = r["description"] or (r["readme_head"].splitlines()[0] if r["readme_head"] else "")
        lines.append(f"- **{r['name']}** ({(r['pushed_at'] or '')[:10]}): {desc[:160]}. Skills: {', '.join(r['skills']) or '-'}")
    lines += ["", "## Private repositories: skill evidence only. NEVER name or describe these externally"]
    for r in p["repos"]:
        if not r["private"]:
            continue
        gist = re.sub(r"\s+", " ", r["readme_head"])[:300]
        lines.append(f"- [private] ({(r['pushed_at'] or '')[:10]}) skills: {', '.join(r['skills']) or '-'}. Internal gist: {gist}")
    lines += ["", "## CV facts (authoritative; outbound text may use these)"]
    for variant, cv in p["cvs"].items():
        lines += ["", f"### CV variant `{variant}` ({cv['file']})", "", cv["text"]]
    return "\n".join(lines) + "\n"


def load(settings: Settings) -> dict[str, Any]:
    path = settings.data_dir / "profile.json"
    if not path.exists():
        raise FileNotFoundError("data/profile.json missing. Run `uv run jobhunter profile build` first.")
    return json.loads(path.read_text(encoding="utf-8"))


def profile_path(settings: Settings) -> Path:
    return settings.data_dir / "profile.md"
