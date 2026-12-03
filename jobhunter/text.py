from __future__ import annotations

import html
import re
import unicodedata

_BLOCK_TAGS = re.compile(r"(?i)<\s*(br|/p|/div|/h[1-6]|/tr|/ul|/ol)\s*/?>")
_LI_TAG = re.compile(r"(?i)<\s*li[^>]*>")
_TAG = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"[ \t ]+")
_BLANK_LINES = re.compile(r"\n\s*\n+")


def html_to_text(s: str | None) -> str:
    if not s:
        return ""
    s = html.unescape(s) if "&lt;" in s else s  # Greenhouse double-escapes its HTML
    s = _BLOCK_TAGS.sub("\n", s)
    s = _LI_TAG.sub("\n- ", s)
    s = _TAG.sub("", s)
    s = html.unescape(s)
    s = _SPACES.sub(" ", s)
    s = "\n".join(line.strip() for line in s.splitlines())
    return _BLANK_LINES.sub("\n\n", s).strip()


def normalize_title(title: str) -> str:
    s = unicodedata.normalize("NFKC", title).lower()
    s = re.sub(r"[^\w+#]+", " ", s)
    return " ".join(s.split())


_ROLE_HEADING = re.compile(
    r"^\W*(responsibilities|what you('| wi)ll (do|be doing)|the role|about the (role|position)|"
    r"what you('ll)? actually be doing|תיאור התפקיד|תחומי אחריות)", re.I | re.M,
)
_REQ_HEADING = re.compile(
    r"^\W*(requirements|qualifications|what you('ll)? bring|what we('re| are) looking for|who you are|"
    r"you have|about you|must have|skills|דרישות)", re.I | re.M,
)


def role_excerpt(s: str | None, n: int) -> str:
    """Up to n chars of the role and requirements sections, skipping the company boilerplate."""
    if not s or len(s) <= n:
        return s or ""
    role, req = _ROLE_HEADING.search(s), _REQ_HEADING.search(s)
    start = role.start() if role else req.start() if req else 0
    if req and req.start() > start + n - 300:   # requirements would be cut off: take half of each
        half = n // 2
        return truncate(s[start:start + half], half) + "\n…\n" + truncate(s[req.start():], half)
    return truncate(s[start:], n)


def truncate(s: str | None, n: int) -> str:
    if not s:
        return ""
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"
