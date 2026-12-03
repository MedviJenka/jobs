"""Public job-board endpoints: Comeet company pages, Greenhouse and Lever APIs, plus single-job description fetchers."""

from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

from ..models import RawJob
from ..text import html_to_text
from ..urls import detect_ats

log = logging.getLogger(__name__)

_ISRAEL = re.compile(
    r"israel|\bisr\b|tel[- ]?aviv|\btlv\b|herzliy?a|haifa|jerusalem|petah|petach|ramat[- ]gan|netanya|"
    r"be'?er[- ]?sheva|beersheba|ra'?anana|rehovot|yokneam|caesarea|hod hasharon|kfar saba|rosh ha'?ayin|ashdod|"
    r"ashkelon|kiryat|modi'?in|airport city|\blod\b|rishon|holon|bnei brak|givatayim|or yehuda|yavne|matam|"
    r"ישראל|תל אביב|הרצליה|חיפה|ירושלים|פתח תקווה|רמת גן|נתניה|באר שבע|רעננה|רחובות|יקנעם|אשדוד|אשקלון",
    re.I,
)
_JS_VAR = r"{name}\s*=\s*(\{{.*?\}}|\[.*?\]);\s*\n"


def is_israel(*parts: str | None) -> bool:
    return any(p and _ISRAEL.search(p) for p in parts)


def _js_json(page: str, name: str) -> Any:
    m = re.search(_JS_VAR.format(name=name), page, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError:
        return None


# ---- Comeet ---------------------------------------------------------------------------------------
def _comeet_description(position: dict[str, Any]) -> str:
    details = (position.get("custom_fields") or {}).get("details") or []
    parts = []
    for d in details:
        value = html_to_text(d.get("value"))
        if value:
            parts.append(f"{d.get('name', '')}:\n{value}" if d.get("name") else value)
    return "\n\n".join(parts)


def _comeet_location(position: dict[str, Any]) -> tuple[str | None, str | None]:
    loc = position.get("location") or {}
    return loc.get("city") or loc.get("name"), loc.get("country")


def comeet_position_to_job(position: dict[str, Any], company: str) -> RawJob | None:
    url = position.get("url_comeet_hosted_page") or position.get("url_active_page")
    if not url or position.get("is_internal"):
        return None
    city, country = _comeet_location(position)
    if country and country.upper() != "IL" and not is_israel(city):
        return None
    li = position.get("linkedin_job_posting_id")
    return RawJob(
        source="comeet",
        company=company,
        title=position.get("name", "").strip(),
        url=url,
        city=city,
        workplace=position.get("workplace_type"),
        description=_comeet_description(position) or None,
        apply_url=url,
        linkedin_id=str(li) if li else None,
    )


def fetch_comeet_company(client: httpx.Client, comeet_id: str, company: str) -> list[RawJob]:
    r = client.get(f"https://www.comeet.com/jobs/{comeet_id}")
    if r.status_code != 200:
        return []
    positions = _js_json(r.text, "COMPANY_POSITIONS_DATA") or []
    return [j for p in positions if (j := comeet_position_to_job(p, company))]


def fetch_comeet_position(client: httpx.Client, url: str) -> dict[str, Any] | None:
    r = client.get(url)
    if r.status_code != 200:
        return {"closed": True} if r.status_code in (404, 410) else None
    pos = _js_json(r.text, "POSITION_DATA")
    if not pos:
        return None
    city, _ = _comeet_location(pos)
    return {
        "description": _comeet_description(pos),
        "workplace": pos.get("workplace_type"),
        "city": city,
        "apply_url": pos.get("url_comeet_hosted_page") or url,
    }


# ---- Greenhouse -----------------------------------------------------------------------------------
def fetch_greenhouse_board(client: httpx.Client, token: str, company: str) -> list[RawJob]:
    r = client.get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs", params={"content": "true"})
    if r.status_code != 200:
        return []
    jobs = []
    for j in r.json().get("jobs", []):
        loc = (j.get("location") or {}).get("name", "")
        offices = " ".join(o.get("name", "") + " " + (o.get("location") or "") for o in j.get("offices", []))
        if not is_israel(loc, offices):
            continue
        jobs.append(
            RawJob(
                source="greenhouse",
                company=company,
                title=j.get("title", "").strip(),
                url=j.get("absolute_url", ""),
                city=loc,
                description=html_to_text(j.get("content")) or None,
                apply_url=j.get("absolute_url"),
            )
        )
    return [j for j in jobs if j.url]


def fetch_greenhouse_job(client: httpx.Client, url: str) -> dict[str, Any] | None:
    m = re.search(r"greenhouse\.io/(?:embed/job_app\?for=)?([\w-]+)/jobs/(\d+)", url) or re.search(
        r"for=([\w-]+).*?token=(\d+)", url
    )
    if not m:
        return None
    r = client.get(f"https://boards-api.greenhouse.io/v1/boards/{m.group(1)}/jobs/{m.group(2)}")
    if r.status_code != 200:
        return {"closed": True} if r.status_code == 404 else None
    j = r.json()
    return {"description": html_to_text(j.get("content")), "city": (j.get("location") or {}).get("name"), "apply_url": url}


# ---- Lever ----------------------------------------------------------------------------------------
def _lever_description(p: dict[str, Any]) -> str:
    parts = [p.get("descriptionPlain") or ""]
    for lst in p.get("lists", []):
        parts.append(f"{lst.get('text', '')}:\n{html_to_text(lst.get('content'))}")
    parts.append(p.get("additionalPlain") or "")
    return "\n\n".join(x.strip() for x in parts if x and x.strip())


def lever_posting_to_job(p: dict[str, Any], company: str) -> RawJob | None:
    cats = p.get("categories") or {}
    loc = cats.get("location") or ""
    all_locs = " ".join(cats.get("allLocations") or [])
    if (p.get("country") or "").upper() != "IL" and not is_israel(loc, all_locs):
        return None
    return RawJob(
        source="lever",
        company=company,
        title=p.get("text", "").strip(),
        url=p.get("hostedUrl", ""),
        city=loc,
        workplace=p.get("workplaceType"),
        description=_lever_description(p) or None,
        apply_url=p.get("applyUrl") or p.get("hostedUrl"),
    )


def fetch_lever_board(client: httpx.Client, lever_id: str, company: str) -> list[RawJob]:
    r = client.get(f"https://api.lever.co/v0/postings/{lever_id}", params={"mode": "json"})
    if r.status_code != 200:
        return []
    return [j for p in r.json() if (j := lever_posting_to_job(p, company)) and j.url]


def fetch_lever_job(client: httpx.Client, url: str) -> dict[str, Any] | None:
    m = re.search(r"jobs\.lever\.co/([^/]+)/([0-9a-f-]{36})", url)
    if not m:
        return None
    r = client.get(f"https://api.lever.co/v0/postings/{m.group(1)}/{m.group(2)}", params={"mode": "json"})
    if r.status_code != 200:
        return {"closed": True} if r.status_code == 404 else None
    p = r.json()
    return {
        "description": _lever_description(p),
        "workplace": p.get("workplaceType"),
        "city": (p.get("categories") or {}).get("location"),
        "apply_url": p.get("applyUrl") or p.get("hostedUrl"),
    }


# ---- generic --------------------------------------------------------------------------------------
def fetch_ldjson_job(client: httpx.Client, url: str) -> dict[str, Any] | None:
    r = client.get(url)
    if r.status_code != 200:
        return {"closed": True} if r.status_code in (404, 410) else None
    for block in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', r.text, re.S | re.I):
        try:
            data = json.loads(block.strip())
        except json.JSONDecodeError:
            continue
        for item in data if isinstance(data, list) else [data]:
            if isinstance(item, dict) and item.get("@type") == "JobPosting":
                return {"description": html_to_text(item.get("description")), "apply_url": url}
    return None


def fetch_description(client: httpx.Client, url: str) -> dict[str, Any] | None:
    """Description and metadata for one job URL without a browser. None = unknown, {'closed': True} = gone."""
    ats = detect_ats(url)
    if ats == "linkedin":
        return None  # read in the browser by Claude (Playwright MCP)
    if ats == "comeet":
        return fetch_comeet_position(client, url)
    if ats == "lever":
        return fetch_lever_job(client, url)
    if ats == "greenhouse":
        return fetch_greenhouse_job(client, url)
    return fetch_ldjson_job(client, url)


# ---- all boards -----------------------------------------------------------------------------------
def fetch_boards(client: httpx.Client, companies: list[dict[str, Any]], workers: int = 6) -> list[RawJob]:
    def one(c: dict[str, Any]) -> list[RawJob]:
        name = c.get("name", "")
        out: list[RawJob] = []
        try:
            if c.get("comeetId"):
                out += fetch_comeet_company(client, c["comeetId"], name)
            if c.get("greenhouseId"):
                out += fetch_greenhouse_board(client, c["greenhouseId"], name)
            if c.get("leverId"):
                out += fetch_lever_board(client, c["leverId"], name)
        except (httpx.HTTPError, ValueError) as e:
            log.warning("board fetch failed for %s: %s", name, e)
        return out

    with ThreadPoolExecutor(max_workers=workers) as pool:
        return [job for batch in pool.map(one, companies) for job in batch]
