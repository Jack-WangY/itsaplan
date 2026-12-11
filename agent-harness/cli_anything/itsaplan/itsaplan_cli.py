"""Click CLI and interactive REPL for It's a Plan (cli-anything-itsaplan)."""

from __future__ import annotations

import shlex
import sys
from typing import Any

import click

from cli_anything.itsaplan import __version__
from cli_anything.itsaplan.core.activity import VALID_ACTIVITY_KINDS, activity_feed, log_activity
from cli_anything.itsaplan.core.bootstrap import attach_human_user, bootstrap_local
from cli_anything.itsaplan.core.db import DatabaseClient, ItsaplanError
from cli_anything.itsaplan.core.issues import (
    VALID_PRIORITIES,
    comment_issue,
    create_issue,
    list_issues,
    move_issue,
    show_issue,
    update_issue,
)
from cli_anything.itsaplan.core.portfolio import portfolio_overview
from cli_anything.itsaplan.core.projects import (
    VALID_STATE_TYPES,
    add_state,
    create_label,
    create_project,
    delete_label,
    delete_state,
    get_project,
    list_bots,
    list_labels,
    list_projects,
    list_states,
    register_bot,
    update_label,
    update_project,
    update_state,
)
from cli_anything.itsaplan.core.session import (
    SessionState,
    load_session,
    record_history,
    save_session,
)
from cli_anything.itsaplan.mcp_server import McpDispatcher, serve_stdio
from cli_anything.itsaplan.utils.env import resolve_config
from cli_anything.itsaplan.utils.formatting import emit, format_table, short_ts
from cli_anything.itsaplan.utils.repl_skin import ReplSkin


class CliContext:
    def __init__(
        self,
        *,
        as_json: bool = False,
        env_file: str | None = None,
        container: str | None = None,
        database_url: str | None = None,
        transport: str | None = None,
    ) -> None:
        self.as_json = as_json
        self.config = resolve_config(
            env_file=env_file,
            database_url=database_url,
            container=container,
            transport=transport,
        )
        self.db = DatabaseClient(self.config)


def _use_json(ctx: click.Context, local_json: bool = False) -> bool:
    return bool(local_json or ctx.obj.as_json)


def _run_guarded(ctx: click.Context, fn, renderer=None, *, local_json: bool = False) -> Any:
    as_json = _use_json(ctx, local_json)
    try:
        result = fn()
        emit(result, as_json, renderer)
        return result
    except ItsaplanError as exc:
        if as_json:
            emit({"ok": False, "error": str(exc)}, True)
        else:
            click.echo(f"Error: {exc}", err=True)
        ctx.exit(1)


# --- Human-readable renderers -------------------------------------------------


def _render_bootstrap(d: dict[str, Any]) -> str:
    lines = [
        "It's a Plan Local Bootstrap Ready",
        f"  Owner:     {d['owner']['name']} <{d['owner']['email']}> ({'created' if d['owner'].get('created') else 'existing'})",
        f"  Workspace: {d['workspace']['name']} (#{d['workspace']['id']}, {'created' if d['workspace'].get('created') else 'existing'})",
        f"  Team:      {d['team']['name']} (slug={d['team']['slug']}, {'created' if d['team'].get('created') else 'existing'})",
    ]
    if d.get("default_project"):
        dp = d["default_project"]
        lines.append(
            f"  Hub Proj:  {dp['key']} — {dp['name']} ({'created' if dp.get('created') else 'existing'}) -> {dp['url']}"
        )
    if d.get("bots"):
        bnames = ", ".join(b["username"] for b in d["bots"])
        lines.append(f"  Bots ({len(d['bots'])}): {bnames}")
    api = d.get("api") or {}
    lines.append(
        f"  API:       {'healthy' if api.get('reachable') else 'unreachable'} ({api.get('url')})"
    )
    lines.append(f"  Web UI:    {d.get('app_url')}")
    return "\n".join(lines)


def _render_status(d: dict[str, Any]) -> str:
    cfg = d.get("config", {})
    db = d.get("database", {})
    api = d.get("api", {})
    lines = [
        "It's a Plan Local Status",
        f"  Transport:  {cfg.get('transport')} ({cfg.get('docker_container') or cfg.get('database_url')})",
        f"  Env File:   {cfg.get('env_file') or '(none)'}",
        f"  API:        {'OK' if api.get('reachable') else 'OFFLINE'} ({api.get('url')})",
        f"  Counts:     users={db.get('users', 0)} workspaces={db.get('workspaces', 0)} "
        f"teams={db.get('teams', 0)} projects={db.get('projects', 0)} "
        f"issues={db.get('issues', 0)} activities={db.get('activities', 0)} bots={db.get('bots', 0)}",
    ]
    return "\n".join(lines)


def _render_portfolio(d: dict[str, Any]) -> str:
    s = d.get("summary", {})
    lines = [
        "=== IT'S A PLAN PORTFOLIO OVERVIEW ===",
        f"Projects: {s.get('project_count', 0)} | Issues: {s.get('total_issues', 0)} "
        f"(In Progress: {s.get('started', 0)}, Todo: {s.get('unstarted', 0)}, "
        f"Backlog: {s.get('backlog', 0)}, Done: {s.get('completed', 0)})",
        f"Attention: Urgent={s.get('urgent_open', 0)} | Blocked={s.get('blocked_open', 0)} | "
        f"Bots={s.get('active_bot_count', 0)}/{s.get('bot_count', 0)} active | "
        f"Activity 24h={s.get('activities_24h', 0)} (7d={s.get('activities_7d', 0)})",
        "",
        "Projects:",
    ]
    projects = d.get("projects") or []
    if projects:
        rows = [
            [
                p["key"],
                p["name"],
                f"{p['counts']['started']} prog / {p['counts']['unstarted']} todo / {p['counts']['completed']} done",
                ", ".join(p.get("bots") or []) or "-",
                short_ts(p.get("last_activity_at")),
            ]
            for p in projects
        ]
        lines.append(format_table(["KEY", "NAME", "PIPELINE", "BOTS", "LAST ACTIVITY"], rows))
    else:
        lines.append("  (no projects yet — run `cli-anything-itsaplan bootstrap`)")

    lines.append("")
    lines.append("Bots & Workers:")
    bots = d.get("bots") or []
    if bots:
        brows = [
            [
                b["username"],
                b["name"],
                f"{b['workload']['in_progress']} prog / {b['workload']['queued']} queue / {b['workload']['completed']} done",
                ", ".join(b.get("projects") or []) or "-",
                short_ts(b.get("last_activity_at")),
            ]
            for b in bots
        ]
        lines.append(format_table(["HANDLE", "NAME", "WORKLOAD", "PROJECTS", "LAST ACTIVE"], brows))
    else:
        lines.append("  (no registered bots)")

    queue = d.get("attention_queue") or []
    if queue:
        lines.append("")
        lines.append("In-Progress & Attention Queue:")
        qrows = [
            [
                q["key"],
                q["state"],
                q.get("priority") or "-",
                q.get("bot") or "-",
                q["title"],
            ]
            for q in queue
        ]
        lines.append(format_table(["KEY", "STATE", "PRI", "BOT", "TITLE"], qrows))

    logs = d.get("recent_logs") or []
    if logs:
        lines.append("")
        lines.append("Recent Build / Fix / Activity Trail:")
        lrows = [
            [
                short_ts(l.get("created_at")),
                l["issue_key"],
                l.get("actor_bot") or l.get("actor_name") or "-",
                l["kind"] if l["kind"] == "comment" else f"event:{l.get('action')}",
                (l.get("body") or l.get("issue_title") or "").splitlines()[0],
            ]
            for l in logs
        ]
        lines.append(format_table(["TIME", "ISSUE", "ACTOR", "TYPE", "SUMMARY"], lrows, max_col=64))
    return "\n".join(lines)


def _render_projects(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "(no projects)"
    trows = [
        [
            p["key"],
            p["name"],
            p["counts"]["total"],
            p["counts"]["started"],
            p["counts"]["completed"],
            ", ".join(p.get("labels") or []) or "-",
            short_ts(p.get("last_activity_at")),
        ]
        for p in rows
    ]
    return format_table(["KEY", "NAME", "TOTAL", "IN_PROG", "DONE", "LABELS", "LAST ACTIVITY"], trows)


def _render_project_detail(p: dict[str, Any]) -> str:
    lines = [
        f"{p['key']} — {p['name']} ({p['ref']})",
        f"  URL:         {p.get('url')}",
        f"  Description: {p.get('description') or '-'}",
        f"  MCP Enabled: {p.get('mcp_enabled')}",
        "",
        "Pipeline States:",
        format_table(
            ["ID", "POS", "NAME", "TYPE", "WIP", "ISSUES"],
            [
                [s["id"], s["position"], s["name"], s["state_type"], s.get("wip_limit") or "-", s.get("issue_count", 0)]
                for s in p.get("states", [])
            ],
        ),
    ]
    if p.get("labels"):
        lines.append("")
        lines.append("Labels: " + ", ".join(f"{l['name']}({l.get('issue_count', 0)})" for l in p["labels"]))
    if p.get("members"):
        lines.append("")
        lines.append(
            "Members/Bots: "
            + ", ".join(
                f"{m['username'] or m['name']}{'[bot]' if m.get('is_bot') else ''}"
                for m in p["members"]
            )
        )
    return "\n".join(lines)


def _render_issues(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "(no issues)"
    trows = [
        [
            r["key"],
            r["state"],
            r.get("priority") or "-",
            r.get("bot") or r.get("assignee") or "-",
            ",".join(r.get("labels") or []) or "-",
            r["title"],
        ]
        for r in rows
    ]
    return format_table(["KEY", "STATE", "PRI", "BOT/ASSIGNEE", "LABELS", "TITLE"], trows)


def _render_issue_detail(r: dict[str, Any]) -> str:
    lines = [
        f"{r['key']}: {r['title']}",
        f"  Project:  {r['project_key']} ({r['project_name']})",
        f"  State:    {r['state']} ({r['state_type']})",
        f"  Priority: {r.get('priority') or '-'}",
        f"  Bot:      {r.get('delegate_username') or r.get('delegate_name') or '-'}",
        f"  Assignee: {r.get('assignee_name') or '-'}",
        f"  Labels:   {', '.join(r.get('labels') or []) or '-'}",
        f"  URL:      {r.get('url')}",
    ]
    if r.get("description"):
        lines.append("")
        lines.append(r["description"])
    feed = r.get("feed") or []
    if feed:
        lines.append("")
        lines.append("Activity & Comments (newest first):")
        for item in feed[:15]:
            who = item.get("actor_bot") or item.get("actor_name") or "system"
            if item["kind"] == "comment":
                first_line = (item.get("body") or "").splitlines()[0]
                lines.append(f"  [{short_ts(item.get('created_at'))}] {who} commented: {first_line}")
            else:
                lines.append(f"  [{short_ts(item.get('created_at'))}] {who} -> {item.get('action')}")
    return "\n".join(lines)


def _render_activity_logged(r: dict[str, Any]) -> str:
    return (
        f"Logged [{r['kind'].upper()}] on {r['issue_key']} ({r['state']}) "
        f"by {r.get('bot') or 'owner'} — {r['title']}\n  {r['url']}"
    )


def _render_feed(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "(no activity)"
    trows = [
        [
            short_ts(r.get("created_at")),
            r["issue_key"],
            r.get("actor_bot") or r.get("actor_name") or "-",
            r["kind"] if r["kind"] == "comment" else f"event:{r.get('action')}",
            (r.get("body") or r.get("issue_title") or "").splitlines()[0],
        ]
        for r in rows
    ]
    return format_table(["TIME", "ISSUE", "ACTOR", "TYPE", "SUMMARY"], trows, max_col=68)


# --- Click CLI Definition -----------------------------------------------------


@click.group(invoke_without_command=True)
@click.version_option(__version__, prog_name="cli-anything-itsaplan")
@click.option("--json", "as_json", is_flag=True, help="Output machine-readable JSON.")
@click.option("--env-file", default=None, help="Path to local It's a Plan .env file.")
@click.option("--container", default=None, help="Docker Postgres container name (e.g. itsaplan-postgres-1).")
@click.option("--database-url", default=None, help="Direct PostgreSQL connection URL.")
@click.option("--transport", type=click.Choice(["auto", "docker", "tcp"]), default=None, help="DB transport mode.")
@click.pass_context
def cli(
    ctx: click.Context,
    as_json: bool,
    env_file: str | None,
    container: str | None,
    database_url: str | None,
    transport: str | None,
) -> None:
    """Agent-native CLI and local MCP server for It's a Plan."""
    ctx.obj = CliContext(
        as_json=as_json,
        env_file=env_file,
        container=container,
        database_url=database_url,
        transport=transport,
    )
    if ctx.invoked_subcommand is None:
        _run_repl(ctx)


@cli.command()
@click.option("--workspace", default="Orca Portfolio", show_default=True)
@click.option("--team", default="Orca Ops", show_default=True)
@click.option("--team-slug", default="orca", show_default=True)
@click.option("--owner-email", default="owner@itsaplan.local", show_default=True)
@click.option("--owner-name", default="Local Owner", show_default=True)
@click.option("--default-project", default="ORCA", show_default=True, help="Default hub project key.")
@click.option("--no-default-project", is_flag=True, help="Skip creating default hub project.")
@click.option("--seed-bots/--no-seed-bots", default=True, show_default=True)
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def bootstrap(
    ctx: click.Context,
    workspace: str,
    team: str,
    team_slug: str,
    owner_email: str,
    owner_name: str,
    default_project: str,
    no_default_project: bool,
    seed_bots: bool,
    local_json: bool,
) -> None:
    """Idempotently bootstrap local workspace, team, bots, and hub project."""
    def _do():
        res = bootstrap_local(
            ctx.obj.db,
            workspace_name=workspace,
            team_name=team,
            team_slug=team_slug,
            owner_email=owner_email,
            owner_name=owner_name,
            default_project_key=None if no_default_project else default_project,
            seed_bots=seed_bots,
        )
        dp = res.get("default_project")
        record_history(
            "bootstrap",
            f"Bootstrapped workspace {res['workspace']['name']}",
            project_key=dp["key"] if dp else None,
        )
        return res

    _run_guarded(ctx, _do, _render_bootstrap, local_json=local_json)


@cli.command("status")
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def status_cmd(ctx: click.Context, local_json: bool) -> None:
    """Check local PostgreSQL transport, API health, and entity counts."""
    _run_guarded(ctx, lambda: ctx.obj.db.health(), _render_status, local_json=local_json)


@cli.command("attach-user")
@click.argument("email")
@click.option("--promote-owner", is_flag=True, help="Also grant god/owner role.")
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def attach_user_cmd(ctx: click.Context, email: str, promote_owner: bool, local_json: bool) -> None:
    """Attach an existing Web UI user to all local workspaces, teams, and projects."""
    _run_guarded(
        ctx,
        lambda: attach_human_user(ctx.obj.db, email, promote_owner=promote_owner),
        local_json=local_json,
    )


# --- Portfolio Group ----------------------------------------------------------


@cli.group()
def portfolio() -> None:
    """Top-level portfolio overview across all projects and bots."""


@portfolio.command("overview")
@click.option("--team", "team_slug", default=None, help="Filter by team slug.")
@click.option("--recent", "recent_limit", default=15, show_default=True, type=int)
@click.option("--include-archived", is_flag=True)
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def portfolio_overview_cmd(
    ctx: click.Context,
    team_slug: str | None,
    recent_limit: int,
    include_archived: bool,
    local_json: bool,
) -> None:
    """Show executive portfolio overview across all bots and projects."""
    _run_guarded(
        ctx,
        lambda: portfolio_overview(
            ctx.obj.db,
            team_slug=team_slug,
            recent_limit=recent_limit,
            include_archived=include_archived,
        ),
        _render_portfolio,
        local_json=local_json,
    )


# --- Project Group ------------------------------------------------------------


@cli.group()
def project() -> None:
    """PMO project and pipeline state management."""


@project.command("list")
@click.option("--team", "team_slug", default=None)
@click.option("--include-archived", is_flag=True)
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def project_list_cmd(
    ctx: click.Context, team_slug: str | None, include_archived: bool, local_json: bool
) -> None:
    """List projects with state counts, bots, and labels."""
    _run_guarded(
        ctx,
        lambda: list_projects(ctx.obj.db, team_slug=team_slug, include_archived=include_archived),
        _render_projects,
        local_json=local_json,
    )


@project.command("show")
@click.argument("project_ref")
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def project_show_cmd(ctx: click.Context, project_ref: str, local_json: bool) -> None:
    """Inspect a project's pipeline states, labels, types, and members."""
    _run_guarded(
        ctx,
        lambda: get_project(ctx.obj.db, project_ref),
        _render_project_detail,
        local_json=local_json,
    )


@project.command("create")
@click.argument("key")
@click.argument("name")
@click.option("--description", "-d", default="")
@click.option("--preset", type=click.Choice(["software", "product", "operations", "general"]), default="software", show_default=True)
@click.option("--team", "team_slug", default=None)
@click.option("--label", "labels", multiple=True, help="Initial label (repeatable).")
@click.option("--if-not-exists", is_flag=True, help="Return existing project instead of erroring.")
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def project_create_cmd(
    ctx: click.Context,
    key: str,
    name: str,
    description: str,
    preset: str,
    team_slug: str | None,
    labels: tuple[str, ...],
    if_not_exists: bool,
    local_json: bool,
) -> None:
    """Create a project with pipeline columns, issue types, and labels."""
    def _do():
        res = create_project(
            ctx.obj.db,
            key=key,
            name=name,
            description=description,
            preset=preset,
            team_slug=team_slug,
            labels=list(labels),
            if_not_exists=if_not_exists,
        )
        record_history("project create", f"Project {res['key']} ({res['name']})", project_key=res["key"])
        return res

    _run_guarded(ctx, _do, _render_project_detail, local_json=local_json)


@project.command("update")
@click.argument("project_ref")
@click.option("--name", default=None)
@click.option("--description", "-d", default=None)
@click.option("--mcp-enabled/--mcp-disabled", default=None)
@click.option("--archive/--unarchive", default=None)
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def project_update_cmd(
    ctx: click.Context,
    project_ref: str,
    name: str | None,
    description: str | None,
    mcp_enabled: bool | None,
    archive: bool | None,
    local_json: bool,
) -> None:
    """Update a project's metadata, categorization description, or archive state."""
    _run_guarded(
        ctx,
        lambda: update_project(
            ctx.obj.db,
            project_ref,
            name=name,
            description=description,
            mcp_enabled=mcp_enabled,
            archive=archive,
        ),
        _render_project_detail,
        local_json=local_json,
    )


@project.group("state")
def project_state_group() -> None:
    """Manage pipeline states (columns) for a project."""


@project_state_group.command("list")
@click.argument("project_ref")
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def state_list_cmd(ctx: click.Context, project_ref: str, local_json: bool) -> None:
    _run_guarded(
        ctx,
        lambda: list_states(ctx.obj.db, project_ref),
        lambda rows: format_table(
            ["ID", "POS", "NAME", "TYPE", "COLOR", "WIP", "ISSUES"],
            [
                [r["id"], r["position"], r["name"], r["state_type"], r["color"], r.get("wip_limit") or "-", r.get("issue_count", 0)]
                for r in rows
            ],
        ),
        local_json=local_json,
    )


@project_state_group.command("add")
@click.argument("project_ref")
@click.argument("name")
@click.option("--type", "state_type", type=click.Choice(list(VALID_STATE_TYPES)), default="started", show_default=True)
@click.option("--color", default="#6b7280", show_default=True)
@click.option("--wip-limit", type=int, default=None)
@click.option("--wip-mode", type=click.Choice(["soft", "hard"]), default="soft", show_default=True)
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def state_add_cmd(
    ctx: click.Context,
    project_ref: str,
    name: str,
    state_type: str,
    color: str,
    wip_limit: int | None,
    wip_mode: str,
    local_json: bool,
) -> None:
    _run_guarded(
        ctx,
        lambda: add_state(
            ctx.obj.db,
            project_ref,
            name=name,
            state_type=state_type,
            color=color,
            wip_limit=wip_limit,
            wip_mode=wip_mode,
        ),
        lambda r: f"Added state '{r['name']}' ({r['state_type']}, pos={r['position']})",
        local_json=local_json,
    )


@project_state_group.command("update")
@click.argument("project_ref")
@click.argument("state_ref")
@click.option("--name", default=None)
@click.option("--type", "state_type", type=click.Choice(list(VALID_STATE_TYPES)), default=None)
@click.option("--color", default=None)
@click.option("--wip-limit", type=int, default=None)
@click.option("--clear-wip-limit", is_flag=True)
@click.option("--wip-mode", type=click.Choice(["soft", "hard"]), default=None)
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def state_update_cmd(
    ctx: click.Context,
    project_ref: str,
    state_ref: str,
    name: str | None,
    state_type: str | None,
    color: str | None,
    wip_limit: int | None,
    clear_wip_limit: bool,
    wip_mode: str | None,
    local_json: bool,
) -> None:
    _run_guarded(
        ctx,
        lambda: update_state(
            ctx.obj.db,
            project_ref,
            state_ref,
            name=name,
            state_type=state_type,
            color=color,
            wip_limit=wip_limit,
            clear_wip_limit=clear_wip_limit,
            wip_mode=wip_mode,
        ),
        lambda r: f"Updated state '{r['name']}' ({r['state_type']})",
        local_json=local_json,
    )


@project_state_group.command("delete")
@click.argument("project_ref")
@click.argument("state_ref")
@click.option("--move-to", default=None, help="Move existing issues to this state first.")
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def state_delete_cmd(
    ctx: click.Context, project_ref: str, state_ref: str, move_to: str | None, local_json: bool
) -> None:
    _run_guarded(
        ctx,
        lambda: delete_state(ctx.obj.db, project_ref, state_ref, move_to=move_to),
        lambda r: f"Deleted state '{r['name']}' (moved {r.get('moved_issues', 0)} issues)",
        local_json=local_json,
    )


# --- Label Group --------------------------------------------------------------


@cli.group()
def label() -> None:
    """Manage project categorization labels."""


@label.command("list")
@click.argument("project_ref")
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def label_list_cmd(ctx: click.Context, project_ref: str, local_json: bool) -> None:
    _run_guarded(
        ctx,
        lambda: list_labels(ctx.obj.db, project_ref),
        lambda rows: format_table(
            ["ID", "NAME", "COLOR", "ISSUES"],
            [[r["id"], r["name"], r["color"], r.get("issue_count", 0)] for r in rows],
        )
        if rows
        else "(no labels)",
        local_json=local_json,
    )


@label.command("create")
@click.argument("project_ref")
@click.argument("name")
@click.option("--color", default="#6b7280", show_default=True)
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def label_create_cmd(
    ctx: click.Context, project_ref: str, name: str, color: str, local_json: bool
) -> None:
    _run_guarded(
        ctx,
        lambda: create_label(ctx.obj.db, project_ref, name=name, color=color),
        lambda r: f"Label '{r['name']}' ready ({r['color']})",
        local_json=local_json,
    )


@label.command("update")
@click.argument("project_ref")
@click.argument("name")
@click.option("--new-name", default=None)
@click.option("--color", default=None)
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def label_update_cmd(
    ctx: click.Context,
    project_ref: str,
    name: str,
    new_name: str | None,
    color: str | None,
    local_json: bool,
) -> None:
    _run_guarded(
        ctx,
        lambda: update_label(ctx.obj.db, project_ref, name, new_name=new_name, color=color),
        lambda r: f"Updated label '{r['name']}' ({r['color']})",
        local_json=local_json,
    )


@label.command("delete")
@click.argument("project_ref")
@click.argument("name")
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def label_delete_cmd(ctx: click.Context, project_ref: str, name: str, local_json: bool) -> None:
    _run_guarded(
        ctx,
        lambda: delete_label(ctx.obj.db, project_ref, name),
        lambda r: f"Deleted label '{r['name']}'",
        local_json=local_json,
    )


# --- Bot / Worker Group -------------------------------------------------------


@cli.group()
def bot() -> None:
    """Manage Orca bot/worker identities and project assignments."""


@bot.command("list")
@click.option("--team", "team_slug", default=None)
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def bot_list_cmd(ctx: click.Context, team_slug: str | None, local_json: bool) -> None:
    _run_guarded(
        ctx,
        lambda: list_bots(ctx.obj.db, team_slug=team_slug),
        lambda rows: format_table(
            ["HANDLE", "NAME", "IN_PROG", "QUEUED", "DONE", "PROJECTS", "LAST ACTIVE"],
            [
                [
                    r["username"],
                    r["name"],
                    r["workload"]["in_progress"],
                    r["workload"]["queued"],
                    r["workload"]["completed"],
                    ", ".join(r.get("projects") or []) or "-",
                    short_ts(r.get("last_activity_at")),
                ]
                for r in rows
            ],
        )
        if rows
        else "(no bots)",
        local_json=local_json,
    )


@bot.command("register")
@click.argument("handle")
@click.option("--name", default=None, help="Display name.")
@click.option("--instructions", default="", help="Role description.")
@click.option("--project", "projects", multiple=True, help="Attach to project key (repeatable; omit for all).")
@click.option("--team", "team_slug", default=None)
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def bot_register_cmd(
    ctx: click.Context,
    handle: str,
    name: str | None,
    instructions: str,
    projects: tuple[str, ...],
    team_slug: str | None,
    local_json: bool,
) -> None:
    _run_guarded(
        ctx,
        lambda: register_bot(
            ctx.obj.db,
            handle=handle,
            name=name,
            instructions=instructions,
            project_refs=list(projects) if projects else None,
            all_projects=not bool(projects),
            team_slug=team_slug,
        ),
        lambda r: f"Registered bot @{r['username']} ({r['name']}) on {r.get('attached_project_count', 0)} project(s)",
        local_json=local_json,
    )


# --- Issue Group --------------------------------------------------------------


@cli.group()
def issue() -> None:
    """Create, inspect, update, move, and comment on issues."""


@issue.command("list")
@click.option("--project", "-p", "project_ref", default=None)
@click.option("--state", default=None)
@click.option("--state-type", type=click.Choice(list(VALID_STATE_TYPES)), default=None)
@click.option("--priority", type=click.Choice(list(VALID_PRIORITIES)), default=None)
@click.option("--label", "label_name", default=None)
@click.option("--bot", "bot_handle", default=None)
@click.option("--assignee", default=None)
@click.option("--search", "-q", default=None)
@click.option("--include-archived", is_flag=True)
@click.option("--limit", default=50, show_default=True, type=int)
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def issue_list_cmd(
    ctx: click.Context,
    project_ref: str | None,
    state: str | None,
    state_type: str | None,
    priority: str | None,
    label_name: str | None,
    bot_handle: str | None,
    assignee: str | None,
    search: str | None,
    include_archived: bool,
    limit: int,
    local_json: bool,
) -> None:
    _run_guarded(
        ctx,
        lambda: list_issues(
            ctx.obj.db,
            project_ref=project_ref,
            state=state,
            state_type=state_type,
            priority=priority,
            label=label_name,
            bot=bot_handle,
            assignee=assignee,
            search=search,
            include_archived=include_archived,
            limit=limit,
        ),
        _render_issues,
        local_json=local_json,
    )


@issue.command("show")
@click.argument("issue_ref")
@click.option("--feed-limit", default=40, show_default=True, type=int)
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def issue_show_cmd(ctx: click.Context, issue_ref: str, feed_limit: int, local_json: bool) -> None:
    _run_guarded(
        ctx,
        lambda: show_issue(ctx.obj.db, issue_ref, feed_limit=feed_limit),
        _render_issue_detail,
        local_json=local_json,
    )


@issue.command("create")
@click.option("--project", "-p", "project_ref", default=None, help="Project key (defaults to session project).")
@click.option("--title", "-t", required=True)
@click.option("--description", "-d", default="")
@click.option("--state", default=None)
@click.option("--priority", type=click.Choice(list(VALID_PRIORITIES)), default=None)
@click.option("--type", "issue_type", default=None)
@click.option("--label", "labels", multiple=True)
@click.option("--bot", "bot_handle", default=None, help="Bot/worker handle to delegate to.")
@click.option("--assignee", default=None)
@click.option("--due-date", default=None, help="YYYY-MM-DD.")
@click.option("--pr", "pr_url", default=None, help="PR URL reference.")
@click.option("--item", "item_ref", default=None, help="Orca item ID reference.")
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def issue_create_cmd(
    ctx: click.Context,
    project_ref: str | None,
    title: str,
    description: str,
    state: str | None,
    priority: str | None,
    issue_type: str | None,
    labels: tuple[str, ...],
    bot_handle: str | None,
    assignee: str | None,
    due_date: str | None,
    pr_url: str | None,
    item_ref: str | None,
    local_json: bool,
) -> None:
    sess = load_session()
    resolved_project = project_ref or sess.project_key or "ORCA"
    resolved_bot = bot_handle or sess.bot

    def _do():
        res = create_issue(
            ctx.obj.db,
            project_ref=resolved_project,
            title=title,
            description=description,
            state=state,
            priority=priority,
            issue_type=issue_type,
            labels=list(labels),
            bot=resolved_bot,
            assignee=assignee,
            due_date=due_date,
            pr_url=pr_url,
            item_ref=item_ref,
        )
        record_history("issue create", f"Created {res['key']}: {res['title']}", project_key=res["project_key"], bot=resolved_bot)
        return res

    _run_guarded(ctx, _do, _render_issue_detail, local_json=local_json)


@issue.command("update")
@click.argument("issue_ref")
@click.option("--title", "-t", default=None)
@click.option("--description", "-d", default=None)
@click.option("--state", default=None)
@click.option("--priority", default=None)
@click.option("--add-label", "add_labels", multiple=True)
@click.option("--remove-label", "remove_labels", multiple=True)
@click.option("--bot", "bot_handle", default=None)
@click.option("--clear-bot", is_flag=True)
@click.option("--assignee", default=None)
@click.option("--clear-assignee", is_flag=True)
@click.option("--due-date", default=None)
@click.option("--archive/--unarchive", default=None)
@click.option("--actor-bot", default=None)
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def issue_update_cmd(
    ctx: click.Context,
    issue_ref: str,
    title: str | None,
    description: str | None,
    state: str | None,
    priority: str | None,
    add_labels: tuple[str, ...],
    remove_labels: tuple[str, ...],
    bot_handle: str | None,
    clear_bot: bool,
    assignee: str | None,
    clear_assignee: bool,
    due_date: str | None,
    archive: bool | None,
    actor_bot: str | None,
    local_json: bool,
) -> None:
    _run_guarded(
        ctx,
        lambda: update_issue(
            ctx.obj.db,
            issue_ref,
            title=title,
            description=description,
            state=state,
            priority=priority,
            add_labels=list(add_labels),
            remove_labels=list(remove_labels),
            bot=bot_handle,
            clear_bot=clear_bot,
            assignee=assignee,
            clear_assignee=clear_assignee,
            due_date=due_date,
            archive=archive,
            actor_bot=actor_bot,
        ),
        _render_issue_detail,
        local_json=local_json,
    )


@issue.command("move")
@click.argument("issue_ref")
@click.argument("state")
@click.option("--comment", "-c", default=None)
@click.option("--bot", "actor_bot", default=None)
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def issue_move_cmd(
    ctx: click.Context,
    issue_ref: str,
    state: str,
    comment: str | None,
    actor_bot: str | None,
    local_json: bool,
) -> None:
    _run_guarded(
        ctx,
        lambda: move_issue(ctx.obj.db, issue_ref, state=state, comment=comment, actor_bot=actor_bot),
        _render_issue_detail,
        local_json=local_json,
    )


@issue.command("comment")
@click.argument("issue_ref")
@click.argument("body")
@click.option("--bot", "actor_bot", default=None)
@click.option("--reply-to", "reply_to_id", type=int, default=None)
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def issue_comment_cmd(
    ctx: click.Context,
    issue_ref: str,
    body: str,
    actor_bot: str | None,
    reply_to_id: int | None,
    local_json: bool,
) -> None:
    _run_guarded(
        ctx,
        lambda: comment_issue(
            ctx.obj.db, issue_ref, body=body, actor_bot=actor_bot, reply_to_id=reply_to_id
        ),
        lambda c: f"Comment #{c['id']} added on {c['issue_key']} by {c.get('actor_name')}",
        local_json=local_json,
    )


# --- Activity Group -----------------------------------------------------------


@cli.group()
def activity() -> None:
    """High-level activity, fix, and build logging and cross-project feed."""


@activity.command("log")
@click.argument("summary")
@click.option("--project", "-p", "project_ref", default=None, help="Project key (required unless --issue is given).")
@click.option("--issue", "-i", "issue_ref", default=None, help="Existing issue key to append the log to.")
@click.option("--kind", "-k", type=click.Choice(list(VALID_ACTIVITY_KINDS)), default="activity", show_default=True)
@click.option("--bot", "bot_handle", default=None, help="Orca bot or worker handle.")
@click.option("--details", "-d", default="", help="Detailed markdown description.")
@click.option("--state", default=None, help="Optional state override.")
@click.option("--priority", type=click.Choice(list(VALID_PRIORITIES)), default=None)
@click.option("--label", "labels", multiple=True, help="Additional label (repeatable).")
@click.option("--pr", "pr_url", default=None, help="PR URL.")
@click.option("--commit", default=None, help="Git commit SHA.")
@click.option("--item", "item_id", default=None, help="Orca item ID.")
@click.option("--worktree", default=None, help="Worktree name or path.")
@click.option("--build", "build_version", default=None, help="Build version or tag.")
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def activity_log_cmd(
    ctx: click.Context,
    summary: str,
    project_ref: str | None,
    issue_ref: str | None,
    kind: str,
    bot_handle: str | None,
    details: str,
    state: str | None,
    priority: str | None,
    labels: tuple[str, ...],
    pr_url: str | None,
    commit: str | None,
    item_id: str | None,
    worktree: str | None,
    build_version: str | None,
    local_json: bool,
) -> None:
    """Log a high-level activity, fix, or build description in one command."""
    sess = load_session()
    resolved_project = project_ref or (None if issue_ref else (sess.project_key or "ORCA"))
    resolved_bot = bot_handle or sess.bot

    def _do():
        res = log_activity(
            ctx.obj.db,
            summary=summary,
            project_ref=resolved_project,
            issue_ref=issue_ref,
            kind=kind,
            bot=resolved_bot,
            details=details,
            state=state,
            priority=priority,
            labels=list(labels),
            pr_url=pr_url,
            commit=commit,
            item_id=item_id,
            worktree=worktree,
            build_version=build_version,
        )
        record_history(
            "activity log",
            f"[{kind}] {res['issue_key']}: {summary}",
            project_key=res["project_key"],
            bot=resolved_bot,
        )
        return res

    _run_guarded(ctx, _do, _render_activity_logged, local_json=local_json)


@activity.command("feed")
@click.option("--project", "-p", "project_ref", default=None)
@click.option("--bot", "bot_handle", default=None)
@click.option("--kind", type=click.Choice(["comment", "activity"]), default=None)
@click.option("--since-hours", type=int, default=None)
@click.option("--limit", default=30, show_default=True, type=int)
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def activity_feed_cmd(
    ctx: click.Context,
    project_ref: str | None,
    bot_handle: str | None,
    kind: str | None,
    since_hours: int | None,
    limit: int,
    local_json: bool,
) -> None:
    """Show recent cross-project or project-scoped activity and comments."""
    _run_guarded(
        ctx,
        lambda: activity_feed(
            ctx.obj.db,
            project_ref=project_ref,
            bot=bot_handle,
            kind=kind,
            since_hours=since_hours,
            limit=limit,
        ),
        _render_feed,
        local_json=local_json,
    )


# --- Session Group ------------------------------------------------------------


@cli.group()
def session() -> None:
    """Manage active CLI session defaults (project, bot, command history)."""


@session.command("status")
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def session_status_cmd(ctx: click.Context, local_json: bool) -> None:
    st = load_session()
    emit(
        st.to_dict(),
        _use_json(ctx, local_json),
        lambda d: (
            f"Session: project={d.get('project_key') or '-'} bot={d.get('bot') or '-'} "
            f"team={d.get('team_slug') or '-'} history={len(d.get('history') or [])}"
        ),
    )


@session.command("use")
@click.option("--project", "project_key", default=None)
@click.option("--bot", "bot_handle", default=None)
@click.option("--team", "team_slug", default=None)
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def session_use_cmd(
    ctx: click.Context,
    project_key: str | None,
    bot_handle: str | None,
    team_slug: str | None,
    local_json: bool,
) -> None:
    st = load_session()
    if project_key is not None:
        st.project_key = project_key.strip().upper() or None
    if bot_handle is not None:
        st.bot = bot_handle.strip() or None
    if team_slug is not None:
        st.team_slug = team_slug.strip() or None
    save_session(st)
    emit(
        st.to_dict(),
        _use_json(ctx, local_json),
        lambda d: f"Session updated: project={d.get('project_key') or '-'} bot={d.get('bot') or '-'}",
    )


@session.command("clear")
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def session_clear_cmd(ctx: click.Context, local_json: bool) -> None:
    st = save_session(SessionState())
    emit(st.to_dict(), _use_json(ctx, local_json), lambda _d: "Session cleared.")


# --- MCP Group ----------------------------------------------------------------


@cli.group()
def mcp() -> None:
    """Local stdio MCP server for Orca bots."""


@mcp.command("serve")
@click.pass_context
def mcp_serve_cmd(ctx: click.Context) -> None:
    """Start the local JSON-RPC 2.0 MCP server on stdio."""
    serve_stdio(ctx.obj.db)


@mcp.command("tools")
@click.option("--json", "local_json", is_flag=True)
@click.pass_context
def mcp_tools_cmd(ctx: click.Context, local_json: bool) -> None:
    """List tools exposed by the local MCP server."""
    tools = McpDispatcher(ctx.obj.db).list_tools()
    emit(
        tools,
        _use_json(ctx, local_json),
        lambda rows: format_table(
            ["TOOL", "DESCRIPTION"], [[r["name"], r["description"]] for r in rows], max_col=72
        ),
    )


# --- Interactive REPL ---------------------------------------------------------


def _run_repl(parent_ctx: click.Context) -> None:
    skin = ReplSkin("itsaplan", version=__version__)
    sess = load_session()
    cfg = parent_ctx.obj.config
    skin.print_banner(f"backend={cfg.transport} ({cfg.docker_container or 'tcp'}) | web={cfg.app_url}")

    while True:
        sess = load_session()
        try:
            raw = input(skin.prompt_text(project=sess.project_key, bot=sess.bot)).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            skin.print_goodbye()
            break
        if not raw:
            continue
        if raw in ("quit", "exit", "q"):
            skin.print_goodbye()
            break
        if raw == "help":
            click.echo(cli.get_help(parent_ctx))
            continue
        try:
            args = shlex.split(raw)
            cli.main(args=args, prog_name="cli-anything-itsaplan", standalone_mode=False)
        except SystemExit:
            pass
        except Exception as exc:
            skin.error(str(exc))


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    cli(prog_name="cli-anything-itsaplan")


if __name__ == "__main__":
    main()
