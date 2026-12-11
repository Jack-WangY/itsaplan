"""Unified CLI-Anything ReplSkin for interactive mode."""

from __future__ import annotations

import os
import sys


class ReplSkin:
    """Consistent banner, prompt, and message styling for CLI-Anything REPLs."""

    def __init__(self, software: str, version: str = "0.1.0") -> None:
        self.software = software
        self.version = version
        self._color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")

    def _c(self, code: str, text: str) -> str:
        if not self._color:
            return text
        return f"\033[{code}m{text}\033[0m"

    def print_banner(self, context: str = "") -> None:
        title = f"cli-anything-{self.software} v{self.version}"
        bar = "=" * max(len(title) + 4, 48)
        print(self._c("36;1", bar))
        print(self._c("36;1", f"  {title}"))
        if context:
            print(self._c("90", f"  {context}"))
        print(self._c("90", "  Type 'help' for commands, 'quit' or Ctrl-D to exit."))
        print(self._c("36;1", bar))

    def prompt_text(self, project: str | None = None, bot: str | None = None) -> str:
        parts = [self.software]
        if project:
            parts.append(project)
        if bot:
            parts.append(f"@{bot}")
        label = ":".join(parts)
        return self._c("36;1", f"{label}> ")

    def success(self, message: str) -> None:
        print(self._c("32", f"OK: {message}"))

    def warning(self, message: str) -> None:
        print(self._c("33", f"WARN: {message}"))

    def error(self, message: str) -> None:
        print(self._c("31", f"ERROR: {message}"), file=sys.stderr)

    def info(self, message: str) -> None:
        print(self._c("36", message))

    def print_goodbye(self) -> None:
        print(self._c("90", f"Closed {self.software} session."))
