from __future__ import annotations

import pytest

from jobhunter.filters import Filters, normalize_company
from jobhunter.models import RawJob, State


@pytest.fixture(scope="module")
def f(settings):
    return Filters(settings)


@pytest.mark.parametrize(
    "company",
    ["AudioCodes", "AudioCodes Ltd.", "Audio Codes", "AUDIOCODES INC", "AudioCodes Israel", "אודיוקודס",
     "Alefy", "ALEFY TECH", "Alefy Technologies", "alefy-tech", "Alefy Ltd"],
)
def test_excluded_companies(f, company):
    assert f.excluded_company(company), company


@pytest.mark.parametrize("company", ["Audioburst", "Alef Education", "Aleph", "Codes.io", "Claroty", "Audiocure", "Wix"])
def test_lookalikes_not_excluded(f, company):
    assert f.excluded_company(company) is None, company


def test_excluded_domain(f):
    assert f.excluded_domain("https://careers.audiocodes.com/jobs/123")
    assert f.excluded_domain("https://www.comeet.com/jobs/claroty/1") is None


def test_agency_post_naming_client_is_excluded(f):
    desc = "For our client AudioCodes we are looking for a DevOps engineer"
    assert f.excluded_by_description("Ethosia", desc)
    # a product mention in an ordinary posting is fine
    assert f.excluded_by_description("Ribbon", "Experience with AudioCodes SBC devices is an advantage") is None


@pytest.mark.parametrize(
    "title,family",
    [
        ("Senior DevOps Engineer", "devops_platform"),
        ("DevSecOps Engineer", "devops_platform"),
        ("Site Reliability Engineer (SRE)", "devops_platform"),
        ("QA Automation Engineer", "qa_sdet"),
        ("Automation Engineer (Java)", "qa_sdet"),
        ("SDET", "qa_sdet"),
        ("AI Automation Engineer", "ai_agent"),
        ("Senior AI Engineer", "ai_agent"),
        ("Senior Software Engineer – AI Agents", "ai_agent"),
        ("GenAI Developer", "ai_agent"),
        ("Forward Deployed Engineer", "fde_solutions"),
        ("Solutions Engineer", "fde_solutions"),
        ("UAV Flight Test Engineer", "uav_aero"),
        ("Drone Systems Integration Engineer", "uav_aero"),
        ("Developer Productivity Engineer", "devex_tools"),
        ("Python Backend Engineer", "python_backend"),
        ("Platform Engineer", "devops_platform"),
    ],
)
def test_role_families(f, title, family):
    v = f.evaluate(RawJob(source="t", company="Acme", title=title, url="https://x.io/1"))
    assert v.state is State.CANDIDATE, (title, v.reason)
    assert v.role_family == family


@pytest.mark.parametrize(
    "title,level",
    [
        ("Embedded Software Engineer", None),
        ("Firmware Engineer", None),
        ("Account Executive", None),
        ("Java Developer", None),
        ("Senior Frontend Engineer", None),
        ("Data Scientist", None),
        ("DevOps Team Leader", "Manager"),
        ("NOC Engineer- Student Position", "Student"),
        ("Director of Platform Engineering", None),
        ("Product Manager, AI", None),
        ("Marketing Manager", None),
        ("Chef", None),
    ],
)
def test_dropped_titles(f, title, level):
    v = f.evaluate(RawJob(source="t", company="Acme", title=title, url="https://x.io/1", level=level))
    assert v.state is State.FILTERED_OUT, title


def test_uav_hardware_allowed(f):
    v = f.evaluate(RawJob(source="t", company="Acme", title="UAV Embedded Integration Engineer", url="https://x.io/1"))
    assert v.state is State.CANDIDATE and v.role_family == "uav_aero"


def test_generic_title_needs_python_in_description(f):
    base = dict(source="t", company="Acme", title="Senior Software Engineer", url="https://x.io/1")
    assert f.evaluate(RawJob(**base)).state is State.CANDIDATE  # no description yet: keep
    assert f.evaluate(RawJob(**base, description="We use Go and Rust")).state is State.FILTERED_OUT
    assert f.evaluate(RawJob(**base, description="Python, FastAPI, AWS")).state is State.DESCRIBED


def test_excluded_company_wins_over_good_title(f):
    v = f.evaluate(RawJob(source="t", company="AudioCodes", title="Senior DevOps Engineer", url="https://x.io/1"))
    assert v.state is State.FILTERED_OUT and v.reason.startswith("excluded company")


def test_prerank_orders_by_priority_and_route(f):
    ai = f.evaluate(RawJob(source="t", company="A", title="AI Engineer", url="https://www.comeet.com/jobs/a/1"))
    be = f.evaluate(RawJob(source="t", company="A", title="Backend Engineer", url="https://www.linkedin.com/jobs/view/123456/"))
    junior = f.evaluate(RawJob(source="t", company="A", title="Junior AI Engineer", url="https://www.comeet.com/jobs/a/2"))
    assert ai.prerank > be.prerank
    assert ai.prerank > junior.prerank


def test_normalize_company():
    assert normalize_company("AudioCodes Ltd.") == "audiocodes"
    assert normalize_company("Check Point Software Technologies") == "check point software"
