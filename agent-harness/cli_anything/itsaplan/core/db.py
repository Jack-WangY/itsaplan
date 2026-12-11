"""PostgreSQL client supporting both direct TCP (psycopg) and local Docker exec.

All parameters are bound via transaction-local `itsaplan.params` JSONB setting
encoded in base64 for psql or parameterized in psycopg, preventing SQL injection
and preserving full Unicode/markdown fidelity.
"""

from __future__ import annotations

import base64
import json
import subprocess
import urllib.error
import urllib.request
from typing import Any

from cli_anything.itsaplan.utils.env import ItsaplanConfig, resolve_config


class ItsaplanError(Exception):
    """Base error for It's a Plan harness operations."""


class BackendUnavailableError(ItsaplanError):
    """Raised when the local PostgreSQL instance cannot be reached."""


class ValidationError(ItsaplanError):
    """Raised on invalid user or tool arguments."""


class NotFoundError(ItsaplanError):
    """Raised when a requested project, issue, state, label, or bot is missing."""


class DatabaseError(ItsaplanError):
    """Raised on PostgreSQL execution errors."""


def encode_params_base64(params: dict[str, Any] | None) -> str:
    """Serialize query parameters to base64-encoded UTF-8 JSON."""
    payload = json.dumps(params or {}, ensure_ascii=False, default=str)
    return base64.b64encode(payload.encode("utf-8")).decode("ascii")


def build_psql_script(sql: str, params: dict[str, Any] | None = None) -> str:
    """Wrap SQL inside a transaction with `itsaplan.params` bound as JSONB."""
    b64 = encode_params_base64(params)
    body = sql.strip()
    if not body.endswith(";"):
        body += ";"
    return (
        "BEGIN;\n"
        f"DO $$ BEGIN PERFORM set_config('itsaplan.params', "
        f"convert_from(decode('{b64}', 'base64'), 'UTF8'), true); END $$;\n"
        f"{body}\n"
        "COMMIT;\n"
    )


class DatabaseClient:
    """Unified JSON-returning PostgreSQL client for local It's a Plan."""

    def __init__(self, config: ItsaplanConfig | None = None) -> None:
        self.config = config or resolve_config()

    def _run_docker_psql(self, script: str, timeout: int = 30) -> str:
        container = self.config.docker_container or "itsaplan-postgres-1"
        cmd = [
            "docker",
            "exec",
            "-i",
            container,
            "psql",
            "-U",
            self.config.pg_user,
            "-d",
            self.config.pg_database,
            "-X",
            "-q",
            "-t",
            "-A",
            "-v",
            "ON_ERROR_STOP=1",
        ]
        try:
            proc = subprocess.run(
                cmd,
                input=script,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=timeout,
            )
        except FileNotFoundError as exc:
            raise BackendUnavailableError(
                "Docker CLI is not installed or not on PATH. Start Postgres or pass --database-url."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise DatabaseError(f"PostgreSQL command timed out after {timeout}s") from exc

        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "").strip()
            lower = err.lower()
            if (
                "no such container" in lower
                or "is not running" in lower
                or "cannot connect to the docker daemon" in lower
                or "error during connect" in lower
            ):
                raise BackendUnavailableError(
                    f"Cannot reach Postgres container '{container}'. "
                    f"Start the local stack with `docker compose up -d` or pass --container/--database-url. Details: {err}"
                )
            raise DatabaseError(err or f"psql exited with status {proc.returncode}")
        return proc.stdout

    def _run_tcp_psycopg(self, sql: str, params: dict[str, Any] | None = None) -> Any:
        if not self.config.database_url:
            raise BackendUnavailableError(
                "TCP transport requested but DATABASE_URL is not configured."
            )
        try:
            import psycopg
        except ImportError as exc:
            raise BackendUnavailableError(
                "psycopg is not installed; install cli-anything-itsaplan[tcp] or use Docker transport."
            ) from exc

        payload = json.dumps(params or {}, ensure_ascii=False, default=str)
        try:
            with psycopg.connect(self.config.database_url) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT set_config('itsaplan.params', %s, true)", (payload,))
                    cur.execute(sql)
                    last_val = None
                    while True:
                        if cur.description is not None:
                            row = cur.fetchone()
                            if row:
                                last_val = row[0]
                        if not cur.nextset():
                            break
                    return last_val
        except Exception as exc:
            raise DatabaseError(str(exc)) from exc

    def query_json(self, sql: str, params: dict[str, Any] | None = None) -> Any:
        """Execute SQL whose final SELECT returns a single JSON/JSONB value."""
        if self.config.transport == "tcp":
            val = self._run_tcp_psycopg(sql, params)
            if isinstance(val, str):
                return json.loads(val)
            return val

        script = build_psql_script(sql, params)
        stdout = self._run_docker_psql(script).strip()
        if not stdout:
            return None
        lines = [line for line in stdout.splitlines() if line.strip()]
        if not lines:
            return None
        raw = lines[-1]
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise DatabaseError(f"Failed to decode JSON from PostgreSQL: {raw[:200]}") from exc

    def query_list(self, sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Execute a JSON-array query and always return a Python list."""
        result = self.query_json(sql, params)
        if result is None:
            return []
        if not isinstance(result, list):
            raise DatabaseError(f"Expected JSON array from query, got {type(result).__name__}")
        return result

    def query_one(self, sql: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Execute a JSON-object query and return a dict or None."""
        result = self.query_json(sql, params)
        if result is None:
            return None
        if isinstance(result, list):
            return result[0] if result else None
        if not isinstance(result, dict):
            raise DatabaseError(f"Expected JSON object from query, got {type(result).__name__}")
        return result

    def check_api_health(self, timeout: float = 2.0) -> dict[str, Any]:
        """Probe the local It's a Plan HTTP API liveness endpoint."""
        url = f"{self.config.api_url}/"
        try:
            req = urllib.request.Request(url, method="GET")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                try:
                    body = json.loads(raw)
                except json.JSONDecodeError:
                    body = {"raw": raw[:120]}
                return {"reachable": True, "status": resp.status, "url": url, "body": body}
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            return {"reachable": False, "url": url, "error": str(exc)}

    def health(self) -> dict[str, Any]:
        """Return database and API health diagnostics (secret-free)."""
        row = self.query_one(
            """
            SELECT json_build_object(
                'pg_version', version(),
                'users', (SELECT count(*)::int FROM "user"),
                'workspaces', (SELECT count(*)::int FROM workspace),
                'teams', (SELECT count(*)::int FROM team),
                'projects', (SELECT count(*)::int FROM project WHERE archived_at IS NULL),
                'issues', (SELECT count(*)::int FROM issue WHERE archived_at IS NULL),
                'activities', (SELECT count(*)::int FROM issue_activity),
                'bots', (SELECT count(*)::int FROM ai_agent)
            )
            """
        )
        return {
            "ok": True,
            "config": self.config.safe_dict(),
            "database": row or {},
            "api": self.check_api_health(),
        }
