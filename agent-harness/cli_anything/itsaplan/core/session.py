"""File-locked CLI session state for active project, team, and bot context."""

from __future__ import annotations

import json
import os
import tempfile
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


DEFAULT_SESSION_DIR = Path.home() / ".cli-anything-itsaplan"
DEFAULT_SESSION_FILE = DEFAULT_SESSION_DIR / "session.json"


@dataclass
class SessionState:
    """Persisted local CLI context."""

    team_slug: str | None = None
    project_key: str | None = None
    bot: str | None = None
    updated_at: str | None = None
    history: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "SessionState":
        return cls(
            team_slug=raw.get("team_slug"),
            project_key=raw.get("project_key"),
            bot=raw.get("bot"),
            updated_at=raw.get("updated_at"),
            history=list(raw.get("history") or [])[-50:],
        )


def resolve_session_path(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser()
    env_path = os.environ.get("ITSAPLAN_SESSION_FILE")
    if env_path:
        return Path(env_path).expanduser()
    return DEFAULT_SESSION_FILE


@contextmanager
def _file_lock(lock_path: Path, timeout: float = 5.0) -> Iterator[None]:
    """Cross-platform exclusive lock file using atomic O_CREAT|O_EXCL."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    fd: int | None = None
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_RDWR)
            os.write(fd, str(os.getpid()).encode("ascii"))
            break
        except FileExistsError:
            # Break stale locks older than 30s.
            try:
                if time.time() - lock_path.stat().st_mtime > 30:
                    lock_path.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            if time.monotonic() >= deadline:
                raise TimeoutError(f"Timed out acquiring session lock: {lock_path}")
            time.sleep(0.05)
    try:
        yield
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            lock_path.unlink(missing_ok=True)
        except OSError:
            pass


def load_session(path: Path | None = None) -> SessionState:
    session_path = path or resolve_session_path()
    if not session_path.is_file():
        return SessionState()
    try:
        raw = json.loads(session_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return SessionState.from_dict(raw)
    except (OSError, json.JSONDecodeError):
        pass
    return SessionState()


def save_session(state: SessionState, path: Path | None = None) -> SessionState:
    session_path = path or resolve_session_path()
    session_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = session_path.with_suffix(session_path.suffix + ".lock")
    state.updated_at = datetime.now(timezone.utc).isoformat()
    state.history = state.history[-50:]
    payload = json.dumps(state.to_dict(), indent=2, ensure_ascii=False)
    with _file_lock(lock_path):
        fd, tmp_name = tempfile.mkstemp(dir=str(session_path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(payload)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, session_path)
        finally:
            if os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
    return state


def record_history(
    command: str,
    summary: str,
    *,
    project_key: str | None = None,
    bot: str | None = None,
    path: Path | None = None,
) -> SessionState:
    state = load_session(path)
    if project_key:
        state.project_key = project_key
    if bot:
        state.bot = bot
    state.history.append(
        {
            "ts": datetime.now(timezone.utc).isoformat(),
            "command": command,
            "summary": summary,
        }
    )
    return save_session(state, path)
