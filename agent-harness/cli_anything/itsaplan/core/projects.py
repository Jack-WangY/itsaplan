"""PMO project, pipeline state (column), label, and bot management."""

from __future__ import annotations

import re
from typing import Any

from cli_anything.itsaplan.core.bootstrap import (
    DEFAULT_COLUMNS,
    ISSUE_TYPE_PRESETS,
    ensure_bot_agent,
    ensure_owner_user,
    ensure_workspace_and_team,
)
from cli_anything.itsaplan.core.db import DatabaseClient, NotFoundError, ValidationError

PROJECT_KEY_RE = re.compile(r"^[A-Z][A-Z0-9]{0,9}$")
VALID_STATE_TYPES = ("backlog", "unstarted", "started", "completed", "canceled")
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def validate_project_key(key: str) -> str:
    clean = key.strip().upper()
    if not PROJECT_KEY_RE.match(clean):
        raise ValidationError(
            f"Invalid project key {key!r}. Must match ^[A-Z][A-Z0-9]{{0,9}}$ (1-10 uppercase chars, starting with a letter)."
        )
    return clean


def validate_color(color: str | None, default: str = "#6b7280") -> str:
    if not color:
        return default
    c = color.strip()
    if not HEX_COLOR_RE.match(c):
        raise ValidationError(f"Invalid hex color {color!r}. Expected #rrggbb.")
    return c.lower()


def validate_state_type(state_type: str) -> str:
    st = state_type.strip().lower()
    if st not in VALID_STATE_TYPES:
        raise ValidationError(
            f"Invalid state_type {state_type!r}. Must be one of: {', '.join(VALID_STATE_TYPES)}."
        )
    return st


def resolve_team(db: DatabaseClient, team_slug: str | None = None) -> dict[str, Any]:
    """Resolve a team by slug (or the primary team if omitted)."""
    row = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j)
        SELECT json_build_object(
            'id', t.id, 'workspace_id', t.workspace_id, 'name', t.name,
            'slug', t.slug, 'mcp_enabled', t.mcp_enabled,
            'owner_user_id', COALESCE(
                (SELECT tm.user_id FROM team_member tm WHERE tm.team_id = t.id AND tm.role = 'owner' LIMIT 1),
                (SELECT wm.user_id FROM workspace_manager wm WHERE wm.workspace_id = t.workspace_id AND wm.role = 'owner' LIMIT 1),
                (SELECT u.id FROM "user" u LEFT JOIN ai_agent a ON a.user_id = u.id WHERE a.id IS NULL ORDER BY u.created_at ASC LIMIT 1)
            )
        )
        FROM team t, p
        WHERE (p.j->>'slug' IS NULL OR lower(COALESCE(t.slug, '')) = lower(p.j->>'slug') OR lower(t.name) = lower(p.j->>'slug'))
        ORDER BY CASE WHEN t.slug = 'orca' THEN 0 ELSE 1 END, t.id ASC
        LIMIT 1
        """,
        {"slug": team_slug},
    )
    if row:
        return row
    if team_slug:
        raise NotFoundError(f"Team {team_slug!r} not found. Run `bootstrap` first.")
    owner = ensure_owner_user(db)
    ws_team = ensure_workspace_and_team(db, owner["id"])
    t = ws_team["team"]
    t["owner_user_id"] = owner["id"]
    return t


def resolve_project_row(
    db: DatabaseClient,
    project_ref: str,
    *,
    team_slug: str | None = None,
) -> dict[str, Any]:
    """Resolve a project by key (e.g. 'ORCA'), team.key ref ('orca.ORCA'), or numeric ID."""
    raw = str(project_ref).strip()
    if not raw:
        raise ValidationError("Project reference cannot be empty.")

    t_slug = team_slug
    p_key = raw
    p_id: int | None = None

    if raw.isdigit():
        p_id = int(raw)
        p_key = ""
    elif "." in raw:
        left, right = raw.split(".", 1)
        t_slug = left.strip()
        p_key = right.strip().upper()
    else:
        p_key = raw.upper()

    row = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j)
        SELECT json_build_object(
            'id', pr.id,
            'team_id', pr.team_id,
            'team_name', t.name,
            'team_slug', t.slug,
            'ref', COALESCE(t.slug, t.id::text) || '.' || pr.key,
            'key', pr.key,
            'name', pr.name,
            'description', pr.description,
            'mcp_enabled', pr.mcp_enabled,
            'next_sequence', pr.next_sequence,
            'archived_at', pr.archived_at,
            'created_at', pr.created_at
        )
        FROM project pr
        JOIN team t ON t.id = pr.team_id
        JOIN p ON true
        WHERE (
            ((p.j->>'id') IS NOT NULL AND pr.id = (p.j->>'id')::int)
            OR ((p.j->>'id') IS NULL AND upper(pr.key) = upper(p.j->>'key'))
        )
        AND (
            p.j->>'team_slug' IS NULL
            OR lower(COALESCE(t.slug, t.id::text)) = lower(p.j->>'team_slug')
        )
        ORDER BY pr.archived_at NULLS FIRST, pr.id ASC
        LIMIT 1
        """,
        {"id": p_id, "key": p_key, "team_slug": t_slug},
    )
    if not row:
        raise NotFoundError(f"Project {project_ref!r} not found.")
    team_seg = row["team_slug"] or str(row["team_id"])
    row["url"] = f"{db.config.app_url}/{team_seg}/{row['key']}"
    return row


def list_projects(
    db: DatabaseClient,
    *,
    team_slug: str | None = None,
    include_archived: bool = False,
) -> list[dict[str, Any]]:
    """List projects with state counts, active bots, labels, and last activity."""
    rows = db.query_list(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        issue_counts AS (
            SELECT
                i.project_id,
                count(*)::int AS total_issues,
                count(*) FILTER (WHERE c.state_type = 'backlog')::int AS backlog,
                count(*) FILTER (WHERE c.state_type = 'unstarted')::int AS unstarted,
                count(*) FILTER (WHERE c.state_type = 'started')::int AS started,
                count(*) FILTER (WHERE c.state_type = 'completed')::int AS completed,
                count(*) FILTER (WHERE c.state_type = 'canceled')::int AS canceled,
                max(i.updated_at) AS last_issue_update
            FROM issue i
            JOIN project_column c ON c.id = i.column_id
            WHERE i.archived_at IS NULL
            GROUP BY i.project_id
        ),
        last_act AS (
            SELECT i.project_id, max(a.created_at) AS last_activity_at
            FROM issue_activity a
            JOIN issue i ON i.id = a.issue_id
            GROUP BY i.project_id
        ),
        proj_bots AS (
            SELECT pm.project_id, COALESCE(json_agg(ag.username ORDER BY ag.username), '[]'::json) AS bots
            FROM project_member pm
            JOIN ai_agent ag ON ag.user_id = pm.user_id
            GROUP BY pm.project_id
        ),
        proj_labels AS (
            SELECT l.project_id, COALESCE(json_agg(l.name ORDER BY l.name), '[]'::json) AS labels
            FROM label l
            GROUP BY l.project_id
        )
        SELECT COALESCE(json_agg(row_obj ORDER BY row_obj->>'key'), '[]'::json)
        FROM (
            SELECT json_build_object(
                'id', pr.id,
                'team_id', pr.team_id,
                'team_name', t.name,
                'team_slug', t.slug,
                'ref', COALESCE(t.slug, t.id::text) || '.' || pr.key,
                'key', pr.key,
                'name', pr.name,
                'description', pr.description,
                'mcp_enabled', pr.mcp_enabled,
                'archived_at', pr.archived_at,
                'created_at', pr.created_at,
                'counts', json_build_object(
                    'total', COALESCE(ic.total_issues, 0),
                    'backlog', COALESCE(ic.backlog, 0),
                    'unstarted', COALESCE(ic.unstarted, 0),
                    'started', COALESCE(ic.started, 0),
                    'completed', COALESCE(ic.completed, 0),
                    'canceled', COALESCE(ic.canceled, 0)
                ),
                'bots', COALESCE(pb.bots, '[]'::json),
                'labels', COALESCE(pl.labels, '[]'::json),
                'last_activity_at', GREATEST(la.last_activity_at, ic.last_issue_update)
            ) AS row_obj
            FROM project pr
            JOIN team t ON t.id = pr.team_id
            LEFT JOIN issue_counts ic ON ic.project_id = pr.id
            LEFT JOIN last_act la ON la.project_id = pr.id
            LEFT JOIN proj_bots pb ON pb.project_id = pr.id
            LEFT JOIN proj_labels pl ON pl.project_id = pr.id
            JOIN p ON true
            WHERE (p.j->>'team_slug' IS NULL OR lower(COALESCE(t.slug, t.id::text)) = lower(p.j->>'team_slug'))
              AND ((p.j->>'include_archived')::boolean OR pr.archived_at IS NULL)
        ) sub
        """,
        {"team_slug": team_slug, "include_archived": include_archived},
    )
    for r in rows:
        seg = r.get("team_slug") or str(r["team_id"])
        r["url"] = f"{db.config.app_url}/{seg}/{r['key']}"
    return rows


def get_project(
    db: DatabaseClient,
    project_ref: str,
    *,
    team_slug: str | None = None,
) -> dict[str, Any]:
    """Fetch full project detail including columns/states, labels, issue types, and bots."""
    proj = resolve_project_row(db, project_ref, team_slug=team_slug)
    detail = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j)
        SELECT json_build_object(
            'states', COALESCE((
                SELECT json_agg(json_build_object(
                    'id', c.id, 'name', c.name, 'state_type', c.state_type,
                    'color', c.color, 'position', c.position,
                    'wip_limit', c.wip_limit, 'wip_mode', c.wip_mode,
                    'issue_count', (SELECT count(*)::int FROM issue i WHERE i.column_id = c.id AND i.archived_at IS NULL)
                ) ORDER BY c.position ASC)
                FROM project_column c WHERE c.project_id = (p.j->>'project_id')::int
            ), '[]'::json),
            'labels', COALESCE((
                SELECT json_agg(json_build_object(
                    'id', l.id, 'name', l.name, 'color', l.color,
                    'issue_count', (SELECT count(*)::int FROM issue_label il JOIN issue i ON i.id = il.issue_id WHERE il.label_id = l.id AND i.archived_at IS NULL)
                ) ORDER BY l.name ASC)
                FROM label l WHERE l.project_id = (p.j->>'project_id')::int
            ), '[]'::json),
            'issue_types', COALESCE((
                SELECT json_agg(json_build_object(
                    'id', it.id, 'name', it.name, 'color', it.color, 'is_default', it.is_default
                ) ORDER BY it.position ASC)
                FROM issue_type it WHERE it.project_id = (p.j->>'project_id')::int
            ), '[]'::json),
            'members', COALESCE((
                SELECT json_agg(json_build_object(
                    'user_id', u.id, 'name', u.name, 'username', COALESCE(ag.username, u.username),
                    'role', pm.role, 'is_bot', (ag.id IS NOT NULL), 'description', pm.description
                ) ORDER BY (ag.id IS NOT NULL) ASC, u.name ASC)
                FROM project_member pm
                JOIN "user" u ON u.id = pm.user_id
                LEFT JOIN ai_agent ag ON ag.user_id = u.id
                WHERE pm.project_id = (p.j->>'project_id')::int
            ), '[]'::json)
        )
        FROM p
        """,
        {"project_id": proj["id"]},
    )
    return {**proj, **(detail or {})}


def create_project(
    db: DatabaseClient,
    *,
    key: str,
    name: str,
    description: str = "",
    preset: str = "software",
    team_slug: str | None = None,
    columns: list[dict[str, Any]] | None = None,
    labels: list[dict[str, str] | str] | None = None,
    mcp_enabled: bool = True,
    if_not_exists: bool = False,
) -> dict[str, Any]:
    """Create a project with default columns, issue types, auto-archive setting, and optional labels."""
    clean_key = validate_project_key(key)
    clean_name = name.strip()
    if not clean_name:
        raise ValidationError("Project name cannot be empty.")

    team_row = resolve_team(db, team_slug)
    if if_not_exists:
        try:
            existing = get_project(db, clean_key, team_slug=team_row.get("slug"))
            existing["created"] = False
            return existing
        except NotFoundError:
            pass

    col_specs: list[dict[str, Any]] = []
    if columns:
        for idx, col in enumerate(columns):
            col_specs.append(
                {
                    "name": str(col["name"]).strip(),
                    "state_type": validate_state_type(str(col.get("state_type", "unstarted"))),
                    "color": validate_color(col.get("color"), "#6b7280"),
                    "position": idx,
                    "wip_limit": col.get("wip_limit"),
                    "wip_mode": col.get("wip_mode", "soft"),
                }
            )
    else:
        for idx, col in enumerate(DEFAULT_COLUMNS):
            col_specs.append({**col, "position": idx, "wip_limit": None, "wip_mode": "soft"})

    type_specs = ISSUE_TYPE_PRESETS.get(preset.strip().lower(), ISSUE_TYPE_PRESETS["software"])
    label_specs: list[dict[str, str]] = []
    for raw_label in labels or []:
        if isinstance(raw_label, str):
            lname = raw_label.strip()
            if lname:
                label_specs.append({"name": lname, "color": "#6b7280"})
        elif isinstance(raw_label, dict) and raw_label.get("name"):
            label_specs.append(
                {
                    "name": str(raw_label["name"]).strip(),
                    "color": validate_color(raw_label.get("color"), "#6b7280"),
                }
            )

    owner_id = team_row.get("owner_user_id")
    if not owner_id:
        owner_id = ensure_owner_user(db)["id"]

    created = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        ins_proj AS (
            INSERT INTO project (team_id, key, name, description, mcp_enabled)
            SELECT (p.j->>'team_id')::int, p.j->>'key', p.j->>'name',
                   COALESCE(p.j->>'description', ''), (p.j->>'mcp_enabled')::boolean
            FROM p
            RETURNING id, key, name, description
        ),
        ins_owner AS (
            INSERT INTO project_member (project_id, user_id, role, source)
            SELECT ins_proj.id, p.j->>'owner_id', 'owner', 'invite'
            FROM ins_proj, p
            ON CONFLICT (project_id, user_id) DO NOTHING
        ),
        ins_bots AS (
            INSERT INTO project_member (project_id, user_id, role, description, source)
            SELECT ins_proj.id, ag.user_id, 'member', COALESCE(ag.instructions, ''), 'invite'
            FROM ins_proj, ai_agent ag, p
            WHERE ag.team_id = (p.j->>'team_id')::int
            ON CONFLICT (project_id, user_id) DO NOTHING
        ),
        ins_cols AS (
            INSERT INTO project_column (project_id, name, state_type, color, position, wip_limit, wip_mode)
            SELECT ins_proj.id,
                   c->>'name',
                   c->>'state_type',
                   COALESCE(c->>'color', '#6b7280'),
                   (c->>'position')::int,
                   CASE WHEN c->>'wip_limit' IS NULL OR c->>'wip_limit' = '' THEN NULL ELSE (c->>'wip_limit')::int END,
                   COALESCE(c->>'wip_mode', 'soft')
            FROM ins_proj, p, jsonb_array_elements(p.j->'columns') AS c
        ),
        ins_types AS (
            INSERT INTO issue_type (project_id, name, color, is_default, position)
            SELECT ins_proj.id,
                   t.elem->>'name',
                   COALESCE(t.elem->>'color', '#0ea5e9'),
                   (t.ord = 1),
                   (t.ord - 1)::int
            FROM ins_proj, p, jsonb_array_elements(p.j->'types') WITH ORDINALITY AS t(elem, ord)
        ),
        ins_setting AS (
            INSERT INTO project_setting (project_id, key, value)
            SELECT ins_proj.id, 'auto_archive', '{"completedDays": null, "canceledDays": null}'::jsonb
            FROM ins_proj
        ),
        ins_labels AS (
            INSERT INTO label (project_id, name, color)
            SELECT ins_proj.id, l->>'name', COALESCE(l->>'color', '#6b7280')
            FROM ins_proj, p, jsonb_array_elements(p.j->'labels') AS l
            ON CONFLICT (project_id, name) DO NOTHING
        )
        SELECT json_build_object('id', id, 'key', key) FROM ins_proj
        """,
        {
            "team_id": team_row["id"],
            "key": clean_key,
            "name": clean_name,
            "description": description.strip(),
            "mcp_enabled": bool(mcp_enabled),
            "owner_id": owner_id,
            "columns": col_specs,
            "types": type_specs,
            "labels": label_specs,
        },
    )
    assert created is not None
    result = get_project(db, str(created["id"]))
    result["created"] = True
    return result


def update_project(
    db: DatabaseClient,
    project_ref: str,
    *,
    name: str | None = None,
    description: str | None = None,
    mcp_enabled: bool | None = None,
    archive: bool | None = None,
) -> dict[str, Any]:
    """Update a project's name, description, MCP flag, or archive state."""
    proj = resolve_project_row(db, project_ref)
    if name is not None and not name.strip():
        raise ValidationError("Project name cannot be empty.")

    db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        upd AS (
            UPDATE project
            SET name = COALESCE(NULLIF(p.j->>'name', ''), name),
                description = CASE WHEN p.j ? 'description' AND p.j->'description' != 'null'::jsonb
                                   THEN p.j->>'description' ELSE description END,
                mcp_enabled = CASE WHEN p.j ? 'mcp_enabled' AND p.j->'mcp_enabled' != 'null'::jsonb
                                   THEN (p.j->>'mcp_enabled')::boolean ELSE mcp_enabled END,
                archived_at = CASE
                    WHEN p.j->>'archive' = 'true' THEN COALESCE(archived_at, now())
                    WHEN p.j->>'archive' = 'false' THEN NULL
                    ELSE archived_at
                END
            FROM p
            WHERE project.id = (p.j->>'id')::int
            RETURNING project.id
        )
        SELECT json_build_object('id', id) FROM upd
        """,
        {
            "id": proj["id"],
            "name": name.strip() if name is not None else None,
            "description": description.strip() if description is not None else None,
            "mcp_enabled": mcp_enabled,
            "archive": archive,
        },
    )
    return get_project(db, str(proj["id"]))


# --- Pipeline States (project_column) -----------------------------------------


def list_states(db: DatabaseClient, project_ref: str) -> list[dict[str, Any]]:
    proj = get_project(db, project_ref)
    return list(proj.get("states", []))


def add_state(
    db: DatabaseClient,
    project_ref: str,
    *,
    name: str,
    state_type: str = "started",
    color: str = "#6b7280",
    wip_limit: int | None = None,
    wip_mode: str = "soft",
) -> dict[str, Any]:
    """Add a new pipeline state/column to a project."""
    proj = resolve_project_row(db, project_ref)
    clean_name = name.strip()
    if not clean_name:
        raise ValidationError("State name cannot be empty.")
    st = validate_state_type(state_type)
    col_color = validate_color(color, "#6b7280")
    if wip_limit is not None and wip_limit <= 0:
        raise ValidationError("wip_limit must be greater than 0.")
    if wip_mode not in ("soft", "hard"):
        raise ValidationError("wip_mode must be 'soft' or 'hard'.")

    row = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        next_pos AS (
            SELECT COALESCE(MAX(position), -1) + 1 AS pos
            FROM project_column, p
            WHERE project_id = (p.j->>'project_id')::int
        ),
        ins AS (
            INSERT INTO project_column (project_id, name, state_type, color, position, wip_limit, wip_mode)
            SELECT (p.j->>'project_id')::int, p.j->>'name', p.j->>'state_type',
                   p.j->>'color', next_pos.pos,
                   CASE WHEN p.j->'wip_limit' = 'null'::jsonb THEN NULL ELSE (p.j->>'wip_limit')::int END,
                   p.j->>'wip_mode'
            FROM p, next_pos
            RETURNING id, project_id, name, state_type, color, position, wip_limit, wip_mode
        )
        SELECT json_build_object(
            'id', id, 'project_id', project_id, 'name', name, 'state_type', state_type,
            'color', color, 'position', position, 'wip_limit', wip_limit, 'wip_mode', wip_mode
        ) FROM ins
        """,
        {
            "project_id": proj["id"],
            "name": clean_name,
            "state_type": st,
            "color": col_color,
            "wip_limit": wip_limit,
            "wip_mode": wip_mode,
        },
    )
    assert row is not None
    return row


def update_state(
    db: DatabaseClient,
    project_ref: str,
    state_name_or_id: str,
    *,
    name: str | None = None,
    state_type: str | None = None,
    color: str | None = None,
    wip_limit: int | None = None,
    clear_wip_limit: bool = False,
    wip_mode: str | None = None,
) -> dict[str, Any]:
    """Update a project pipeline column by name or ID."""
    proj = resolve_project_row(db, project_ref)
    target = resolve_column(db, proj["id"], state_name_or_id)
    st = validate_state_type(state_type) if state_type else None
    col_color = validate_color(color) if color else None
    if wip_limit is not None and wip_limit <= 0:
        raise ValidationError("wip_limit must be greater than 0.")
    if wip_mode is not None and wip_mode not in ("soft", "hard"):
        raise ValidationError("wip_mode must be 'soft' or 'hard'.")

    row = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        upd AS (
            UPDATE project_column
            SET name = COALESCE(NULLIF(p.j->>'name', ''), name),
                state_type = COALESCE(NULLIF(p.j->>'state_type', ''), state_type),
                color = COALESCE(NULLIF(p.j->>'color', ''), color),
                wip_limit = CASE
                    WHEN (p.j->>'clear_wip')::boolean THEN NULL
                    WHEN p.j->'wip_limit' != 'null'::jsonb THEN (p.j->>'wip_limit')::int
                    ELSE wip_limit
                END,
                wip_mode = COALESCE(NULLIF(p.j->>'wip_mode', ''), wip_mode)
            FROM p
            WHERE id = (p.j->>'id')::int
            RETURNING id, project_id, name, state_type, color, position, wip_limit, wip_mode
        )
        SELECT json_build_object(
            'id', id, 'project_id', project_id, 'name', name, 'state_type', state_type,
            'color', color, 'position', position, 'wip_limit', wip_limit, 'wip_mode', wip_mode
        ) FROM upd
        """,
        {
            "id": target["id"],
            "name": name.strip() if name else None,
            "state_type": st,
            "color": col_color,
            "wip_limit": wip_limit,
            "clear_wip": clear_wip_limit,
            "wip_mode": wip_mode,
        },
    )
    assert row is not None
    return row


def delete_state(
    db: DatabaseClient,
    project_ref: str,
    state_name_or_id: str,
    *,
    move_to: str | None = None,
) -> dict[str, Any]:
    """Delete an empty pipeline column, optionally moving its issues first."""
    proj = resolve_project_row(db, project_ref)
    target = resolve_column(db, proj["id"], state_name_or_id)
    dest_id: int | None = None
    if move_to:
        dest = resolve_column(db, proj["id"], move_to)
        if dest["id"] == target["id"]:
            raise ValidationError("move_to state must be different from the state being deleted.")
        dest_id = dest["id"]

    count_row = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j)
        SELECT json_build_object('n', count(*)::int)
        FROM issue, p
        WHERE column_id = (p.j->>'col_id')::int
        """,
        {"col_id": target["id"]},
    )
    issue_count = int((count_row or {}).get("n", 0))
    if issue_count > 0 and dest_id is None:
        raise ValidationError(
            f"State {target['name']!r} still has {issue_count} issue(s). Pass --move-to <state> to migrate them first."
        )

    res = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        moved AS (
            UPDATE issue
            SET column_id = (p.j->>'dest_id')::int, updated_at = now()
            FROM p
            WHERE (p.j->>'dest_id') IS NOT NULL
              AND issue.column_id = (p.j->>'col_id')::int
            RETURNING issue.id
        ),
        del AS (
            DELETE FROM project_column
            WHERE id = (SELECT (j->>'col_id')::int FROM p)
            RETURNING id, name
        )
        SELECT json_build_object(
            'deleted', true,
            'id', (SELECT id FROM del),
            'name', (SELECT name FROM del),
            'moved_issues', (SELECT count(*)::int FROM moved)
        )
        """,
        {"col_id": target["id"], "dest_id": dest_id},
    )
    assert res is not None
    return res


def resolve_column(db: DatabaseClient, project_id: int, state_query: str) -> dict[str, Any]:
    """Match a project column by ID, exact/case-insensitive name, or state_type."""
    raw = str(state_query).strip()
    if not raw:
        raise ValidationError("State cannot be empty.")
    col_id = int(raw) if raw.isdigit() else None
    row = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j)
        SELECT json_build_object(
            'id', c.id, 'project_id', c.project_id, 'name', c.name,
            'state_type', c.state_type, 'color', c.color, 'position', c.position
        )
        FROM project_column c, p
        WHERE c.project_id = (p.j->>'project_id')::int
          AND (
            ((p.j->>'id') IS NOT NULL AND c.id = (p.j->>'id')::int)
            OR lower(c.name) = lower(p.j->>'q')
            OR lower(c.state_type) = lower(p.j->>'q')
          )
        ORDER BY
          CASE
            WHEN (p.j->>'id') IS NOT NULL AND c.id = (p.j->>'id')::int THEN 0
            WHEN lower(c.name) = lower(p.j->>'q') THEN 1
            ELSE 2
          END,
          c.position ASC
        LIMIT 1
        """,
        {"project_id": project_id, "id": col_id, "q": raw},
    )
    if not row:
        available = db.query_list(
            """
            WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j)
            SELECT COALESCE(json_agg(json_build_object('name', name, 'state_type', state_type) ORDER BY position), '[]'::json)
            FROM project_column, p WHERE project_id = (p.j->>'project_id')::int
            """,
            {"project_id": project_id},
        )
        names = ", ".join(f"{c['name']} ({c['state_type']})" for c in available)
        raise NotFoundError(f"State {state_query!r} not found in project. Available: {names}")
    return row


# --- Labels -------------------------------------------------------------------


def list_labels(db: DatabaseClient, project_ref: str) -> list[dict[str, Any]]:
    proj = get_project(db, project_ref)
    return list(proj.get("labels", []))


def create_label(
    db: DatabaseClient,
    project_ref: str,
    *,
    name: str,
    color: str = "#6b7280",
) -> dict[str, Any]:
    """Idempotently create or update a project label."""
    proj = resolve_project_row(db, project_ref)
    clean_name = name.strip()
    if not clean_name:
        raise ValidationError("Label name cannot be empty.")
    col_color = validate_color(color, "#6b7280")
    row = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        ins AS (
            INSERT INTO label (project_id, name, color)
            SELECT (p.j->>'project_id')::int, p.j->>'name', p.j->>'color'
            FROM p
            ON CONFLICT (project_id, name) DO UPDATE SET color = EXCLUDED.color
            RETURNING id, project_id, name, color
        )
        SELECT json_build_object('id', id, 'project_id', project_id, 'name', name, 'color', color)
        FROM ins
        """,
        {"project_id": proj["id"], "name": clean_name, "color": col_color},
    )
    assert row is not None
    return row


def update_label(
    db: DatabaseClient,
    project_ref: str,
    label_name: str,
    *,
    new_name: str | None = None,
    color: str | None = None,
) -> dict[str, Any]:
    proj = resolve_project_row(db, project_ref)
    col_color = validate_color(color) if color else None
    row = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        upd AS (
            UPDATE label
            SET name = COALESCE(NULLIF(p.j->>'new_name', ''), name),
                color = COALESCE(NULLIF(p.j->>'color', ''), color)
            FROM p
            WHERE project_id = (p.j->>'project_id')::int
              AND lower(name) = lower(p.j->>'old_name')
            RETURNING id, project_id, name, color
        )
        SELECT json_build_object('id', id, 'project_id', project_id, 'name', name, 'color', color)
        FROM upd
        """,
        {
            "project_id": proj["id"],
            "old_name": label_name.strip(),
            "new_name": new_name.strip() if new_name else None,
            "color": col_color,
        },
    )
    if not row:
        raise NotFoundError(f"Label {label_name!r} not found in project {proj['key']}.")
    return row


def delete_label(db: DatabaseClient, project_ref: str, label_name: str) -> dict[str, Any]:
    proj = resolve_project_row(db, project_ref)
    row = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        del AS (
            DELETE FROM label
            WHERE project_id = (SELECT (j->>'project_id')::int FROM p)
              AND lower(name) = lower((SELECT j->>'name' FROM p))
            RETURNING id, name
        )
        SELECT json_build_object('deleted', true, 'id', id, 'name', name) FROM del
        """,
        {"project_id": proj["id"], "name": label_name.strip()},
    )
    if not row:
        raise NotFoundError(f"Label {label_name!r} not found in project {proj['key']}.")
    return row


# --- Bots & Workers -----------------------------------------------------------


def list_bots(db: DatabaseClient, *, team_slug: str | None = None) -> list[dict[str, Any]]:
    """List registered AI bots/workers with active workload and recent activity."""
    return db.query_list(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        bot_issues AS (
            SELECT
                uid AS user_id,
                count(DISTINCT i.id) FILTER (WHERE c.state_type = 'started')::int AS in_progress,
                count(DISTINCT i.id) FILTER (WHERE c.state_type IN ('backlog', 'unstarted'))::int AS queued,
                count(DISTINCT i.id) FILTER (WHERE c.state_type = 'completed')::int AS completed,
                count(DISTINCT i.id)::int AS total_assigned
            FROM issue i
            JOIN project_column c ON c.id = i.column_id
            CROSS JOIN LATERAL (
                VALUES (i.delegate_user_id), (i.assignee_user_id)
            ) v(uid)
            WHERE i.archived_at IS NULL AND uid IS NOT NULL
            GROUP BY uid
        ),
        bot_projects AS (
            SELECT pm.user_id,
                   COALESCE(json_agg(pr.key ORDER BY pr.key), '[]'::json) AS projects
            FROM project_member pm
            JOIN project pr ON pr.id = pm.project_id
            WHERE pr.archived_at IS NULL
            GROUP BY pm.user_id
        ),
        bot_last_act AS (
            SELECT actor_user_id AS user_id, max(created_at) AS last_activity_at
            FROM issue_activity
            WHERE actor_user_id IS NOT NULL
            GROUP BY actor_user_id
        )
        SELECT COALESCE(json_agg(row_obj ORDER BY row_obj->>'username'), '[]'::json)
        FROM (
            SELECT json_build_object(
                'id', a.id,
                'user_id', a.user_id,
                'username', a.username,
                'name', u.name,
                'kind', a.kind,
                'team_slug', t.slug,
                'instructions', COALESCE(a.instructions, ''),
                'projects', COALESCE(bp.projects, '[]'::json),
                'workload', json_build_object(
                    'in_progress', COALESCE(bi.in_progress, 0),
                    'queued', COALESCE(bi.queued, 0),
                    'completed', COALESCE(bi.completed, 0),
                    'total', COALESCE(bi.total_assigned, 0)
                ),
                'last_activity_at', bla.last_activity_at
            ) AS row_obj
            FROM ai_agent a
            JOIN "user" u ON u.id = a.user_id
            JOIN team t ON t.id = a.team_id
            LEFT JOIN bot_issues bi ON bi.user_id = a.user_id
            LEFT JOIN bot_projects bp ON bp.user_id = a.user_id
            LEFT JOIN bot_last_act bla ON bla.user_id = a.user_id
            JOIN p ON true
            WHERE p.j->>'team_slug' IS NULL
               OR lower(COALESCE(t.slug, t.id::text)) = lower(p.j->>'team_slug')
        ) sub
        """,
        {"team_slug": team_slug},
    )


def register_bot(
    db: DatabaseClient,
    *,
    handle: str,
    name: str | None = None,
    instructions: str = "",
    project_refs: list[str] | None = None,
    all_projects: bool = True,
    team_slug: str | None = None,
) -> dict[str, Any]:
    """Register an Orca bot/worker and attach it to specified (or all) projects."""
    team_row = resolve_team(db, team_slug)
    owner_id = team_row.get("owner_user_id") or ensure_owner_user(db)["id"]
    pids: list[int] = []
    if project_refs:
        for pref in project_refs:
            pids.append(resolve_project_row(db, pref, team_slug=team_row.get("slug"))["id"])
    elif all_projects:
        rows = db.query_list(
            """
            WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j)
            SELECT COALESCE(json_agg(json_build_object('id', id)), '[]'::json)
            FROM project, p
            WHERE team_id = (p.j->>'team_id')::int AND archived_at IS NULL
            """,
            {"team_id": team_row["id"]},
        )
        pids = [int(r["id"]) for r in rows]

    bot = ensure_bot_agent(
        db,
        team_row["id"],
        owner_id,
        handle=handle,
        display_name=name,
        instructions=instructions,
        project_ids=pids,
    )
    bot["attached_project_count"] = len(pids)
    return bot
