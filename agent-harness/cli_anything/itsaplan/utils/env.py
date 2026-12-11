"""Safe local environment discovery and configuration for It's a Plan.

Secrets (passwords, encryption keys, tokens) are never returned in diagnostic
metadata or printed to stdout/stderr.
"""

from __future__ import annotations

import os
import re
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse, urlunparse


DEFAULT_CONTAINER_CANDIDATES = (
    "itsaplan-postgres-1",
    "itsaplan_postgres_1",
)


@dataclass(frozen=True)
class ItsaplanConfig:
    """Resolved local connection configuration."""

    transport: str  # "docker" | "tcp"
    database_url: str | None
    docker_container: str | None
    pg_user: str
    pg_database: str
    api_url: str
    app_url: str
    env_file: str | None

    def safe_dict(self) -> dict[str, object]:
        """Return a secret-free diagnostic representation."""
        return {
            "transport": self.transport,
            "database_url": redact_database_url(self.database_url)
            if self.database_url
            else None,
            "docker_container": self.docker_container,
            "pg_user": self.pg_user,
            "pg_database": self.pg_database,
            "api_url": self.api_url,
            "app_url": self.app_url,
            "env_file": self.env_file,
        }


def redact_database_url(url: str | None) -> str | None:
    """Mask credentials in a Postgres connection URL."""
    if not url:
        return None
    try:
        parsed = urlparse(url)
        if not parsed.scheme:
            return "***"
        netloc = parsed.hostname or ""
        if parsed.port:
            netloc = f"{netloc}:{parsed.port}"
        if parsed.username:
            netloc = f"{parsed.username}:***@{netloc}"
        return urlunparse(parsed._replace(netloc=netloc))
    except Exception:
        return "***"


def parse_dotenv(path: Path) -> dict[str, str]:
    """Parse a .env file without mutating os.environ."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        elif " #" in value:
            value = value.split(" #", 1)[0].strip()
        values[key] = value
    return values


def discover_env_file(explicit_path: str | None = None) -> Path | None:
    """Locate the local It's a Plan .env file in priority order."""
    candidates: list[Path] = []
    if explicit_path:
        p = Path(explicit_path).expanduser()
        return p if p.is_file() else None
    env_override = os.environ.get("ITSAPLAN_ENV_FILE")
    if env_override:
        p = Path(env_override).expanduser()
        if p.is_file():
            return p
    home_override = os.environ.get("ITSAPLAN_HOME")
    if home_override:
        candidates.append(Path(home_override).expanduser() / ".env")
    candidates.append(Path.cwd() / ".env")
    # Walk up from this package in case we run from inside the repo.
    pkg_root = Path(__file__).resolve()
    for parent in pkg_root.parents[:6]:
        candidates.append(parent / ".env")
    candidates.append(Path.home() / "projects" / "itsaplan" / ".env")
    for candidate in candidates:
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


def _tcp_reachable(database_url: str, timeout: float = 0.4) -> bool:
    try:
        parsed = urlparse(database_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 5432
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _has_psycopg() -> bool:
    try:
        import psycopg  # noqa: F401

        return True
    except ImportError:
        return False


def detect_docker_container(preferred: str | None = None) -> str | None:
    """Find a running local It's a Plan Postgres Docker container."""
    try:
        res = subprocess.run(
            ["docker", "ps", "--format", "{{.Names}}"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return preferred
    if res.returncode != 0:
        return preferred
    running = [line.strip() for line in res.stdout.splitlines() if line.strip()]
    if preferred and preferred in running:
        return preferred
    for cand in DEFAULT_CONTAINER_CANDIDATES:
        if cand in running:
            return cand
    for name in running:
        lower = name.lower()
        if "itsaplan" in lower and "postgres" in lower:
            return name
    return preferred


def resolve_config(
    *,
    env_file: str | None = None,
    database_url: str | None = None,
    container: str | None = None,
    transport: str | None = None,
) -> ItsaplanConfig:
    """Resolve DB transport, credentials, and URLs from CLI args, env, and .env."""
    discovered_env = discover_env_file(env_file)
    dotenv = parse_dotenv(discovered_env) if discovered_env else {}

    def _get(name: str, default: str | None = None) -> str | None:
        val = os.environ.get(name)
        if val is not None and val != "":
            return val
        dval = dotenv.get(name)
        if dval is not None and dval != "":
            return dval
        return default

    pg_user = _get("POSTGRES_USER", "itsaplan") or "itsaplan"
    pg_db = _get("POSTGRES_DB", "itsaplan") or "itsaplan"
    pg_password = _get("POSTGRES_PASSWORD")
    pg_port = _get("POSTGRES_PORT", "5432") or "5432"

    resolved_url = (
        database_url
        or os.environ.get("ITSAPLAN_DATABASE_URL")
        or _get("DATABASE_URL")
    )
    if not resolved_url and pg_password:
        resolved_url = f"postgres://{pg_user}:{pg_password}@127.0.0.1:{pg_port}/{pg_db}"

    api_url = (_get("API_URL", "http://localhost:3000") or "http://localhost:3000").rstrip("/")
    app_url = (_get("APP_URL", "http://localhost:3001") or "http://localhost:3001").rstrip("/")

    requested_container = container or os.environ.get("ITSAPLAN_DB_CONTAINER")
    requested_transport = (transport or os.environ.get("ITSAPLAN_DB_TRANSPORT") or "auto").lower()

    if requested_transport == "tcp":
        return ItsaplanConfig(
            transport="tcp",
            database_url=resolved_url,
            docker_container=None,
            pg_user=pg_user,
            pg_database=pg_db,
            api_url=api_url,
            app_url=app_url,
            env_file=str(discovered_env) if discovered_env else None,
        )

    if requested_transport == "docker" or requested_container:
        detected = detect_docker_container(requested_container) or requested_container or "itsaplan-postgres-1"
        return ItsaplanConfig(
            transport="docker",
            database_url=resolved_url,
            docker_container=detected,
            pg_user=pg_user,
            pg_database=pg_db,
            api_url=api_url,
            app_url=app_url,
            env_file=str(discovered_env) if discovered_env else None,
        )

    # Auto mode: prefer direct TCP when psycopg is installed and port is open;
    # otherwise use local Docker container exec.
    if resolved_url and _has_psycopg() and _tcp_reachable(resolved_url):
        return ItsaplanConfig(
            transport="tcp",
            database_url=resolved_url,
            docker_container=None,
            pg_user=pg_user,
            pg_database=pg_db,
            api_url=api_url,
            app_url=app_url,
            env_file=str(discovered_env) if discovered_env else None,
        )

    detected = detect_docker_container(None)
    return ItsaplanConfig(
        transport="docker",
        database_url=resolved_url,
        docker_container=detected or "itsaplan-postgres-1",
        pg_user=pg_user,
        pg_database=pg_db,
        api_url=api_url,
        app_url=app_url,
        env_file=str(discovered_env) if discovered_env else None,
    )
