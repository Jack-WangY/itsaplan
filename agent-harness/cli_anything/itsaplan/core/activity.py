"""High-level activity, fix, and build-description logger and cross-project feed."""

from __future__ import annotations

from typing import Any

from cli_anything.itsaplan.core.db import DatabaseClient, ValidationError
from cli_anything.itsaplan.core.issues import comment_issue, create_issue, resolve_issue_row, update_issue
from cli_anything.itsaplan.core.projects import resolve_project_row

VALID_ACTIVITY_KINDS = ("activity", "fix", "build", "release", "milestone", "incident", "note")

KIND_DEFAULT_STATE: dict[str, str] = {
    "activity": "In Progress",
    "fix": "Done",
    "build": "Done",
    "release": "Done",
    "milestone": "In Progress",
    "incident": "In Progress",
    "note": "In Progress",
}

KIND_ISSUE_TYPE: dict[str, str] = {
    "fix": "Bug",
    "build": "Feature",
    "release": "Feature",
    "incident": "Bug",
    "milestone": "Feature",
    "activity": "Task",
    "note": "Task",
}


def format_activity_markdown(
    *,
    kind: str,
    summary: str,
    details: str = "",
    bot: str | None = None,
    pr_url: str | None = None,
    commit: str | None = None,
    item_id: str | None = None,
    worktree: str | None = None,
    build_version: str | None = None,
) -> str:
    """Format a structured markdown log entry for issue descriptions and comments."""
    header = f"**[{kind.upper()}]** {summary.strip()}"
    lines = [header]
    if details and details.strip():
        lines.append("")
        lines.append(details.strip())

    meta: list[str] = []
    if bot:
        meta.append(f"- **Bot / Worker**: `{bot}`")
    if build_version:
        meta.append(f"- **Build / Version**: `{build_version}`")
    if pr_url:
        meta.append(f"- **PR**: {pr_url}")
    if commit:
        meta.append(f"- **Commit**: `{commit}`")
    if item_id:
        meta.append(f"- **Orca Item**: `{item_id}`")
    if worktree:
        meta.append(f"- **Worktree**: `{worktree}`")

    if meta:
        lines.append("")
        lines.extend(meta)
    return "\n".join(lines)


def log_activity(
    db: DatabaseClient,
    *,
    summary: str,
    project_ref: str | None = None,
    issue_ref: str | None = None,
    kind: str = "activity",
    bot: str | None = None,
    details: str = "",
    state: str | None = None,
    priority: str | None = None,
    labels: list[str] | None = None,
    pr_url: str | None = None,
    commit: str | None = None,
    item_id: str | None = None,
    worktree: str | None = None,
    build_version: str | None = None,
) -> dict[str, Any]:
    """One-command logger for high-level activities, fixes, and build descriptions.

    If `issue_ref` is provided, logs a structured comment on that issue (optionally
    updating state, labels, or bot delegation). Otherwise creates a new tracked
    issue in `project_ref` with the kind label, bot delegation, and structured
    comment entry.
    """
    clean_summary = summary.strip()
    if not clean_summary:
        raise ValidationError("Activity summary cannot be empty.")

    clean_kind = kind.strip().lower()
    if clean_kind not in VALID_ACTIVITY_KINDS:
        raise ValidationError(
            f"Invalid activity kind {kind!r}. Must be one of: {', '.join(VALID_ACTIVITY_KINDS)}."
        )

    entry_body = format_activity_markdown(
        kind=clean_kind,
        summary=clean_summary,
        details=details,
        bot=bot,
        pr_url=pr_url,
        commit=commit,
        item_id=item_id,
        worktree=worktree,
        build_version=build_version,
    )

    merged_labels = list(labels or [])
    if clean_kind not in [l.lower() for l in merged_labels]:
        merged_labels.append(clean_kind)

    if issue_ref:
        existing = resolve_issue_row(db, issue_ref)
        update_issue(
            db,
            existing["key"],
            state=state,
            priority=priority,
            add_labels=merged_labels,
            bot=bot,
            actor_bot=bot,
        )
        comment = comment_issue(db, existing["key"], body=entry_body, actor_bot=bot)
        refreshed = resolve_issue_row(db, existing["key"])
        return {
            "action": "logged_on_issue",
            "kind": clean_kind,
            "project_key": refreshed["project_key"],
            "issue_id": refreshed["id"],
            "issue_key": refreshed["key"],
            "title": refreshed["title"],
            "state": refreshed["state"],
            "bot": refreshed.get("delegate_username") or bot,
            "labels": refreshed.get("labels", []),
            "comment_id": comment["id"],
            "url": refreshed["url"],
            "created_at": comment["created_at"],
        }

    if not project_ref:
        raise ValidationError("Provide either --project <KEY> or --issue <KEY-N>.")

    target_state = state or KIND_DEFAULT_STATE.get(clean_kind, "In Progress")
    # Fall back gracefully if a custom project does not have the default column name.
    proj = resolve_project_row(db, project_ref)
    resolved_state: str | None = target_state
    try:
        from cli_anything.itsaplan.core.projects import resolve_column

        resolve_column(db, proj["id"], target_state)
    except Exception:
        resolved_state = "completed" if clean_kind in ("fix", "build", "release") else "started"
        try:
            resolve_column(db, proj["id"], resolved_state)
        except Exception:
            resolved_state = None

    title_prefix = f"[{clean_kind.upper()}] " if not clean_summary.startswith("[") else ""
    created_issue = create_issue(
        db,
        project_ref=proj["key"],
        title=f"{title_prefix}{clean_summary}",
        description=entry_body,
        state=resolved_state,
        priority=priority,
        issue_type=KIND_ISSUE_TYPE.get(clean_kind),
        labels=merged_labels,
        bot=bot,
        actor_bot=bot,
    )
    comment = comment_issue(db, created_issue["key"], body=entry_body, actor_bot=bot)
    return {
        "action": "created_and_logged",
        "kind": clean_kind,
        "project_key": created_issue["project_key"],
        "issue_id": created_issue["id"],
        "issue_key": created_issue["key"],
        "title": created_issue["title"],
        "state": created_issue["state"],
        "bot": created_issue.get("delegate_username") or bot,
        "labels": created_issue.get("labels", []),
        "comment_id": comment["id"],
        "url": created_issue["url"],
        "created_at": comment["created_at"],
    }


def activity_feed(
    db: DatabaseClient,
    *,
    project_ref: str | None = None,
    bot: str | None = None,
    kind: str | None = None,  # "comment" | "activity" | None (all)
    since_hours: int | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """Fetch recent cross-project or project-scoped activity and comment entries."""
    project_id: int | None = None
    if project_ref:
        project_id = resolve_project_row(db, project_ref)["id"]
    if kind and kind not in ("comment", "activity"):
        raise ValidationError("Feed kind filter must be 'comment' or 'activity'.")

    rows = db.query_list(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j)
        SELECT COALESCE(json_agg(row_obj), '[]'::json)
        FROM (
            SELECT json_build_object(
                'id', a.id,
                'kind', a.kind,
                'action', a.action,
                'project_key', pr.key,
                'project_name', pr.name,
                'team_id', t.id,
                'team_slug', t.slug,
                'issue_id', i.id,
                'issue_key', pr.key || '-' || i.sequence_number,
                'issue_title', i.title,
                'issue_state', c.name,
                'actor_name', COALESCE(a.actor_name, u.name),
                'actor_bot', ag.username,
                'body', a.body,
                'payload', a.payload,
                'created_at', a.created_at
            ) AS row_obj
            FROM issue_activity a
            JOIN issue i ON i.id = a.issue_id
            JOIN project pr ON pr.id = i.project_id
            JOIN team t ON t.id = pr.team_id
            JOIN project_column c ON c.id = i.column_id
            LEFT JOIN "user" u ON u.id = a.actor_user_id
            LEFT JOIN ai_agent ag ON ag.user_id = a.actor_user_id
            JOIN p ON true
            WHERE pr.archived_at IS NULL
              AND ((p.j->>'project_id') IS NULL OR pr.id = (p.j->>'project_id')::int)
              AND (p.j->>'kind' IS NULL OR a.kind = p.j->>'kind')
              AND (
                  p.j->>'bot' IS NULL
                  OR lower(COALESCE(ag.username, '')) = lower(p.j->>'bot')
                  OR lower(COALESCE(a.actor_name, u.name, '')) = lower(p.j->>'bot')
              )
              AND (
                  (p.j->>'since_hours') IS NULL
                  OR a.created_at >= now() - ((p.j->>'since_hours')::int || ' hours')::interval
              )
            ORDER BY a.created_at DESC, a.id DESC
            LIMIT GREATEST(1, LEAST(((current_setting('itsaplan.params')::jsonb)->>'limit')::int, 200))
        ) sub
        """,
        {
            "project_id": project_id,
            "bot": bot,
            "kind": kind,
            "since_hours": since_hours,
            "limit": limit,
        },
    )
    for r in rows:
        seg = r.get("team_slug") or str(r["team_id"])
        r["url"] = f"{db.config.app_url}/{seg}/issue/{r['issue_key']}"
    return rows
