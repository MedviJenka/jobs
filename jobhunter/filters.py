"""Deterministic filters: excluded companies, levels, role families, pre-rank."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from rapidfuzz import fuzz

from .config import Settings
from .models import RawJob, State, Verdict
from .urls import detect_ats, host

_COMPANY_SUFFIXES = {
    "ltd", "inc", "llc", "limited", "corp", "corporation", "co", "company", "technologies",
    "technology", "tech", "group", "israel", "il", "bv", "gmbh", "plc", "holdings", "labs",
    "בעמ", "בע", "מ",
}
_FUZZY_MIN = 90
_PREFIX_MIN_LEN = 5


def normalize_company(name: str) -> str:
    s = unicodedata.normalize("NFKC", name or "").lower()
    s = re.sub(r"[^\w\s]", " ", s).replace("_", " ")
    tokens = [t for t in s.split() if t not in _COMPANY_SUFFIXES]
    return " ".join(tokens) or " ".join(s.split())


def _compact(s: str) -> str:
    return normalize_company(s).replace(" ", "")


@dataclass(frozen=True)
class _Excluded:
    name: str
    compact_aliases: tuple[str, ...]
    hebrew_aliases: tuple[str, ...]
    domains: tuple[str, ...]
    mention: re.Pattern[str]


@dataclass(frozen=True)
class _Rule:
    family: str
    pattern: re.Pattern[str]
    requires_description: re.Pattern[str] | None


class Filters:
    def __init__(self, settings: Settings):
        self.settings = settings
        ex = settings.exclusions
        self.excluded: list[_Excluded] = []
        for entry in ex.get("companies", []):
            aliases = [entry["name"], *entry.get("aliases", [])]
            compact = tuple(sorted({_compact(a) for a in aliases if _compact(a)}))
            words = sorted({re.escape(a.lower()) for a in aliases + entry.get("hebrew_aliases", [])}, key=len, reverse=True)
            self.excluded.append(
                _Excluded(
                    name=entry["name"],
                    compact_aliases=compact,
                    hebrew_aliases=tuple(normalize_company(h) for h in entry.get("hebrew_aliases", [])),
                    domains=tuple(d.lower() for d in entry.get("domains", []) if d),
                    mention=re.compile(r"(?<!\w)(" + "|".join(words) + r")(?!\w)", re.IGNORECASE),
                )
            )
        self.agency = re.compile("|".join(f"(?:{p})" for p in ex.get("agency_patterns", [])) or r"(?!x)x", re.I)

        roles = settings.roles
        self.rules = [
            _Rule(
                family=r["family"],
                pattern=re.compile(r["pattern"], re.I),
                requires_description=re.compile(r["requires_description"], re.I) if r.get("requires_description") else None,
            )
            for r in roles.get("rules", [])
        ]
        self.exclude_always = [re.compile(p, re.I) for p in roles.get("exclude_always", [])]
        self.exclude_tech = [re.compile(p, re.I) for p in roles.get("exclude_tech", [])]
        levels = roles.get("levels", {})
        self.drop_levels = {lvl.lower() for lvl in levels.get("drop", [])}
        self.junior = re.compile(levels.get("junior_pattern", r"(?!x)x"), re.I)
        self.junior_penalty = float(levels.get("junior_penalty", 0.15))
        self.keywords = {k.lower(): float(v) for k, v in roles.get("prerank_keywords", {}).items()}
        self.south = [c.lower() for c in settings.profile.get("location", {}).get("south_cities", [])]

    # ---- exclusions -------------------------------------------------------------------------
    def excluded_company(self, company: str) -> str | None:
        norm = normalize_company(company)
        compact = norm.replace(" ", "")
        if not compact:
            return None
        for ex in self.excluded:
            if norm in ex.hebrew_aliases:
                return f"excluded company: {ex.name} (matched '{company}')"
            for alias in ex.compact_aliases:
                if (
                    compact == alias
                    or (len(alias) >= _PREFIX_MIN_LEN and compact.startswith(alias))
                    or fuzz.ratio(compact, alias) >= _FUZZY_MIN
                ):
                    return f"excluded company: {ex.name} (matched '{company}')"
        return None

    def excluded_domain(self, *urls: str | None) -> str | None:
        for url in urls:
            h = host(url)
            for ex in self.excluded:
                for d in ex.domains:
                    if h == d or h.endswith("." + d):
                        return f"excluded company: {ex.name} (domain {h})"
        return None

    def excluded_by_description(self, company: str, description: str | None) -> str | None:
        """An agency posting "for our client AudioCodes", or any posting that names the client."""
        if not description:
            return None
        for ex in self.excluded:
            for m in ex.mention.finditer(description):
                window = description[max(0, m.start() - 80): m.end() + 80].lower()
                if self.agency.search(company or "") or re.search(r"client|לקוח|on behalf|עבור", window):
                    return f"excluded company: {ex.name} (named as the client in the description)"
        return None

    def exclusion_reason(self, job: RawJob) -> str | None:
        return (
            self.excluded_company(job.company)
            or self.excluded_domain(job.url, job.apply_url)
            or self.excluded_by_description(job.company, job.description)
        )

    # ---- titles and levels ------------------------------------------------------------------
    def classify(self, title: str) -> tuple[str | None, _Rule | None]:
        for rule in self.rules:
            if rule.pattern.search(title):
                return rule.family, rule
        return None, None

    def title_drop_reason(self, title: str, family: str | None) -> str | None:
        for p in self.exclude_always:
            if p.search(title):
                return f"title excluded ({p.pattern[:40]})"
        if family != "uav_aero":
            for p in self.exclude_tech:
                if p.search(title):
                    return "title excluded (hardware/chip role)"
        return None

    def description_requirement_fails(self, title: str, description: str | None) -> bool:
        """True if the matched rule needs a keyword in the description and it isn't there."""
        _, rule = self.classify(title)
        if not rule or not rule.requires_description or description is None:
            return False
        return not rule.requires_description.search(description)

    # ---- pre-rank -----------------------------------------------------------------------------
    def prerank(self, job: RawJob, family: str) -> float:
        score = float(self.settings.families.get(family, {}).get("priority", 0.5))
        title = job.title.lower()
        score += min(0.15, sum(w for k, w in self.keywords.items() if k in title))
        place = f"{job.city or ''} {job.workplace or ''}".lower()
        if any(c in place for c in self.south) or "remote" in place:
            score += 0.05
        if self.junior.search(job.title):
            score -= self.junior_penalty
        if detect_ats(job.apply_url or job.url) in {"comeet", "lever", "greenhouse"}:
            score += 0.05  # direct application page: no LinkedIn needed
        return round(max(0.0, min(score, 1.3)), 3)

    # ---- full verdict ------------------------------------------------------------------------
    def evaluate(self, job: RawJob) -> Verdict:
        reason = self.exclusion_reason(job)
        if reason:
            return Verdict(state=State.FILTERED_OUT, reason=reason)
        if job.level and job.level.strip().lower() in self.drop_levels:
            return Verdict(state=State.FILTERED_OUT, reason=f"level {job.level}")
        family, _ = self.classify(job.title)
        drop = self.title_drop_reason(job.title, family)
        if drop:
            return Verdict(state=State.FILTERED_OUT, reason=drop, role_family=family)
        if not family:
            return Verdict(state=State.FILTERED_OUT, reason="no target role family in title")
        if self.description_requirement_fails(job.title, job.description):
            return Verdict(state=State.FILTERED_OUT, reason="generic title; description has no Python", role_family=family)
        state = State.DESCRIBED if job.description else State.CANDIDATE
        return Verdict(state=state, role_family=family, prerank=self.prerank(job, family))
