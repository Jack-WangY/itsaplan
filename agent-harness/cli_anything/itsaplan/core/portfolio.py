"""Top-level owner portfolio overview across all projects, states, bots, and logs."""

from __future__ import annotations

from typing import Any

from cli_anything.itsaplan.core.activity import activity_feed
from cli_anything.itsaplan.core.db import DatabaseClient
from cli_anything.itsaplan.core.projects import list_bots, list_projects


def portfolio_overview(
    db: DatabaseClient,
    *,
    team_slug: str | None = None,
    recent_limit: int = 15,
    include_archived: bool = False,
) -> dict[str, Any]:
    """Build an executive portfolio snapshot across all projects, states, and bots."""
    projects = list_projects(db, team_slug=team_slug, include_archived=include_archived)
    bots = list_bots(db, team_slug=team_slug)

    kpis = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        scoped_projects AS (
            SELECT pr.id
            FROM project pr
            JOIN team t ON t.id = pr.team_id
            JOIN p ON true
            WHERE (p.j->>'team_slug' IS NULL OR lower(COALESCE(t.slug, t.id::text)) = lower(p.j->>'team_slug'))
              AND ((p.j->>'include_archived')::boolean OR pr.archived_at IS NULL)
        ),
        scoped_issues AS (
            SELECT i.*, c.state_type,
                   EXISTS (
                       SELECT 1 FROM issue_label il JOIN label l ON l.id = il.label_id
                       WHERE il.issue_id = i.id AND lower(l.name) IN ('blocked', 'incident', 'blocker')
                   ) AS is_blocked
            FROM issue i
            JOIN project_column c ON c.id = i.column_id
            WHERE i.project_id IN (SELECT id FROM scoped_projects)
              AND i.archived_at IS NULL
        )
        SELECT json_build_object(
            'project_count', (SELECT count(*)::int FROM scoped_projects),
            'total_issues', (SELECT count(*)::int FROM scoped_issues),
            'backlog', (SELECT count(*)::int FROM scoped_issues WHERE state_type = 'backlog'),
            'unstarted', (SELECT count(*)::int FROM scoped_issues WHERE state_type = 'unstarted'),
            'started', (SELECT count(*)::int FROM scoped_issues WHERE state_type = 'started'),
            'completed', (SELECT count(*)::int FROM scoped_issues WHERE state_type = 'completed'),
            'canceled', (SELECT count(*)::int FROM scoped_issues WHERE state_type = 'canceled'),
            'urgent_open', (SELECT count(*)::int FROM scoped_issues WHERE priority = 'urgent' AND state_type NOT IN ('completed', 'canceled')),
            'blocked_open', (SELECT count(*)::int FROM scoped_issues WHERE is_blocked AND state_type NOT IN ('completed', 'canceled')),
            'activities_24h', (
                SELECT count(*)::int FROM issue_activity a
                JOIN issue i ON i.id = a.issue_id
                WHERE i.project_id IN (SELECT id FROM scoped_projects)
                  AND a.created_at >= now() - interval '24 hours'
            ),
            'activities_7d', (
                SELECT count(*)::int FROM issue_activity a
                JOIN issue i ON i.id = a.issue_id
                WHERE i.project_id IN (SELECT id FROM scoped_projects)
                  AND a.created_at >= now() - interval '7 days'
            )
        )
        """,
        {"team_slug": team_slug, "include_archived": include_archived},
    ) or {}

    attention_queue = db.query_list(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j)
        SELECT COALESCE(json_agg(row_obj), '[]'::json)
        FROM (
            SELECT json_build_object(
                'key', pr.key || '-' || i.sequence_number,
                'project_key', pr.key,
                'team_id', t.id,
                'team_slug', t.slug,
                'title', i.title,
                'state', c.name,
                'state_type', c.state_type,
                'priority', i.priority,
                'bot', COALESCE(da.username, du.name),
                'labels', COALESCE((
                    SELECT json_agg(l.name ORDER BY l.name)
                    FROM issue_label il JOIN label l ON l.id = il.label_id
                    WHERE il.issue_id = i.id
                ), '[]'::json),
                'updated_at', i.updated_at
            ) AS row_obj
            FROM issue i
            JOIN project pr ON pr.id = i.project_id
            JOIN team t ON t.id = pr.team_id
            JOIN project_column c ON c.id = i.column_id
            LEFT JOIN "user" du ON du.id = i.delegate_user_id
            LEFT JOIN ai_agent da ON da.user_id = i.delegate_user_id
            JOIN p ON true
            WHERE pr.archived_at IS NULL
              AND i.archived_at IS NULL
              AND (p.j->>'team_slug' IS NULL OR lower(COALESCE(t.slug, t.id::text)) = lower(p.j->>'team_slug'))
              AND (
                  c.state_type = 'started'
                  OR (
                      c.state_type NOT IN ('completed', 'canceled')
                      AND (
                          i.priority IN ('urgent', 'high')
                          OR EXISTS (
                              SELECT 1 FROM issue_label il JOIN label l ON l.id = il.label_id
                              WHERE il.issue_id = i.id AND lower(l.name) IN ('blocked', 'incident', 'blocker')
                          )
                      )
                  )
              )
            ORDER BY
              CASE i.priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'medium' THEN 2 WHEN 'low' THEN 3 ELSE 4 END,
              CASE WHEN c.state_type = 'started' THEN 0 ELSE 1 END,
              i.updated_at DESC
            LIMIT 20
        ) sub
        """,
        {"team_slug": team_slug},
    )
    for item in attention_queue:
        seg = item.get("team_slug") or str(item["team_id"])
        item["url"] = f"{db.config.app_url}/{seg}/issue/{item['key']}"

    recent_logs = activity_feed(db, limit=recent_limit)

    return {
        "summary": {
            **kpis,
            "bot_count": len(bots),
            "active_bot_count": sum(
                1 for b in bots if (b.get("workload", {}).get("in_progress", 0) > 0 or b.get("last_activity_at"))
            ),
        },
        "projects": projects,
        "bots": bots,
        "attention_queue": attention_queue,
        "recent_logs": recent_logs,
        "app_url": db.config.app_url,
    }
