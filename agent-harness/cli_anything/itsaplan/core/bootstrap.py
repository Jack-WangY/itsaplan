"""Idempotent local bootstrap for workspace, team, owner, bots, and default hub project."""

from __future__ import annotations

import re
import uuid
from typing import Any

from cli_anything.itsaplan.core.db import DatabaseClient, NotFoundError, ValidationError

DEFAULT_WORKSPACE_NAME = "Orca Portfolio"
DEFAULT_TEAM_NAME = "Orca Ops"
DEFAULT_TEAM_SLUG = "orca"
DEFAULT_OWNER_EMAIL = "owner@itsaplan.local"
DEFAULT_OWNER_NAME = "Local Owner"
DEFAULT_PROJECT_KEY = "ORCA"
DEFAULT_PROJECT_NAME = "Orca Operations"
DEFAULT_PROJECT_DESCRIPTION = (
    "Central Orca operations hub for cross-project activity logs, fixes, builds, and PMO tracking."
)

DEFAULT_BOTS: tuple[dict[str, str], ...] = (
    {
        "username": "master-of-everything",
        "name": "Master of Everything",
        "instructions": "Top-level Orca coordinator across all projects and bots.",
    },
    {
        "username": "portfolio-pm",
        "name": "Portfolio PM",
        "instructions": "PMO agent maintaining projects, pipeline states, labels, and bot assignments.",
    },
    {
        "username": "engineering-lead",
        "name": "Engineering Lead",
        "instructions": "Engineering orchestration and technical delivery lead.",
    },
    {
        "username": "game-studio",
        "name": "Game Studio",
        "instructions": "Game production pipeline and build lead.",
    },
)

DEFAULT_COLUMNS: tuple[dict[str, str], ...] = (
    {"name": "Backlog", "state_type": "backlog", "color": "#71717a"},
    {"name": "Todo", "state_type": "unstarted", "color": "#6b7280"},
    {"name": "In Progress", "state_type": "started", "color": "#eab308"},
    {"name": "Done", "state_type": "completed", "color": "#22c55e"},
    {"name": "Canceled", "state_type": "canceled", "color": "#ef4444"},
)

DEFAULT_HUB_LABELS: tuple[dict[str, str], ...] = (
    {"name": "activity", "color": "#0ea5e9"},
    {"name": "fix", "color": "#e11d48"},
    {"name": "build", "color": "#8b5cf6"},
    {"name": "release", "color": "#22c55e"},
    {"name": "blocked", "color": "#f97316"},
    {"name": "pmo", "color": "#14b8a6"},
    {"name": "incident", "color": "#dc2626"},
)

ISSUE_TYPE_PRESETS: dict[str, list[dict[str, str]]] = {
    "general": [{"name": "Task", "color": "#0ea5e9"}],
    "software": [
        {"name": "Feature", "color": "#8b5cf6"},
        {"name": "Bug", "color": "#e11d48"},
        {"name": "Task", "color": "#0ea5e9"},
        {"name": "Tech debt", "color": "#f97316"},
        {"name": "Research", "color": "#14b8a6"},
    ],
    "product": [
        {"name": "Epic", "color": "#8b5cf6"},
        {"name": "Feature", "color": "#0ea5e9"},
        {"name": "Feedback", "color": "#eab308"},
        {"name": "Research", "color": "#14b8a6"},
    ],
    "operations": [
        {"name": "Request", "color": "#0ea5e9"},
        {"name": "Process", "color": "#8b5cf6"},
        {"name": "Purchase", "color": "#22c55e"},
        {"name": "Maintenance", "color": "#f97316"},
    ],
}


def slugify_handle(raw: str) -> str:
    """Normalize a bot or user handle to lowercase alphanumeric + hyphens."""
    slug = re.sub(r"[^a-z0-9]+", "-", raw.strip().lower()).strip("-")
    if not slug:
        raise ValidationError(f"Invalid handle: {raw!r}")
    return slug[:48]


def ensure_owner_user(
    db: DatabaseClient,
    *,
    email: str = DEFAULT_OWNER_EMAIL,
    name: str = DEFAULT_OWNER_NAME,
) -> dict[str, Any]:
    """Return an existing owner/human user, or create a local god owner if DB has none."""
    existing = db.query_one(
        """
        SELECT json_build_object(
            'id', u.id, 'name', u.name, 'email', u.email,
            'username', u.username, 'role', u.role, 'created', false
        )
        FROM "user" u
        LEFT JOIN ai_agent a ON a.user_id = u.id
        WHERE a.id IS NULL
        ORDER BY CASE WHEN u.role = 'god' THEN 0 ELSE 1 END, u.created_at ASC
        LIMIT 1
        """
    )
    if existing:
        return existing

    user_id = f"local-owner-{uuid.uuid4().hex[:12]}"
    username = slugify_handle(email.split("@", 1)[0] or "owner")
    created = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        ins AS (
            INSERT INTO "user" (id, name, email, email_verified, username, display_username, role, active)
            SELECT p.j->>'id', p.j->>'name', lower(p.j->>'email'), true,
                   p.j->>'username', p.j->>'username', 'god', true
            FROM p
            RETURNING id, name, email, username, role
        )
        SELECT json_build_object(
            'id', id, 'name', name, 'email', email,
            'username', username, 'role', role, 'created', true
        )
        FROM ins
        """,
        {"id": user_id, "name": name, "email": email, "username": username},
    )
    assert created is not None
    return created


def ensure_workspace_and_team(
    db: DatabaseClient,
    owner_user_id: str,
    *,
    workspace_name: str = DEFAULT_WORKSPACE_NAME,
    team_name: str = DEFAULT_TEAM_NAME,
    team_slug: str = DEFAULT_TEAM_SLUG,
) -> dict[str, Any]:
    """Idempotently ensure a workspace and team exist for local Orca operations."""
    clean_slug = slugify_handle(team_slug)
    result = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        existing_ws AS (
            SELECT w.id, w.name
            FROM workspace w
            ORDER BY CASE WHEN lower(w.name) = lower((SELECT j->>'workspace_name' FROM p)) THEN 0 ELSE 1 END,
                     w.id ASC
            LIMIT 1
        ),
        inserted_ws AS (
            INSERT INTO workspace (name, team_creation, sharing_enabled)
            SELECT p.j->>'workspace_name', 'owner', true
            FROM p
            WHERE NOT EXISTS (SELECT 1 FROM existing_ws)
            RETURNING id, name
        ),
        ws AS (
            SELECT id, name, false AS created FROM existing_ws
            UNION ALL
            SELECT id, name, true AS created FROM inserted_ws
        ),
        ensure_wm AS (
            INSERT INTO workspace_manager (workspace_id, user_id, role)
            SELECT ws.id, p.j->>'owner_id', 'owner'
            FROM ws, p
            WHERE NOT EXISTS (
                SELECT 1 FROM workspace_manager wm
                WHERE wm.workspace_id = ws.id AND wm.role = 'owner'
            )
            ON CONFLICT (workspace_id, user_id) DO NOTHING
            RETURNING workspace_id
        ),
        existing_team AS (
            SELECT t.id, t.workspace_id, t.name, t.slug, t.mcp_enabled
            FROM team t
            WHERE t.slug = (SELECT j->>'team_slug' FROM p)
               OR t.workspace_id = (SELECT id FROM ws)
            ORDER BY CASE WHEN t.slug = (SELECT j->>'team_slug' FROM p) THEN 0 ELSE 1 END, t.id ASC
            LIMIT 1
        ),
        inserted_team AS (
            INSERT INTO team (workspace_id, name, slug, mcp_enabled)
            SELECT ws.id, p.j->>'team_name', p.j->>'team_slug', true
            FROM ws, p
            WHERE NOT EXISTS (SELECT 1 FROM existing_team)
            RETURNING id, workspace_id, name, slug, mcp_enabled
        ),
        tm AS (
            SELECT id, workspace_id, name, slug, mcp_enabled, false AS created FROM existing_team
            UNION ALL
            SELECT id, workspace_id, name, slug, mcp_enabled, true AS created FROM inserted_team
        ),
        ensure_tm_member AS (
            INSERT INTO team_member (team_id, user_id, role, source)
            SELECT tm.id, p.j->>'owner_id', 'owner', 'invite'
            FROM tm, p
            ON CONFLICT (team_id, user_id) DO NOTHING
            RETURNING team_id
        )
        SELECT json_build_object(
            'workspace', json_build_object('id', ws.id, 'name', ws.name, 'created', ws.created),
            'team', json_build_object(
                'id', tm.id, 'workspace_id', tm.workspace_id, 'name', tm.name,
                'slug', tm.slug, 'mcp_enabled', tm.mcp_enabled, 'created', tm.created
            )
        )
        FROM ws, tm
        """,
        {
            "owner_id": owner_user_id,
            "workspace_name": workspace_name,
            "team_name": team_name,
            "team_slug": clean_slug,
        },
    )
    assert result is not None
    return result


def ensure_bot_agent(
    db: DatabaseClient,
    team_id: int,
    owner_user_id: str,
    *,
    handle: str,
    display_name: str | None = None,
    instructions: str = "",
    project_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Idempotently register an Orca bot/worker as an external ai_agent + backing bot user."""
    username = slugify_handle(handle)
    name = (display_name or handle).strip() or username
    bot_user_id = f"orca-bot-{username}-{uuid.uuid4().hex[:8]}"
    bot_email = f"{username}@bots.itsaplan.local"

    existing = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j)
        SELECT json_build_object(
            'id', a.id, 'team_id', a.team_id, 'user_id', a.user_id,
            'username', a.username, 'name', u.name, 'kind', a.kind,
            'instructions', a.instructions, 'created', false
        )
        FROM ai_agent a
        JOIN "user" u ON u.id = a.user_id
        JOIN p ON true
        WHERE a.team_id = (p.j->>'team_id')::int
          AND (lower(a.username) = lower(p.j->>'username') OR lower(u.name) = lower(p.j->>'name'))
        LIMIT 1
        """,
        {"team_id": team_id, "username": username, "name": name},
    )

    if existing is None:
        existing = db.query_one(
            """
            WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
            ins_u AS (
                INSERT INTO "user" (id, name, email, email_verified, username, display_username, role, active)
                SELECT p.j->>'bot_user_id', p.j->>'name', p.j->>'bot_email', true,
                       NULL, p.j->>'username', 'user', true
                FROM p
                ON CONFLICT (email) DO UPDATE SET name = EXCLUDED.name
                RETURNING id, name
            ),
            ins_tm AS (
                INSERT INTO team_member (team_id, user_id, role, source)
                SELECT (p.j->>'team_id')::int, ins_u.id, 'agent', 'invite'
                FROM p, ins_u
                ON CONFLICT (team_id, user_id) DO NOTHING
            ),
            ins_agent AS (
                INSERT INTO ai_agent (team_id, user_id, username, kind, instructions, owner_user_id, runner_scope)
                SELECT (p.j->>'team_id')::int, ins_u.id, p.j->>'username', 'external',
                       NULLIF(p.j->>'instructions', ''), p.j->>'owner_id', 'team'
                FROM p, ins_u
                RETURNING id, team_id, user_id, username, kind, instructions
            )
            SELECT json_build_object(
                'id', a.id, 'team_id', a.team_id, 'user_id', a.user_id,
                'username', a.username, 'name', ins_u.name, 'kind', a.kind,
                'instructions', a.instructions, 'created', true
            )
            FROM ins_agent a, ins_u
            """,
            {
                "team_id": team_id,
                "bot_user_id": bot_user_id,
                "bot_email": bot_email,
                "username": username,
                "name": name,
                "instructions": instructions,
                "owner_id": owner_user_id,
            },
        )
        assert existing is not None
    else:
        # Ensure team_member row exists for existing bot too.
        db.query_one(
            """
            WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
            ins AS (
                INSERT INTO team_member (team_id, user_id, role, source)
                SELECT (p.j->>'team_id')::int, p.j->>'user_id', 'agent', 'invite'
                FROM p
                ON CONFLICT (team_id, user_id) DO NOTHING
                RETURNING user_id
            )
            SELECT json_build_object('ok', true)
            """,
            {"team_id": team_id, "user_id": existing["user_id"]},
        )

    if project_ids:
        db.query_one(
            """
            WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
            pids AS (
                SELECT (jsonb_array_elements_text(p.j->'project_ids'))::int AS project_id,
                       p.j->>'user_id' AS user_id,
                       COALESCE(p.j->>'description', '') AS description
                FROM p
            ),
            ins AS (
                INSERT INTO project_member (project_id, user_id, role, description, source)
                SELECT project_id, user_id, 'member', description, 'invite'
                FROM pids
                ON CONFLICT (project_id, user_id) DO NOTHING
                RETURNING project_id
            )
            SELECT json_build_object('attached', (SELECT count(*)::int FROM ins))
            """,
            {
                "project_ids": project_ids,
                "user_id": existing["user_id"],
                "description": instructions or f"Orca bot: {existing['name']}",
            },
        )
    return existing


def attach_human_user(
    db: DatabaseClient,
    email: str,
    *,
    promote_owner: bool = False,
) -> dict[str, Any]:
    """Attach an existing Web UI user to all local workspaces, teams, and projects."""
    target = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j)
        SELECT json_build_object('id', id, 'name', name, 'email', email, 'role', role)
        FROM "user", p
        WHERE lower(email) = lower(p.j->>'email')
        LIMIT 1
        """,
        {"email": email.strip()},
    )
    if not target:
        raise NotFoundError(f"No user found with email {email!r}")

    res = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        upd_role AS (
            UPDATE "user"
            SET role = CASE WHEN (p.j->>'promote')::boolean THEN 'god' ELSE role END
            FROM p
            WHERE id = p.j->>'user_id'
            RETURNING id, role
        ),
        ins_wm AS (
            INSERT INTO workspace_manager (workspace_id, user_id, role)
            SELECT w.id, p.j->>'user_id', 'admin'
            FROM workspace w, p
            ON CONFLICT (workspace_id, user_id) DO NOTHING
            RETURNING workspace_id
        ),
        ins_tm AS (
            INSERT INTO team_member (team_id, user_id, role, source)
            SELECT t.id, p.j->>'user_id',
                   CASE WHEN (p.j->>'promote')::boolean THEN 'owner' ELSE 'manager' END,
                   'invite'
            FROM team t, p
            ON CONFLICT (team_id, user_id) DO UPDATE
                SET role = CASE WHEN (SELECT (j->>'promote')::boolean FROM p) THEN 'owner' ELSE team_member.role END
            RETURNING team_id
        ),
        ins_pm AS (
            INSERT INTO project_member (project_id, user_id, role, source)
            SELECT pr.id, p.j->>'user_id', 'owner', 'invite'
            FROM project pr, p
            ON CONFLICT (project_id, user_id) DO UPDATE SET role = 'owner'
            RETURNING project_id
        )
        SELECT json_build_object(
            'user_id', (SELECT id FROM upd_role),
            'role', (SELECT role FROM upd_role),
            'workspaces_attached', (SELECT count(*)::int FROM ins_wm),
            'teams_attached', (SELECT count(*)::int FROM ins_tm),
            'projects_attached', (SELECT count(*)::int FROM ins_pm)
        )
        """,
        {"user_id": target["id"], "promote": bool(promote_owner)},
    )
    assert res is not None
    return {**target, **res}


def bootstrap_local(
    db: DatabaseClient,
    *,
    workspace_name: str = DEFAULT_WORKSPACE_NAME,
    team_name: str = DEFAULT_TEAM_NAME,
    team_slug: str = DEFAULT_TEAM_SLUG,
    owner_email: str = DEFAULT_OWNER_EMAIL,
    owner_name: str = DEFAULT_OWNER_NAME,
    default_project_key: str | None = DEFAULT_PROJECT_KEY,
    default_project_name: str = DEFAULT_PROJECT_NAME,
    seed_bots: bool = True,
) -> dict[str, Any]:
    """Run idempotent local workspace, team, bot, and hub project setup."""
    from cli_anything.itsaplan.core.projects import create_project, get_project

    # Verify core schema tables are present.
    schema_check = db.query_one(
        """
        SELECT json_build_object(
            'ready', (
                SELECT count(*)::int FROM information_schema.tables
                WHERE table_schema = 'public'
                  AND table_name IN ('user', 'workspace', 'team', 'project', 'project_column', 'issue', 'issue_activity', 'label', 'ai_agent')
            ) = 9
        )
        """
    )
    if not schema_check or not schema_check.get("ready"):
        raise ValidationError(
            "Database schema is incomplete. Run `bun run db:migrate` or restart the Docker migrate service."
        )

    owner = ensure_owner_user(db, email=owner_email, name=owner_name)
    ws_team = ensure_workspace_and_team(
        db,
        owner["id"],
        workspace_name=workspace_name,
        team_name=team_name,
        team_slug=team_slug,
    )
    team_row = ws_team["team"]

    hub_project: dict[str, Any] | None = None
    if default_project_key:
        try:
            hub_project = get_project(db, default_project_key, team_slug=team_row["slug"])
            hub_project["created"] = False
        except NotFoundError:
            hub_project = create_project(
                db,
                key=default_project_key,
                name=default_project_name,
                description=DEFAULT_PROJECT_DESCRIPTION,
                preset="software",
                team_slug=team_row["slug"],
                labels=list(DEFAULT_HUB_LABELS),
                mcp_enabled=True,
            )
            hub_project["created"] = True

    bots: list[dict[str, Any]] = []
    if seed_bots:
        all_projects = db.query_list(
            """
            WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j)
            SELECT COALESCE(json_agg(json_build_object('id', id)), '[]'::json)
            FROM project, p
            WHERE team_id = (p.j->>'team_id')::int AND archived_at IS NULL
            """,
            {"team_id": team_row["id"]},
        )
        project_ids = [int(r["id"]) for r in all_projects]
        for bot_spec in DEFAULT_BOTS:
            bots.append(
                ensure_bot_agent(
                    db,
                    team_row["id"],
                    owner["id"],
                    handle=bot_spec["username"],
                    display_name=bot_spec["name"],
                    instructions=bot_spec["instructions"],
                    project_ids=project_ids,
                )
            )

    api_health = db.check_api_health()
    return {
        "ok": True,
        "owner": owner,
        "workspace": ws_team["workspace"],
        "team": team_row,
        "default_project": (
            {
                "id": hub_project["id"],
                "key": hub_project["key"],
                "name": hub_project["name"],
                "ref": hub_project["ref"],
                "url": hub_project["url"],
                "created": hub_project.get("created", False),
            }
            if hub_project
            else None
        ),
        "bots": [
            {
                "id": b["id"],
                "username": b["username"],
                "name": b["name"],
                "created": b.get("created", False),
            }
            for b in bots
        ],
        "api": api_health,
        "app_url": db.config.app_url,
    }
