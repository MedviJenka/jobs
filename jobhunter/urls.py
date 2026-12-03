from __future__ import annotations

import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_LINKEDIN_JOB = re.compile(r"linkedin\.com/jobs/view/(?:[^/?#]*?-)?(\d{6,})")
_TRACKING_KEYS = {"ref", "src", "source", "trk", "refid", "trackingid", "gh_src", "lever-source", "lever-origin"}

ATS_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("linkedin", re.compile(r"(^|\.)linkedin\.com$")),
    ("comeet", re.compile(r"(^|\.)comeet\.(com|co)$")),
    ("lever", re.compile(r"(^|\.)lever\.co$")),
    ("greenhouse", re.compile(r"(^|\.)greenhouse\.io$")),
    ("workday", re.compile(r"myworkdayjobs\.com$|workday\.com$")),
    ("smartrecruiters", re.compile(r"smartrecruiters\.com$")),
    ("ashby", re.compile(r"ashbyhq\.com$")),
    ("workable", re.compile(r"workable\.com$")),
    ("breezy", re.compile(r"breezy\.hr$")),
]

# Sites that make you create an account before applying. /job-apply marks these needs_manual.
ACCOUNT_REQUIRED_ATS = {"workday", "smartrecruiters"}


def linkedin_job_id(url: str) -> str | None:
    m = _LINKEDIN_JOB.search(url or "")
    return m.group(1) if m else None


def canonical_url(url: str) -> str:
    url = url.strip()
    li = linkedin_job_id(url)
    if li:
        return f"https://www.linkedin.com/jobs/view/{li}/"
    p = urlsplit(url)
    query = [
        (k, v)
        for k, v in parse_qsl(p.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_KEYS
    ]
    path = p.path.rstrip("/") or "/"
    return urlunsplit(((p.scheme or "https").lower(), p.netloc.lower(), path, urlencode(query), ""))


def host(url: str | None) -> str:
    if not url:
        return ""
    h = urlsplit(url).netloc.lower()
    return h.split("@")[-1].split(":")[0]


def detect_ats(url: str | None) -> str:
    h = host(url)
    for name, pattern in ATS_PATTERNS:
        if pattern.search(h):
            return name
    return "other" if h else "unknown"
