"""Human-readable and JSON output formatting helpers."""

from __future__ import annotations

import json
import sys
from typing import Any, Sequence


def dump_json(data: Any) -> str:
    """Serialize data to deterministic indented UTF-8 JSON."""
    return json.dumps(data, indent=2, ensure_ascii=False, default=str)


def emit(data: Any, as_json: bool, human_renderer=None) -> None:
    """Write either JSON or formatted human output to stdout."""
    if as_json:
        sys.stdout.write(dump_json(data) + "\n")
    elif human_renderer is not None:
        text = human_renderer(data)
        if text:
            sys.stdout.write(text.rstrip("\n") + "\n")
    else:
        sys.stdout.write(dump_json(data) + "\n")


def format_table(headers: Sequence[str], rows: Sequence[Sequence[Any]], max_col: int = 56) -> str:
    """Render an aligned plain-text table."""
    str_headers = [str(h) for h in headers]
    str_rows = [[_truncate(str("" if v is None else v), max_col) for v in row] for row in rows]
    widths = [len(h) for h in str_headers]
    for row in str_rows:
        for idx, cell in enumerate(row):
            if idx < len(widths):
                widths[idx] = max(widths[idx], len(cell))
    lines = [
        "  ".join(h.ljust(widths[i]) for i, h in enumerate(str_headers)),
        "  ".join("-" * widths[i] for i in range(len(str_headers))),
    ]
    for row in str_rows:
        lines.append(
            "  ".join(
                (row[i] if i < len(row) else "").ljust(widths[i])
                for i in range(len(str_headers))
            )
        )
    return "\n".join(lines)


def _truncate(text: str, max_len: int) -> str:
    clean = " ".join(text.splitlines()).strip()
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 1] + "…"


def short_ts(ts: str | None) -> str:
    """Shorten an ISO-8601 timestamp to YYYY-MM-DD HH:MM."""
    if not ts:
        return "-"
    return ts.replace("T", " ")[:16]
