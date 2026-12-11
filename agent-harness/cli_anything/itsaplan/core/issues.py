"""Issue CRUD, state transitions, bot delegation, labels, and comments."""

from __future__ import annotations

import re
from typing import Any

from cli_anything.itsaplan.core.bootstrap import ensure_bot_agent, ensure_owner_user
from cli_anything.itsaplan.core.db import DatabaseClient, NotFoundError, ValidationError
from cli_anything.itsaplan.core.projects import resolve_column, resolve_project_row

ISSUE_KEY_RE = re.compile(r"^([A-Za-z][A-Za-z0-9]{0,9})-(\d+)$")
VALID_PRIORITIES = ("urgent", "high", "medium", "low")


def validate_priority(priority: str | None) -> str | None:
    if priority is None or priority == "" or priority.lower() == "none":
        return None
    p = priority.strip().lower()
    if p not in VALID_PRIORITIES:
        raise ValidationError(
            f"Invalid priority {priority!r}. Must be one of: {', '.join(VALID_PRIORITIES)} (or none)."
        )
    return p


def parse_issue_ref(issue_ref: str) -> tuple[str | None, int | None, int | None]:
    """Parse 'ORCA-42' -> ('ORCA', 42, None) or '42' -> (None, None, 42)."""
    raw = str(issue_ref).strip()
    if not raw:
        raise ValidationError("Issue reference cannot be empty.")
    m = ISSUE_KEY_RE.match(raw)
    if m:
        return m.group(1).upper(), int(m.group(2)), None
    if raw.isdigit():
        return None, None, int(raw)
    raise ValidationError(
        f"Invalid issue reference {issue_ref!r}. Expected KEY-NUMBER (e.g. ORCA-1) or numeric issue ID."
    )


def resolve_actor(
    db: DatabaseClient,
    *,
    team_id: int,
    project_id: int | None = None,
    bot: str | None = None,
) -> dict[str, Any]:
    """Resolve the acting user/bot for authorship and attribution."""
    owner = ensure_owner_user(db)
    if bot:
        agent = ensure_bot_agent(
            db,
            team_id,
            owner["id"],
            handle=bot,
            display_name=bot,
            project_ids=[project_id] if project_id is not None else None,
        )
        return {"user_id": agent["user_id"], "name": agent["name"], "username": agent["username"], "is_bot": True}
    return {"user_id": owner["id"], "name": owner["name"], "username": owner.get("username"), "is_bot": False}


def resolve_user_by_identifier(db: DatabaseClient, identifier: str) -> dict[str, Any] | None:
    """Resolve a human or bot user by ID, email, username, agent username, or name."""
    raw = identifier.strip()
    if not raw:
        return None
    return db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j)
        SELECT json_build_object(
            'id', u.id, 'name', u.name, 'email', u.email,
            'username', COALESCE(ag.username, u.username), 'is_bot', (ag.id IS NOT NULL)
        )
        FROM "user" u
        LEFT JOIN ai_agent ag ON ag.user_id = u.id
        JOIN p ON true
        WHERE u.id = p.j->>'q'
           OR lower(u.email) = lower(p.j->>'q')
           OR lower(COALESCE(u.username, '')) = lower(p.j->>'q')
           OR lower(COALESCE(ag.username, '')) = lower(p.j->>'q')
           OR lower(u.name) = lower(p.j->>'q')
        LIMIT 1
        """,
        {"q": raw},
    )


def resolve_issue_row(db: DatabaseClient, issue_ref: str) -> dict[str, Any]:
    """Resolve an issue by KEY-NUMBER or numeric ID."""
    proj_key, seq_num, issue_id = parse_issue_ref(issue_ref)
    row = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j)
        SELECT json_build_object(
            'id', i.id,
            'key', pr.key || '-' || i.sequence_number,
            'sequence_number', i.sequence_number,
            'project_id', pr.id,
            'project_key', pr.key,
            'project_name', pr.name,
            'team_id', t.id,
            'team_slug', t.slug,
            'column_id', c.id,
            'state', c.name,
            'state_type', c.state_type,
            'type_id', i.type_id,
            'type_name', it.name,
            'title', i.title,
            'description', i.description,
            'priority', i.priority,
            'assignee_user_id', i.assignee_user_id,
            'assignee_name', au.name,
            'delegate_user_id', i.delegate_user_id,
            'delegate_name', du.name,
            'delegate_username', da.username,
            'created_by_user_id', i.created_by_user_id,
            'start_date', i.start_date,
            'due_date', i.due_date,
            'archived_at', i.archived_at,
            'created_at', i.created_at,
            'updated_at', i.updated_at,
            'labels', COALESCE((
                SELECT json_agg(l.name ORDER BY l.name)
                FROM issue_label il JOIN label l ON l.id = il.label_id
                WHERE il.issue_id = i.id
            ), '[]'::json)
        )
        FROM issue i
        JOIN project pr ON pr.id = i.project_id
        JOIN team t ON t.id = pr.team_id
        JOIN project_column c ON c.id = i.column_id
        LEFT JOIN issue_type it ON it.id = i.type_id
        LEFT JOIN "user" au ON au.id = i.assignee_user_id
        LEFT JOIN "user" du ON du.id = i.delegate_user_id
        LEFT JOIN ai_agent da ON da.user_id = i.delegate_user_id
        JOIN p ON true
        WHERE (
            ((p.j->>'issue_id') IS NOT NULL AND i.id = (p.j->>'issue_id')::int)
            OR (
                (p.j->>'issue_id') IS NULL
                AND upper(pr.key) = upper(p.j->>'proj_key')
                AND i.sequence_number = (p.j->>'seq_num')::int
            )
        )
        ORDER BY i.archived_at NULLS FIRST, i.id ASC
        LIMIT 1
        """,
        {"issue_id": issue_id, "proj_key": proj_key, "seq_num": seq_num},
    )
    if not row:
        raise NotFoundError(f"Issue {issue_ref!r} not found.")
    seg = row.get("team_slug") or str(row["team_id"])
    row["url"] = f"{db.config.app_url}/{seg}/issue/{row['key']}"
    return row


def _ensure_project_labels(db: DatabaseClient, project_id: int, label_names: list[str]) -> list[dict[str, Any]]:
    clean = []
    seen = set()
    for raw in label_names:
        name = raw.strip()
        if name and name.lower() not in seen:
            seen.add(name.lower())
            clean.append(name)
    if not clean:
        return []
    return db.query_list(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        wanted AS (
            SELECT trim(val) AS name
            FROM p, jsonb_array_elements_text(p.j->'names') AS val
            WHERE trim(val) != ''
        )
        INSERT INTO label (project_id, name, color)
        SELECT (p.j->>'project_id')::int, w.name, '#6b7280'
        FROM wanted w, p
        ON CONFLICT (project_id, name) DO NOTHING;

        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        wanted AS (
            SELECT trim(val) AS name
            FROM p, jsonb_array_elements_text(p.j->'names') AS val
            WHERE trim(val) != ''
        )
        SELECT COALESCE(json_agg(json_build_object('id', l.id, 'name', l.name)), '[]'::json)
        FROM label l, p
        WHERE l.project_id = (p.j->>'project_id')::int
          AND lower(l.name) IN (SELECT lower(name) FROM wanted)
        """,
        {"project_id": project_id, "names": clean},
    )


def list_issues(
    db: DatabaseClient,
    *,
    project_ref: str | None = None,
    state: str | None = None,
    state_type: str | None = None,
    priority: str | None = None,
    label: str | None = None,
    bot: str | None = None,
    assignee: str | None = None,
    search: str | None = None,
    include_archived: bool = False,
    limit: int = 50,
) -> list[dict[str, Any]]:
    """List issues across one or all projects with flexible PMO & bot filters."""
    project_id: int | None = None
    if project_ref:
        project_id = resolve_project_row(db, project_ref)["id"]
    clean_priority = validate_priority(priority) if priority else None

    rows = db.query_list(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j)
        SELECT COALESCE(json_agg(row_obj), '[]'::json)
        FROM (
            SELECT json_build_object(
                'id', i.id,
                'key', pr.key || '-' || i.sequence_number,
                'project_key', pr.key,
                'project_name', pr.name,
                'team_id', t.id,
                'team_slug', t.slug,
                'state', c.name,
                'state_type', c.state_type,
                'title', i.title,
                'priority', i.priority,
                'assignee', au.name,
                'bot', COALESCE(da.username, du.name),
                'bot_name', du.name,
                'labels', COALESCE((
                    SELECT json_agg(l.name ORDER BY l.name)
                    FROM issue_label il JOIN label l ON l.id = il.label_id
                    WHERE il.issue_id = i.id
                ), '[]'::json),
                'comment_count', (
                    SELECT count(*)::int FROM issue_activity ia
                    WHERE ia.issue_id = i.id AND ia.kind = 'comment'
                ),
                'due_date', i.due_date,
                'archived_at', i.archived_at,
                'created_at', i.created_at,
                'updated_at', i.updated_at
            ) AS row_obj
            FROM issue i
            JOIN project pr ON pr.id = i.project_id
            JOIN team t ON t.id = pr.team_id
            JOIN project_column c ON c.id = i.column_id
            LEFT JOIN "user" au ON au.id = i.assignee_user_id
            LEFT JOIN "user" du ON du.id = i.delegate_user_id
            LEFT JOIN ai_agent da ON da.user_id = i.delegate_user_id
            JOIN p ON true
            WHERE pr.archived_at IS NULL
              AND ((p.j->>'include_archived')::boolean OR i.archived_at IS NULL)
              AND ((p.j->>'project_id') IS NULL OR i.project_id = (p.j->>'project_id')::int)
              AND (p.j->>'state' IS NULL OR lower(c.name) = lower(p.j->>'state') OR lower(c.state_type) = lower(p.j->>'state'))
              AND (p.j->>'state_type' IS NULL OR lower(c.state_type) = lower(p.j->>'state_type'))
              AND (p.j->>'priority' IS NULL OR lower(COALESCE(i.priority, '')) = lower(p.j->>'priority'))
              AND (
                  p.j->>'label' IS NULL OR EXISTS (
                      SELECT 1 FROM issue_label il JOIN label l ON l.id = il.label_id
                      WHERE il.issue_id = i.id AND lower(l.name) = lower(p.j->>'label')
                  )
              )
              AND (
                  p.j->>'bot' IS NULL
                  OR lower(COALESCE(da.username, '')) = lower(p.j->>'bot')
                  OR lower(COALESCE(du.name, '')) = lower(p.j->>'bot')
              )
              AND (
                  p.j->>'assignee' IS NULL
                  OR lower(COALESCE(au.name, '')) = lower(p.j->>'assignee')
                  OR lower(COALESCE(au.username, '')) = lower(p.j->>'assignee')
                  OR lower(COALESCE(au.email, '')) = lower(p.j->>'assignee')
              )
              AND (
                  p.j->>'search' IS NULL
                  OR i.title ILIKE ('%' || (p.j->>'search') || '%')
                  OR i.description ILIKE ('%' || (p.j->>'search') || '%')
                  OR (pr.key || '-' || i.sequence_number) ILIKE ('%' || (p.j->>'search') || '%')
              )
            ORDER BY i.updated_at DESC, i.id DESC
            LIMIT GREATEST(1, LEAST(((current_setting('itsaplan.params')::jsonb)->>'limit')::int, 500))
        ) sub
        """,
        {
            "project_id": project_id,
            "state": state,
            "state_type": state_type,
            "priority": clean_priority,
            "label": label,
            "bot": bot,
            "assignee": assignee,
            "search": search,
            "include_archived": include_archived,
            "limit": limit,
        },
    )
    for r in rows:
        seg = r.get("team_slug") or str(r["team_id"])
        r["url"] = f"{db.config.app_url}/{seg}/issue/{r['key']}"
    return rows


def show_issue(db: DatabaseClient, issue_ref: str, *, feed_limit: int = 40) -> dict[str, Any]:
    """Return full issue details with comments, change-log activity, and status timeline."""
    row = resolve_issue_row(db, issue_ref)
    extra = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j)
        SELECT json_build_object(
            'status_timeline', COALESCE((
                SELECT json_agg(json_build_object(
                    'state', COALESCE(c.name, s.column_name),
                    'state_type', COALESCE(c.state_type, s.state_type),
                    'entered_at', s.entered_at,
                    'left_at', s.left_at
                ) ORDER BY s.entered_at ASC, s.id ASC)
                FROM issue_status s
                LEFT JOIN project_column c ON c.id = s.column_id
                WHERE s.issue_id = (p.j->>'issue_id')::int
            ), '[]'::json),
            'feed', COALESCE((
                SELECT json_agg(f_obj)
                FROM (
                    SELECT json_build_object(
                        'id', a.id,
                        'kind', a.kind,
                        'reply_to_id', a.reply_to_id,
                        'actor_user_id', a.actor_user_id,
                        'actor_name', COALESCE(a.actor_name, u.name),
                        'actor_bot', ag.username,
                        'body', a.body,
                        'action', a.action,
                        'payload', a.payload,
                        'created_at', a.created_at
                    ) AS f_obj
                    FROM issue_activity a
                    LEFT JOIN "user" u ON u.id = a.actor_user_id
                    LEFT JOIN ai_agent ag ON ag.user_id = a.actor_user_id
                    WHERE a.issue_id = (p.j->>'issue_id')::int
                    ORDER BY a.created_at DESC, a.id DESC
                    LIMIT ((current_setting('itsaplan.params')::jsonb)->>'feed_limit')::int
                ) f_sub
            ), '[]'::json)
        )
        FROM p
        """,
        {"issue_id": row["id"], "feed_limit": max(1, min(feed_limit, 200))},
    )
    return {**row, **(extra or {})}


def _append_references_block(
    description: str,
    *,
    pr_url: str | None = None,
    item_ref: str | None = None,
) -> str:
    refs: list[str] = []
    if pr_url:
        refs.append(f"- PR: {pr_url}")
    if item_ref:
        refs.append(f"- Orca Item: `{item_ref}`")
    if not refs:
        return description
    block = "\n".join(refs)
    if description.strip():
        return f"{description.rstrip()}\n\n### References\n{block}"
    return f"### References\n{block}"


def create_issue(
    db: DatabaseClient,
    *,
    project_ref: str,
    title: str,
    description: str = "",
    state: str | None = None,
    priority: str | None = None,
    issue_type: str | None = None,
    labels: list[str] | None = None,
    bot: str | None = None,
    assignee: str | None = None,
    due_date: str | None = None,
    actor_bot: str | None = None,
    pr_url: str | None = None,
    item_ref: str | None = None,
) -> dict[str, Any]:
    """Create an issue with atomic sequence numbering, status timeline, labels, and bot delegation."""
    clean_title = title.strip()
    if not clean_title:
        raise ValidationError("Issue title cannot be empty.")

    proj = resolve_project_row(db, project_ref)
    clean_priority = validate_priority(priority)

    # Resolve target column (default: first unstarted, else first column).
    if state:
        col = resolve_column(db, proj["id"], state)
    else:
        col = db.query_one(
            """
            WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j)
            SELECT json_build_object('id', id, 'name', name, 'state_type', state_type)
            FROM project_column, p
            WHERE project_id = (p.j->>'project_id')::int
            ORDER BY CASE WHEN state_type = 'unstarted' THEN 0 WHEN state_type = 'backlog' THEN 1 ELSE 2 END,
                     position ASC
            LIMIT 1
            """,
            {"project_id": proj["id"]},
        )
        if not col:
            raise ValidationError(f"Project {proj['key']} has no pipeline columns.")

    # Resolve issue type (optional, defaults to project default type).
    type_row = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j)
        SELECT json_build_object('id', id, 'name', name)
        FROM issue_type, p
        WHERE project_id = (p.j->>'project_id')::int
          AND (p.j->>'type_name' IS NULL OR lower(name) = lower(p.j->>'type_name'))
        ORDER BY CASE WHEN p.j->>'type_name' IS NOT NULL AND lower(name) = lower(p.j->>'type_name') THEN 0
                      WHEN is_default THEN 1 ELSE 2 END,
                 position ASC
        LIMIT 1
        """,
        {"project_id": proj["id"], "type_name": issue_type},
    )

    actor = resolve_actor(db, team_id=proj["team_id"], project_id=proj["id"], bot=actor_bot or bot)

    delegate_user_id: str | None = None
    if bot:
        owner = ensure_owner_user(db)
        bot_row = ensure_bot_agent(
            db,
            proj["team_id"],
            owner["id"],
            handle=bot,
            display_name=bot,
            project_ids=[proj["id"]],
        )
        delegate_user_id = bot_row["user_id"]

    assignee_user_id: str | None = None
    if assignee:
        user_row = resolve_user_by_identifier(db, assignee)
        if not user_row:
            raise NotFoundError(f"Assignee {assignee!r} not found.")
        assignee_user_id = user_row["id"]

    label_rows = _ensure_project_labels(db, proj["id"], labels or [])
    label_ids = [int(l["id"]) for l in label_rows]

    full_desc = _append_references_block(description, pr_url=pr_url, item_ref=item_ref)

    created = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        seq AS (
            UPDATE project
            SET next_sequence = next_sequence + 1
            FROM p
            WHERE project.id = (p.j->>'project_id')::int
            RETURNING next_sequence - 1 AS seq_num
        ),
        pos AS (
            SELECT COALESCE(MAX(position), 0) + 1000 AS next_pos
            FROM issue, p
            WHERE column_id = (p.j->>'column_id')::int
        ),
        ins_issue AS (
            INSERT INTO issue (
                project_id, sequence_number, type_id, column_id,
                assignee_user_id, delegate_user_id, created_by_user_id,
                title, description, priority, due_date, position
            )
            SELECT
                (p.j->>'project_id')::int,
                seq.seq_num,
                CASE WHEN p.j->'type_id' = 'null'::jsonb THEN NULL ELSE (p.j->>'type_id')::int END,
                (p.j->>'column_id')::int,
                NULLIF(p.j->>'assignee_user_id', ''),
                NULLIF(p.j->>'delegate_user_id', ''),
                NULLIF(p.j->>'actor_user_id', ''),
                p.j->>'title',
                COALESCE(p.j->>'description', ''),
                NULLIF(p.j->>'priority', ''),
                CASE WHEN NULLIF(p.j->>'due_date', '') IS NULL THEN NULL ELSE (p.j->>'due_date')::date END,
                pos.next_pos
            FROM p, seq, pos
            RETURNING id, sequence_number, created_at
        ),
        ins_status AS (
            INSERT INTO issue_status (issue_id, column_id, column_name, state_type, entered_at)
            SELECT ins_issue.id, (p.j->>'column_id')::int, p.j->>'column_name',
                   p.j->>'state_type', ins_issue.created_at
            FROM ins_issue, p
        ),
        ins_act AS (
            INSERT INTO issue_activity (issue_id, kind, actor_user_id, actor_name, action, payload)
            SELECT ins_issue.id, 'activity', NULLIF(p.j->>'actor_user_id', ''), p.j->>'actor_name',
                   'created',
                   jsonb_build_object(
                       'title', jsonb_build_object('label', p.j->>'title'),
                       'description', jsonb_build_object('label', COALESCE(p.j->>'description', ''))
                   )
            FROM ins_issue, p
        ),
        ins_labels AS (
            INSERT INTO issue_label (issue_id, label_id)
            SELECT ins_issue.id, (jsonb_array_elements_text(p.j->'label_ids'))::int
            FROM ins_issue, p
            ON CONFLICT (issue_id, label_id) DO NOTHING
        )
        SELECT json_build_object('id', id, 'sequence_number', sequence_number) FROM ins_issue
        """,
        {
            "project_id": proj["id"],
            "type_id": type_row["id"] if type_row else None,
            "column_id": col["id"],
            "column_name": col["name"],
            "state_type": col["state_type"],
            "assignee_user_id": assignee_user_id,
            "delegate_user_id": delegate_user_id,
            "actor_user_id": actor["user_id"],
            "actor_name": actor["name"],
            "title": clean_title,
            "description": full_desc,
            "priority": clean_priority,
            "due_date": due_date,
            "label_ids": label_ids,
        },
    )
    assert created is not None
    return show_issue(db, str(created["id"]))


def update_issue(
    db: DatabaseClient,
    issue_ref: str,
    *,
    title: str | None = None,
    description: str | None = None,
    state: str | None = None,
    priority: str | None = None,
    add_labels: list[str] | None = None,
    remove_labels: list[str] | None = None,
    bot: str | None = None,
    clear_bot: bool = False,
    assignee: str | None = None,
    clear_assignee: bool = False,
    due_date: str | None = None,
    archive: bool | None = None,
    actor_bot: str | None = None,
) -> dict[str, Any]:
    """Update an issue's fields, state timeline, labels, bot delegation, and change log."""
    before = resolve_issue_row(db, issue_ref)
    actor = resolve_actor(
        db,
        team_id=before["team_id"],
        project_id=before["project_id"],
        bot=actor_bot or (bot if bot and not clear_bot else None),
    )

    new_col: dict[str, Any] | None = None
    if state:
        new_col = resolve_column(db, before["project_id"], state)

    priority_set = priority is not None
    new_priority = validate_priority(priority) if priority_set else before["priority"]

    delegate_set = clear_bot or (bot is not None)
    new_delegate_id = before["delegate_user_id"]
    new_delegate_name = before["delegate_name"]
    if clear_bot:
        new_delegate_id = None
        new_delegate_name = None
    elif bot is not None:
        owner = ensure_owner_user(db)
        bot_row = ensure_bot_agent(
            db,
            before["team_id"],
            owner["id"],
            handle=bot,
            display_name=bot,
            project_ids=[before["project_id"]],
        )
        new_delegate_id = bot_row["user_id"]
        new_delegate_name = bot_row["name"]

    assignee_set = clear_assignee or (assignee is not None)
    new_assignee_id = before["assignee_user_id"]
    new_assignee_name = before["assignee_name"]
    if clear_assignee:
        new_assignee_id = None
        new_assignee_name = None
    elif assignee is not None:
        u = resolve_user_by_identifier(db, assignee)
        if not u:
            raise NotFoundError(f"Assignee {assignee!r} not found.")
        new_assignee_id = u["id"]
        new_assignee_name = u["name"]

    # Build change-log activity rows matching native It's a Plan format.
    activities: list[dict[str, Any]] = []
    if title is not None and title.strip() != before["title"]:
        if not title.strip():
            raise ValidationError("Issue title cannot be empty.")
        activities.append(
            {
                "action": "title",
                "payload": {
                    "from": {"label": before["title"]},
                    "to": {"label": title.strip()},
                },
            }
        )
    if description is not None and description != before["description"]:
        activities.append(
            {"action": "description", "payload": {"to": {"label": description}}}
        )
    if new_col and new_col["id"] != before["column_id"]:
        activities.append(
            {
                "action": "status",
                "payload": {
                    "from": {"id": before["column_id"], "label": before["state"]},
                    "to": {"id": new_col["id"], "label": new_col["name"]},
                },
            }
        )
    if priority_set and (before["priority"] or "") != (new_priority or ""):
        activities.append(
            {
                "action": "priority",
                "payload": {
                    "from": {"label": before["priority"]} if before["priority"] else None,
                    "to": {"label": new_priority} if new_priority else None,
                },
            }
        )
    if delegate_set and before["delegate_user_id"] != new_delegate_id:
        activities.append(
            {
                "action": "delegate",
                "payload": {
                    "from": {"id": before["delegate_user_id"], "label": before["delegate_name"]}
                    if before["delegate_user_id"]
                    else None,
                    "to": {"id": new_delegate_id, "label": new_delegate_name}
                    if new_delegate_id
                    else None,
                },
            }
        )
    if assignee_set and before["assignee_user_id"] != new_assignee_id:
        activities.append(
            {
                "action": "assignee",
                "payload": {
                    "from": {"id": before["assignee_user_id"], "label": before["assignee_name"]}
                    if before["assignee_user_id"]
                    else None,
                    "to": {"id": new_assignee_id, "label": new_assignee_name}
                    if new_assignee_id
                    else None,
                },
            }
        )
    if archive is True and before["archived_at"] is None:
        activities.append({"action": "archived", "payload": {}})
    elif archive is False and before["archived_at"] is not None:
        activities.append({"action": "restored", "payload": {}})

    add_label_rows = _ensure_project_labels(db, before["project_id"], add_labels or [])
    add_label_ids = [int(l["id"]) for l in add_label_rows]
    existing_lower = {name.lower() for name in before.get("labels", [])}
    for lrow in add_label_rows:
        if lrow["name"].lower() not in existing_lower:
            activities.append(
                {"action": "label_add", "payload": {"to": {"id": lrow["id"], "label": lrow["name"]}}}
            )

    remove_names = [n.strip() for n in (remove_labels or []) if n.strip()]
    for rname in remove_names:
        if rname.lower() in existing_lower:
            activities.append({"action": "label_remove", "payload": {"from": {"label": rname}}})

    db.query_one(
        """
        DO $$
        DECLARE
            j jsonb := current_setting('itsaplan.params')::jsonb;
        BEGIN
            IF (j->>'status_changed')::boolean THEN
                UPDATE issue_status
                SET left_at = now()
                WHERE issue_id = (j->>'issue_id')::int
                  AND left_at IS NULL;
                INSERT INTO issue_status (issue_id, column_id, column_name, state_type, entered_at)
                VALUES (
                    (j->>'issue_id')::int,
                    (j->>'new_column_id')::int,
                    j->>'new_column_name',
                    j->>'new_state_type',
                    now()
                );
            END IF;
        END $$;
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        upd_issue AS (
            UPDATE issue
            SET title = COALESCE(NULLIF(p.j->>'title', ''), title),
                description = CASE WHEN (p.j->>'desc_set')::boolean THEN p.j->>'description' ELSE description END,
                column_id = COALESCE((p.j->>'new_column_id')::int, column_id),
                priority = CASE WHEN (p.j->>'priority_set')::boolean THEN NULLIF(p.j->>'priority', '') ELSE priority END,
                delegate_user_id = CASE WHEN (p.j->>'delegate_set')::boolean THEN NULLIF(p.j->>'delegate_user_id', '') ELSE delegate_user_id END,
                assignee_user_id = CASE WHEN (p.j->>'assignee_set')::boolean THEN NULLIF(p.j->>'assignee_user_id', '') ELSE assignee_user_id END,
                due_date = CASE WHEN (p.j->>'due_set')::boolean THEN (NULLIF(p.j->>'due_date', ''))::date ELSE due_date END,
                archived_at = CASE
                    WHEN p.j->>'archive' = 'true' THEN COALESCE(archived_at, now())
                    WHEN p.j->>'archive' = 'false' THEN NULL
                    ELSE archived_at
                END,
                updated_at = now()
            FROM p
            WHERE issue.id = (p.j->>'issue_id')::int
            RETURNING issue.id
        ),
        add_lbls AS (
            INSERT INTO issue_label (issue_id, label_id)
            SELECT (p.j->>'issue_id')::int, (jsonb_array_elements_text(p.j->'add_label_ids'))::int
            FROM p
            ON CONFLICT (issue_id, label_id) DO NOTHING
        ),
        rem_lbls AS (
            DELETE FROM issue_label
            WHERE issue_id = (SELECT (j->>'issue_id')::int FROM p)
              AND label_id IN (
                  SELECT l.id FROM label l, p
                  WHERE l.project_id = (p.j->>'project_id')::int
                    AND lower(l.name) IN (
                        SELECT lower(val) FROM jsonb_array_elements_text(p.j->'remove_label_names') AS val
                    )
              )
        ),
        ins_acts AS (
            INSERT INTO issue_activity (issue_id, kind, actor_user_id, actor_name, action, payload)
            SELECT (p.j->>'issue_id')::int, 'activity', NULLIF(p.j->>'actor_user_id', ''),
                   p.j->>'actor_name', act->>'action', COALESCE(act->'payload', '{}'::jsonb)
            FROM p, jsonb_array_elements(p.j->'activities') AS act
        )
        SELECT json_build_object('id', id) FROM upd_issue
        """,
        {
            "issue_id": before["id"],
            "project_id": before["project_id"],
            "title": title.strip() if title is not None else None,
            "desc_set": description is not None,
            "description": description or "",
            "new_column_id": new_col["id"] if new_col else None,
            "new_column_name": new_col["name"] if new_col else None,
            "new_state_type": new_col["state_type"] if new_col else None,
            "status_changed": bool(new_col and new_col["id"] != before["column_id"]),
            "priority_set": priority_set,
            "priority": new_priority,
            "delegate_set": delegate_set,
            "delegate_user_id": new_delegate_id,
            "assignee_set": assignee_set,
            "assignee_user_id": new_assignee_id,
            "due_set": due_date is not None,
            "due_date": due_date,
            "archive": archive,
            "add_label_ids": add_label_ids,
            "remove_label_names": remove_names,
            "actor_user_id": actor["user_id"],
            "actor_name": actor["name"],
            "activities": activities,
        },
    )
    return show_issue(db, str(before["id"]))


def move_issue(
    db: DatabaseClient,
    issue_ref: str,
    *,
    state: str,
    comment: str | None = None,
    actor_bot: str | None = None,
) -> dict[str, Any]:
    """Move an issue to a new pipeline state and optionally post a comment."""
    updated = update_issue(db, issue_ref, state=state, actor_bot=actor_bot)
    if comment and comment.strip():
        comment_issue(db, updated["key"], body=comment.strip(), actor_bot=actor_bot)
        updated = show_issue(db, updated["key"])
    return updated


def comment_issue(
    db: DatabaseClient,
    issue_ref: str,
    *,
    body: str,
    actor_bot: str | None = None,
    reply_to_id: int | None = None,
) -> dict[str, Any]:
    """Post a comment on an issue with proper user/bot attribution."""
    clean_body = body.strip()
    if not clean_body:
        raise ValidationError("Comment body cannot be empty.")

    issue_row = resolve_issue_row(db, issue_ref)
    actor = resolve_actor(
        db,
        team_id=issue_row["team_id"],
        project_id=issue_row["project_id"],
        bot=actor_bot,
    )

    comment = db.query_one(
        """
        WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
        ins AS (
            INSERT INTO issue_activity (issue_id, kind, reply_to_id, actor_user_id, actor_name, body, payload)
            SELECT (p.j->>'issue_id')::int, 'comment',
                   CASE WHEN p.j->'reply_to_id' = 'null'::jsonb THEN NULL ELSE (p.j->>'reply_to_id')::int END,
                   NULLIF(p.j->>'actor_user_id', ''), p.j->>'actor_name', p.j->>'body', '{}'::jsonb
            FROM p
            RETURNING id, issue_id, kind, reply_to_id, actor_user_id, actor_name, body, created_at
        ),
        touch AS (
            UPDATE issue SET updated_at = now()
            WHERE id = (SELECT (j->>'issue_id')::int FROM p)
        )
        SELECT json_build_object(
            'id', id, 'issue_id', issue_id, 'kind', kind, 'reply_to_id', reply_to_id,
            'actor_user_id', actor_user_id, 'actor_name', actor_name,
            'body', body, 'created_at', created_at
        ) FROM ins
        """,
        {
            "issue_id": issue_row["id"],
            "reply_to_id": reply_to_id,
            "actor_user_id": actor["user_id"],
            "actor_name": actor["name"],
            "body": clean_body,
        },
    )
    assert comment is not None
    comment["issue_key"] = issue_row["key"]
    comment["url"] = issue_row["url"]
    return comment
