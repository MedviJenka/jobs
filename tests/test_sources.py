from __future__ import annotations

from jobhunter.pipeline import merge_sources
from jobhunter.sources import ats
from jobhunter.sources.techmap import parse_csv
from jobhunter.text import html_to_text
from jobhunter.urls import canonical_url, detect_ats, linkedin_job_id

CSV = (
    '﻿"company","category","size","title","level","city","url","updated"\n'
    '"Claroty","Cybersecurity","l","DevOps Engineer","Engineer","תל אביב-יפו","https://www.comeet.com/jobs/Claroty/F2.004/devops-engineer/D5.076?utm_source=techmap&utm_medium=csv","2026-12-01"\n'
    '"AudioCodes","Telecom","l","Automation Engineer","Engineer","לוד","https://il.linkedin.com/jobs/view/automation-engineer-at-audiocodes-4483563599?utm_source=techmap","2026-12-02"\n'
    '"","x","s","no company","Engineer","","https://x.io",""\n'
)


def test_parse_csv_handles_bom_and_skips_incomplete_rows():
    jobs = parse_csv(CSV, "devops")
    assert [j.company for j in jobs] == ["Claroty", "AudioCodes"]
    assert jobs[1].linkedin_id == "4483563599"
    assert jobs[0].category == "devops"


def test_canonical_urls():
    assert (
        canonical_url("https://il.linkedin.com/jobs/view/senior-ai-at-duve-4483563599?utm_source=techmap&trk=x")
        == "https://www.linkedin.com/jobs/view/4483563599/"
    )
    assert (
        canonical_url("https://www.comeet.com/jobs/Claroty/F2.004/devops-engineer/D5.076/?utm_source=techmap&utm_term=apply")
        == "https://www.comeet.com/jobs/Claroty/F2.004/devops-engineer/D5.076"
    )
    assert canonical_url("https://jobs.lever.co/CYE/abc?lever-source=x&keep=1") == "https://jobs.lever.co/CYE/abc?keep=1"


def test_detect_ats():
    assert detect_ats("https://il.linkedin.com/jobs/view/1") == "linkedin"
    assert detect_ats("https://www.comeet.com/jobs/x") == "comeet"
    assert detect_ats("https://jobs.lever.co/x/y") == "lever"
    assert detect_ats("https://boards.greenhouse.io/x/jobs/1") == "greenhouse"
    assert detect_ats("https://acme.wd3.myworkdayjobs.com/x") == "workday"
    assert linkedin_job_id("https://www.linkedin.com/jobs/view/4483563599/") == "4483563599"


def test_html_to_text_and_greenhouse_escaping():
    assert html_to_text("<p>Hello&nbsp;<b>world</b></p><ul><li>Python</li><li>K8s</li></ul>") == "Hello world\n\n- Python\n- K8s"
    assert "Python" in html_to_text("&lt;p&gt;Python&lt;/p&gt;")


def test_role_excerpt_skips_company_boilerplate():
    from jobhunter.text import role_excerpt

    desc = "About us\n" + "We are great. " * 200 + "\nResponsibilities:\n- Build agents\n" + "x " * 50 + "\nRequirements:\n- Python\n"
    out = role_excerpt(desc, 400)
    assert out.startswith("Responsibilities") and "Requirements" in out and "We are great" not in out
    assert role_excerpt("short", 400) == "short"


def test_comeet_position_parsing():
    pos = {
        "name": "DevOps Engineer",
        "url_comeet_hosted_page": "https://www.comeet.com/jobs/Claroty/F2.004/devops-engineer/D5.076",
        "location": {"city": "Tel Aviv", "country": "IL"},
        "workplace_type": "Hybrid",
        "linkedin_job_posting_id": 4483563599,
        "custom_fields": {"details": [{"name": "Description", "value": "<p>K8s and Python</p>"}]},
    }
    job = ats.comeet_position_to_job(pos, "Claroty")
    assert job and job.linkedin_id == "4483563599" and "K8s and Python" in job.description
    assert ats.comeet_position_to_job({**pos, "location": {"city": "Boston", "country": "US"}}, "Claroty") is None


def test_lever_israel_filter():
    p = {"text": "AI Engineer", "hostedUrl": "https://jobs.lever.co/CYE/1", "country": "IL", "categories": {"location": "Herzliya"}}
    assert ats.lever_posting_to_job(p, "CYE")
    assert ats.lever_posting_to_job({**p, "country": "US", "categories": {"location": "Chicago, IL"}}, "CYE") is None


def test_merge_prefers_board_twin():
    board = ats.comeet_position_to_job(
        {"name": "DevOps Engineer", "url_comeet_hosted_page": "https://www.comeet.com/jobs/a/1", "location": {"country": "IL"},
         "linkedin_job_posting_id": "111111"}, "Acme")
    csv = parse_csv(
        '"company","category","size","title","level","city","url","updated"\n'
        '"Acme","x","s","DevOps Engineer","Engineer","","https://il.linkedin.com/jobs/view/devops-111111",""\n'
        '"Acme","x","s","SRE","Engineer","","https://il.linkedin.com/jobs/view/sre-222222",""\n',
        "devops",
    )
    merged = merge_sources([board], csv)
    assert [j.source for j in merged] == ["comeet", "techmap"]
    assert merged[0].level == "Engineer"
