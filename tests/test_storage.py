from __future__ import annotations

from jobhunter import db
from jobhunter.filters import Filters
from jobhunter.models import RawJob
from jobhunter.pipeline import DiscoverReport, upsert


def _add(conn, settings, url, title="DevOps Engineer", known=None, seen=None):
    job = RawJob(source="techmap", company="Acme", title=title, url=url)
    upsert(conn, Filters(settings), job, settings, DiscoverReport(), known, seen)
    conn.commit()


def _sent(conn, job_id):
    conn.execute(
        "INSERT INTO applications(job_id, status, company_norm, cv_variant, created_at) VALUES (?,?,?,?,?)",
        (job_id, "applied", "acme", "devops", db.now()),
    )
    conn.commit()


def test_already_sent_catches_same_job_and_reposts(conn, settings):
    _add(conn, settings, "https://www.linkedin.com/jobs/view/1/")
    assert db.already_sent(conn, 1, "acme", "devops engineer") is None
    _sent(conn, 1)
    row = db.get_job(conn, 1)
    assert db.already_sent(conn, 1, row["company_norm"], row["title_norm"])["job_id"] == 1
    # A repost of the same title at the same company under a new id is also blocked.
    assert db.already_sent(conn, 999, row["company_norm"], row["title_norm"])["job_id"] == 1
    assert db.already_sent(conn, 999, row["company_norm"], "something else") is None
    assert [r["job_id"] for r in db.sent_applications(conn, row["company_norm"])] == [1]


def test_batched_upsert_matches_per_job_upsert(conn, settings):
    _add(conn, settings, "https://www.linkedin.com/jobs/view/1/")
    known, seen = db.known_jobs(conn), []
    _add(conn, settings, "https://www.linkedin.com/jobs/view/1/", known=known, seen=seen)
    _add(conn, settings, "https://www.linkedin.com/jobs/view/2/", title="SRE", known=known, seen=seen)
    _add(conn, settings, "https://www.linkedin.com/jobs/view/2/", title="SRE", known=known, seen=seen)  # same run twice
    db.touch_last_seen(conn, seen, "2099-01-01T00:00:00+00:00")
    assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 2
    assert seen == [1, 2]
    assert db.get_job(conn, 1)["last_seen"].startswith("2099")


def test_pg_helpers():
    assert db._to_pg("SELECT * FROM t WHERE a = ? AND b LIKE 'x%'") == "SELECT * FROM t WHERE a = %s AND b LIKE 'x%%'"
    cls = type("Row", (db.Row,), {"_keys": ("state", "n")})
    r = cls(("scored", 3))
    assert r["state"] == "scored" and r[1] == 3 and dict(r) == {"state": "scored", "n": 3}
    assert dict([r]) == {"scored": 3}
    state, n = r
    assert (state, n) == ("scored", 3)


def test_slash_titles_dedupe():
    from jobhunter.text import normalize_title

    assert normalize_title("QA / E2E engineer") == normalize_title("QA E2E Engineer") == "qa e2e engineer"
    assert normalize_title("C++ / C# Developer") == "c++ c# developer"


def test_already_sent_catches_near_identical_titles(conn, settings):
    _add(conn, settings, "https://www.linkedin.com/jobs/view/1/", title="Senior Software Architect, AI Network")
    _sent(conn, 1)
    company = db.get_job(conn, 1)["company_norm"]
    assert db.already_sent(conn, 2, company, "senior software architect ai networking")["job_id"] == 1
    assert db.already_sent(conn, 2, company, "senior c++ software engineer") is None
    assert db.already_sent(conn, 2, "other co", "senior software architect ai network") is None
