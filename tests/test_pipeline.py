from __future__ import annotations

from jobhunter import db
from jobhunter.filters import Filters
from jobhunter.models import DescriptionIn, RawJob, State
from jobhunter.pipeline import DiscoverReport, ingest_descriptions, upsert
from jobhunter.scoring import leaked_names, write_scores


def _add(conn, settings, **kw):
    report = DiscoverReport()
    job = RawJob(**{"source": "techmap", "company": "Acme", "title": "DevOps Engineer", "url": "https://www.linkedin.com/jobs/view/123456/", **kw})
    upsert(conn, Filters(settings), job, settings, report)
    conn.commit()
    return report


def _score(job_id, **kw):
    return {
        "job_id": job_id, "fit": 85, "role_family": "devops_platform", "cv_variant": "devops", "seniority_ok": True,
        "location_note": "hybrid TLV", "must_have_gaps": [], "why": "Strong CI/CD match.",
        "cover_note": "I build CI/CD pipelines with GitHub Actions, Docker and Kubernetes.", **kw,
    }


def test_excluded_company_is_stored_as_filtered_out(conn, settings):
    r = _add(conn, settings, company="AudioCodes Ltd", title="Automation Engineer")
    assert r.excluded and r.states["filtered_out"] == 1
    row = conn.execute("SELECT state, state_reason FROM jobs").fetchone()
    assert row["state"] == "filtered_out" and row["state_reason"].startswith("excluded company: AudioCodes")


def test_same_url_is_not_inserted_twice(conn, settings):
    _add(conn, settings)
    r = _add(conn, settings, url="https://il.linkedin.com/jobs/view/devops-engineer-at-acme-123456?utm_source=techmap")
    assert r.new == 0 and r.updated == 1
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1


def test_duplicate_title_under_new_url_upgrades_linkedin_row(conn, settings):
    _add(conn, settings)
    _add(conn, settings, source="comeet", url="https://www.comeet.com/jobs/acme/1", description="Python and Kubernetes")
    rows = conn.execute("SELECT id, state, state_reason, apply_url FROM jobs ORDER BY id").fetchall()
    assert rows[0]["apply_url"] == "https://www.comeet.com/jobs/acme/1"
    assert rows[0]["state"] == "described"
    assert rows[1]["state"] == "filtered_out" and rows[1]["state_reason"] == "duplicate of #1"


def test_ingest_linkedin_description_and_agency_exclusion(conn, settings):
    _add(conn, settings)
    _add(conn, settings, company="Ethosia", title="Platform Engineer", url="https://www.linkedin.com/jobs/view/999999/")
    out = ingest_descriptions(conn, settings, [
        DescriptionIn(id=1, description="Kubernetes, Python", apply_type="external", apply_url="https://acme.com/apply"),
        DescriptionIn(id=2, description="Our client AudioCodes is hiring", apply_type="easy_apply"),
    ])
    assert out == ["#1: described", "#2: filtered_out"]
    assert db.get_job(conn, 1)["apply_type"] == "external"


def test_score_write_validation_and_leak_check(conn, settings, profile):
    _add(conn, settings)
    ingest_descriptions(conn, settings, [DescriptionIn(id=1, description="Kubernetes")])
    ok, errors = write_scores(conn, [
        _score(1, cover_note="I built Windman, an aviation app."),
        _score(1, fit=120),
        _score(1, cv_variant="nope"),
    ], settings, profile)
    assert ok == 0 and len(errors) == 3
    assert "private repo" in errors[0] and "fit" in errors[1] and "cv_variant" in errors[2]
    ok, errors = write_scores(conn, [_score(1, cover_note="I follow industry trends and automate CI/CD.")], settings, profile)
    assert ok == 1 and not errors
    assert db.get_job(conn, 1)["state"] == State.SCORED.value


def test_auto_approve_respects_threshold_easy_apply_and_caps(conn, settings, profile):
    from jobhunter.scoring import auto_approve

    for i, (company, fit, apply_type) in enumerate(
        [("Acme", 90, "external"), ("Acme", 88, "external"), ("Acme", 87, "external"),
         ("Beta", 95, "easy_apply"), ("Gamma", 70, "external")], start=1
    ):
        _add(conn, settings, company=company, title=f"DevOps Engineer {i}", url=f"https://www.linkedin.com/jobs/view/{100000 + i}/")
        ingest_descriptions(conn, settings, [DescriptionIn(id=i, description="K8s", apply_type=apply_type, apply_url="https://x.io/a")])
        write_scores(conn, [_score(i, fit=fit)], settings, profile)
    approved, notes = auto_approve(conn, settings)
    ids = [r["id"] for r in approved]
    assert ids == [1, 2]                        # 3rd Acme job blocked by the 2-per-company cap
    assert db.get_job(conn, 4)["state"] == "scored"   # Easy Apply never auto-approved
    assert db.get_job(conn, 5)["state"] == "scored"   # below min_fit
    assert any("Easy Apply" in n for n in notes)
    # running again the same day approves nothing new (caps hold)
    assert auto_approve(conn, settings)[0] == []


def test_leaked_names_variants():
    names = ["app-harness", "DroneRobotics", "windman"]
    assert leaked_names("see my App Harness project", names) == ["app-harness"]
    assert leaked_names("droneRobotics repo", names) == ["DroneRobotics"]
    assert leaked_names("windmanagement", names) == []
