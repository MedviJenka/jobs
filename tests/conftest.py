from __future__ import annotations

import json
from pathlib import Path

import pytest

from jobhunter import db
from jobhunter.config import CONFIG_DIR, ROOT, load_settings


@pytest.fixture(scope="session")
def settings():
    return load_settings(CONFIG_DIR, ROOT)


@pytest.fixture
def conn(tmp_path: Path):
    c = db.connect(tmp_path / "jobs.db")
    yield c
    c.close()


@pytest.fixture
def profile():
    return {"private_repo_names": ["windman", "app-harness", "trends", "todo", "speach", "DroneRobotics"]}


def write_json(path: Path, obj) -> Path:
    path.write_text(json.dumps(obj), encoding="utf-8")
    return path
