from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(os.environ.get("JOBHUNTER_ROOT") or Path(__file__).resolve().parents[1])
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"


def load_dotenv(path: Path = ROOT / ".env") -> None:
    """Minimal .env reader: KEY=VALUE lines; real environment variables win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_dotenv()


def load_yaml(path: Path) -> dict[str, Any]:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


@dataclass(frozen=True)
class Settings:
    profile: dict[str, Any]
    roles: dict[str, Any]
    exclusions: dict[str, Any]
    root: Path = field(default=ROOT)

    @property
    def limits(self) -> dict[str, Any]:
        return self.profile.get("limits", {})

    @property
    def scoring(self) -> dict[str, Any]:
        return self.profile.get("scoring", {})

    @property
    def cv_variants(self) -> dict[str, str]:
        return self.profile.get("cvs", {})

    def cv_path(self, variant: str) -> Path:
        return (self.root / self.cv_variants[variant]).resolve()

    @property
    def families(self) -> dict[str, dict[str, Any]]:
        return self.roles.get("families", {})

    @property
    def data_dir(self) -> Path:
        return self.root / "data"


def load_settings(config_dir: Path = CONFIG_DIR, root: Path = ROOT) -> Settings:
    return Settings(
        profile=load_yaml(config_dir / "profile.yaml"),
        roles=load_yaml(config_dir / "roles.yaml"),
        exclusions=load_yaml(config_dir / "exclusions.yaml"),
        root=root,
    )


@lru_cache(maxsize=1)
def settings() -> Settings:
    return load_settings()


def db_path() -> Path:
    """The old local SQLite file (used by tests, `JOBHUNTER_DB=...`, and as the migration source)."""
    return Path(os.environ.get("JOBHUNTER_DB") or DATA_DIR / "jobs.db")


class DatabaseNotConfigured(RuntimeError):
    pass


def database_target() -> str | Path:
    """Where state lives. Supabase Postgres by default; a local SQLite file only when JOBHUNTER_DB is set.

    There is deliberately no silent fallback to SQLite: two stores would mean two lists of sent CVs.
    """
    if os.environ.get("JOBHUNTER_DB"):
        return Path(os.environ["JOBHUNTER_DB"])
    if url := os.environ.get("SUPABASE_DB_URL"):
        return url
    password = os.environ.get("SUPABASE_DB_PASSWORD")
    base = (settings().profile.get("database") or {}).get("pooler_url")
    pooler_file = ROOT / "supabase" / ".temp" / "pooler-url"  # written by `supabase link`
    if not base and pooler_file.exists():
        base = pooler_file.read_text(encoding="utf-8").strip()
    if password and base:
        from urllib.parse import quote

        scheme, _, rest = base.partition("://")
        user, _, host = rest.partition("@")
        if app_user := os.environ.get("SUPABASE_DB_USER"):  # pooler logins are "<role>.<project ref>"
            user = f"{app_user}.{user.partition('.')[2]}" if "." in user else app_user
        ca = CONFIG_DIR / "supabase-ca.crt"  # Dashboard > Database > SSL configuration > Download certificate
        tls = f"sslmode=verify-full&sslrootcert={quote(str(ca))}" if ca.exists() else "sslmode=require"
        return f"{scheme}://{user}:{quote(password, safe='')}@{host}?{tls}"
    raise DatabaseNotConfigured(
        "Supabase database is not configured. Add SUPABASE_DB_PASSWORD=<database password> to .env "
        "(Supabase dashboard > Project Settings > Database), or a full SUPABASE_DB_URL."
    )
