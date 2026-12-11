"""Local stdio MCP server for It's a Plan (zero browser-auth friction for Orca bots).

Speaks standard MCP JSON-RPC 2.0 over stdin/stdout (newline-delimited JSON, with
automatic fallback support for Content-Length framed messages).
"""

from __future__ import annotations

import json
import sys
from typing import Any, Callable

from cli_anything.itsaplan import __version__
from cli_anything.itsaplan.core.activity import activity_feed, log_activity
from cli_anything.itsaplan.core.bootstrap import attach_human_user, bootstrap_local
from cli_anything.itsaplan.core.db import DatabaseClient, ItsaplanError
from cli_anything.itsaplan.core.issues import (
    comment_issue,
    create_issue,
    list_issues,
    move_issue,
    show_issue,
    update_issue,
)
from cli_anything.itsaplan.core.portfolio import portfolio_overview
from cli_anything.itsaplan.core.projects import (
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
from cli_anything.itsaplan.utils.env import resolve_config

SERVER_INSTRUCTIONS = (
    "Local It's a Plan MCP server backed directly by the local PostgreSQL instance. "
    "Use itsaplan_portfolio_overview for a cross-project owner snapshot, "
    "itsaplan_log_activity to record high-level activities/fixes/builds in one call, "
    "and the project/state/label/bot tools for PMO maintenance."
)

READ_ANN = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
WRITE_ANN = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}
IDEMPOTENT_WRITE_ANN = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
DESTRUCTIVE_ANN = {
    "readOnlyHint": False,
    "destructiveHint": True,
    "idempotentHint": False,
    "openWorldHint": False,
}


class McpDispatcher:
    """In-process MCP JSON-RPC 2.0 dispatcher backed by DatabaseClient."""

    def __init__(self, db: DatabaseClient | None = None) -> None:
        self.db = db or DatabaseClient(resolve_config())
        self._tools: list[dict[str, Any]] = []
        self._handlers: dict[str, Callable[[dict[str, Any]], Any]] = {}
        self._register_all()

    def _add(
        self,
        name: str,
        description: str,
        properties: dict[str, Any],
        handler: Callable[[dict[str, Any]], Any],
        *,
        required: list[str] | None = None,
        annotations: dict[str, bool] = READ_ANN,
    ) -> None:
        schema: dict[str, Any] = {
            "type": "object",
            "properties": properties,
            "additionalProperties": False,
        }
        if required:
            schema["required"] = required
        self._tools.append(
            {
                "name": name,
                "description": description,
                "inputSchema": schema,
                "annotations": annotations,
            }
        )
        self._handlers[name] = handler

    def _register_all(self) -> None:
        self._add(
            "itsaplan_bootstrap",
            "Idempotently bootstrap local workspace, team, owner, default Orca bots, and hub project, and verify DB/API health.",
            {
                "workspace_name": {"type": "string", "description": "Workspace name (default: Orca Portfolio)."},
                "team_name": {"type": "string", "description": "Team name (default: Orca Ops)."},
                "team_slug": {"type": "string", "description": "Team URL slug (default: orca)."},
                "default_project_key": {"type": "string", "description": "Default hub project key (default: ORCA)."},
                "seed_bots": {"type": "boolean", "description": "Seed default Orca bot identities (default: true)."},
            },
            lambda a: bootstrap_local(
                self.db,
                workspace_name=a.get("workspace_name") or "Orca Portfolio",
                team_name=a.get("team_name") or "Orca Ops",
                team_slug=a.get("team_slug") or "orca",
                default_project_key=a.get("default_project_key", "ORCA"),
                seed_bots=bool(a.get("seed_bots", True)),
            ),
            annotations=IDEMPOTENT_WRITE_ANN,
        )

        self._add(
            "itsaplan_status",
            "Check local It's a Plan PostgreSQL and API health with table counts (secret-free).",
            {},
            lambda _a: self.db.health(),
            annotations=READ_ANN,
        )

        self._add(
            "itsaplan_portfolio_overview",
            "Top-level owner portfolio dashboard across all projects, pipeline states, active bots/workers, attention queue, and recent build/fix logs.",
            {
                "team_slug": {"type": "string", "description": "Optional team slug filter."},
                "recent_limit": {"type": "integer", "description": "Number of recent log entries (default: 15)."},
                "include_archived": {"type": "boolean", "description": "Include archived projects (default: false)."},
            },
            lambda a: portfolio_overview(
                self.db,
                team_slug=a.get("team_slug"),
                recent_limit=int(a.get("recent_limit") or 15),
                include_archived=bool(a.get("include_archived", False)),
            ),
            annotations=READ_ANN,
        )

        self._add(
            "itsaplan_list_projects",
            "List all projects with issue counts by pipeline state, assigned bots, labels, and last activity.",
            {
                "team_slug": {"type": "string"},
                "include_archived": {"type": "boolean"},
            },
            lambda a: list_projects(
                self.db,
                team_slug=a.get("team_slug"),
                include_archived=bool(a.get("include_archived", False)),
            ),
            annotations=READ_ANN,
        )

        self._add(
            "itsaplan_get_project",
            "Inspect one project in detail: pipeline states, labels, issue types, members, and bots.",
            {
                "project": {"type": "string", "description": "Project key (e.g. ORCA), team.key ref, or ID."},
            },
            lambda a: get_project(self.db, a["project"]),
            required=["project"],
            annotations=READ_ANN,
        )

        self._add(
            "itsaplan_create_project",
            "Create a project with default or custom pipeline states, issue type preset, and initial labels.",
            {
                "key": {"type": "string", "description": "Uppercase project key matching ^[A-Z][A-Z0-9]{0,9}$."},
                "name": {"type": "string", "description": "Human-readable project name."},
                "description": {"type": "string", "description": "PMO description and scope."},
                "preset": {"type": "string", "enum": ["software", "product", "operations", "general"]},
                "team_slug": {"type": "string"},
                "labels": {"type": "array", "items": {"type": "string"}, "description": "Initial label names."},
                "if_not_exists": {"type": "boolean", "description": "Return existing project instead of failing if key exists."},
            },
            lambda a: create_project(
                self.db,
                key=a["key"],
                name=a["name"],
                description=a.get("description") or "",
                preset=a.get("preset") or "software",
                team_slug=a.get("team_slug"),
                labels=a.get("labels"),
                if_not_exists=bool(a.get("if_not_exists", False)),
            ),
            required=["key", "name"],
            annotations=WRITE_ANN,
        )

        self._add(
            "itsaplan_update_project",
            "Update a project's name, PMO description, MCP flag, or archive/restore status.",
            {
                "project": {"type": "string", "description": "Project key or ref."},
                "name": {"type": "string"},
                "description": {"type": "string"},
                "mcp_enabled": {"type": "boolean"},
                "archive": {"type": "boolean"},
            },
            lambda a: update_project(
                self.db,
                a["project"],
                name=a.get("name"),
                description=a.get("description"),
                mcp_enabled=a.get("mcp_enabled"),
                archive=a.get("archive"),
            ),
            required=["project"],
            annotations=IDEMPOTENT_WRITE_ANN,
        )

        self._add(
            "itsaplan_manage_states",
            "List, add, update, or delete pipeline states (columns) on a project.",
            {
                "project": {"type": "string", "description": "Project key or ref."},
                "action": {"type": "string", "enum": ["list", "add", "update", "delete"]},
                "state": {"type": "string", "description": "Existing state name or ID (for update/delete)."},
                "name": {"type": "string", "description": "State name (for add) or new name (for update)."},
                "state_type": {"type": "string", "enum": ["backlog", "unstarted", "started", "completed", "canceled"]},
                "color": {"type": "string", "description": "Hex color #rrggbb."},
                "wip_limit": {"type": "integer"},
                "wip_mode": {"type": "string", "enum": ["soft", "hard"]},
                "move_to": {"type": "string", "description": "Destination state when deleting a non-empty state."},
            },
            self._handle_manage_states,
            required=["project", "action"],
            annotations=WRITE_ANN,
        )

        self._add(
            "itsaplan_manage_labels",
            "List, create, update, or delete categorization labels on a project.",
            {
                "project": {"type": "string"},
                "action": {"type": "string", "enum": ["list", "create", "update", "delete"]},
                "name": {"type": "string", "description": "Label name."},
                "new_name": {"type": "string", "description": "New name (for update)."},
                "color": {"type": "string", "description": "Hex color #rrggbb."},
            },
            self._handle_manage_labels,
            required=["project", "action"],
            annotations=WRITE_ANN,
        )

        self._add(
            "itsaplan_list_bots",
            "List registered Orca bots/workers with active issue workload, assigned projects, and last activity.",
            {"team_slug": {"type": "string"}},
            lambda a: list_bots(self.db, team_slug=a.get("team_slug")),
            annotations=READ_ANN,
        )

        self._add(
            "itsaplan_register_bot",
            "Register or update an Orca bot/worker identity and attach it to projects.",
            {
                "handle": {"type": "string", "description": "Bot handle (e.g. portfolio-pm, engineering-lead)."},
                "name": {"type": "string", "description": "Display name."},
                "instructions": {"type": "string", "description": "Role description."},
                "projects": {"type": "array", "items": {"type": "string"}, "description": "Project keys to attach to (omit for all projects)."},
                "team_slug": {"type": "string"},
            },
            lambda a: register_bot(
                self.db,
                handle=a["handle"],
                name=a.get("name"),
                instructions=a.get("instructions") or "",
                project_refs=a.get("projects"),
                all_projects=not bool(a.get("projects")),
                team_slug=a.get("team_slug"),
            ),
            required=["handle"],
            annotations=IDEMPOTENT_WRITE_ANN,
        )

        self._add(
            "itsaplan_attach_user",
            "Attach an existing Web UI user (by email) to all local workspaces, teams, and projects.",
            {
                "email": {"type": "string"},
                "promote_owner": {"type": "boolean"},
            },
            lambda a: attach_human_user(
                self.db, a["email"], promote_owner=bool(a.get("promote_owner", False))
            ),
            required=["email"],
            annotations=IDEMPOTENT_WRITE_ANN,
        )

        self._add(
            "itsaplan_list_issues",
            "List and filter issues across one or all projects.",
            {
                "project": {"type": "string"},
                "state": {"type": "string"},
                "state_type": {"type": "string", "enum": ["backlog", "unstarted", "started", "completed", "canceled"]},
                "priority": {"type": "string", "enum": ["urgent", "high", "medium", "low"]},
                "label": {"type": "string"},
                "bot": {"type": "string"},
                "assignee": {"type": "string"},
                "search": {"type": "string"},
                "include_archived": {"type": "boolean"},
                "limit": {"type": "integer"},
            },
            lambda a: list_issues(
                self.db,
                project_ref=a.get("project"),
                state=a.get("state"),
                state_type=a.get("state_type"),
                priority=a.get("priority"),
                label=a.get("label"),
                bot=a.get("bot"),
                assignee=a.get("assignee"),
                search=a.get("search"),
                include_archived=bool(a.get("include_archived", False)),
                limit=int(a.get("limit") or 50),
            ),
            annotations=READ_ANN,
        )

        self._add(
            "itsaplan_show_issue",
            "Show full issue details including labels, bot delegation, status timeline, and comment/activity feed.",
            {
                "issue": {"type": "string", "description": "Issue key (e.g. ORCA-1) or numeric ID."},
                "feed_limit": {"type": "integer"},
            },
            lambda a: show_issue(self.db, a["issue"], feed_limit=int(a.get("feed_limit") or 40)),
            required=["issue"],
            annotations=READ_ANN,
        )

        self._add(
            "itsaplan_create_issue",
            "Create a tracked issue with pipeline state, priority, labels, bot delegation, and optional PR/Orca item references.",
            {
                "project": {"type": "string", "description": "Project key (e.g. ORCA)."},
                "title": {"type": "string"},
                "description": {"type": "string"},
                "state": {"type": "string"},
                "priority": {"type": "string", "enum": ["urgent", "high", "medium", "low"]},
                "issue_type": {"type": "string"},
                "labels": {"type": "array", "items": {"type": "string"}},
                "bot": {"type": "string", "description": "Bot handle to delegate the issue to."},
                "assignee": {"type": "string"},
                "due_date": {"type": "string", "description": "YYYY-MM-DD."},
                "pr_url": {"type": "string"},
                "item_ref": {"type": "string"},
            },
            lambda a: create_issue(
                self.db,
                project_ref=a["project"],
                title=a["title"],
                description=a.get("description") or "",
                state=a.get("state"),
                priority=a.get("priority"),
                issue_type=a.get("issue_type"),
                labels=a.get("labels"),
                bot=a.get("bot"),
                assignee=a.get("assignee"),
                due_date=a.get("due_date"),
                pr_url=a.get("pr_url"),
                item_ref=a.get("item_ref"),
            ),
            required=["project", "title"],
            annotations=WRITE_ANN,
        )

        self._add(
            "itsaplan_update_issue",
            "Update an issue's title, description, state, priority, labels, bot delegation, assignee, due date, or archive state.",
            {
                "issue": {"type": "string"},
                "title": {"type": "string"},
                "description": {"type": "string"},
                "state": {"type": "string"},
                "priority": {"type": "string"},
                "add_labels": {"type": "array", "items": {"type": "string"}},
                "remove_labels": {"type": "array", "items": {"type": "string"}},
                "bot": {"type": "string"},
                "clear_bot": {"type": "boolean"},
                "assignee": {"type": "string"},
                "clear_assignee": {"type": "boolean"},
                "due_date": {"type": "string"},
                "archive": {"type": "boolean"},
                "actor_bot": {"type": "string"},
            },
            lambda a: update_issue(
                self.db,
                a["issue"],
                title=a.get("title"),
                description=a.get("description"),
                state=a.get("state"),
                priority=a.get("priority"),
                add_labels=a.get("add_labels"),
                remove_labels=a.get("remove_labels"),
                bot=a.get("bot"),
                clear_bot=bool(a.get("clear_bot", False)),
                assignee=a.get("assignee"),
                clear_assignee=bool(a.get("clear_assignee", False)),
                due_date=a.get("due_date"),
                archive=a.get("archive"),
                actor_bot=a.get("actor_bot"),
            ),
            required=["issue"],
            annotations=IDEMPOTENT_WRITE_ANN,
        )

        self._add(
            "itsaplan_move_issue",
            "Move an issue to a target pipeline state and optionally post a comment.",
            {
                "issue": {"type": "string"},
                "state": {"type": "string"},
                "comment": {"type": "string"},
                "actor_bot": {"type": "string"},
            },
            lambda a: move_issue(
                self.db,
                a["issue"],
                state=a["state"],
                comment=a.get("comment"),
                actor_bot=a.get("actor_bot"),
            ),
            required=["issue", "state"],
            annotations=WRITE_ANN,
        )

        self._add(
            "itsaplan_comment_issue",
            "Add a comment to an issue with bot/worker attribution.",
            {
                "issue": {"type": "string"},
                "body": {"type": "string"},
                "bot": {"type": "string"},
                "reply_to_id": {"type": "integer"},
            },
            lambda a: comment_issue(
                self.db,
                a["issue"],
                body=a["body"],
                actor_bot=a.get("bot"),
                reply_to_id=a.get("reply_to_id"),
            ),
            required=["issue", "body"],
            annotations=WRITE_ANN,
        )

        self._add(
            "itsaplan_log_activity",
            "One-command high-level activity, fix, or build logger. Updates an existing issue or creates a new tracked issue with structured comment and bot attribution.",
            {
                "summary": {"type": "string", "description": "Short high-level headline of the activity, fix, or build."},
                "project": {"type": "string", "description": "Project key (required if issue is not specified)."},
                "issue": {"type": "string", "description": "Existing issue key (e.g. ORCA-1) to append the log to."},
                "kind": {
                    "type": "string",
                    "enum": ["activity", "fix", "build", "release", "milestone", "incident", "note"],
                },
                "bot": {"type": "string", "description": "Orca bot or worker handle."},
                "details": {"type": "string", "description": "Detailed markdown description."},
                "state": {"type": "string", "description": "Optional state override (default: Done for fix/build/release, In Progress otherwise)."},
                "priority": {"type": "string", "enum": ["urgent", "high", "medium", "low"]},
                "labels": {"type": "array", "items": {"type": "string"}},
                "pr_url": {"type": "string"},
                "commit": {"type": "string"},
                "item_id": {"type": "string"},
                "worktree": {"type": "string"},
                "build_version": {"type": "string"},
            },
            lambda a: log_activity(
                self.db,
                summary=a["summary"],
                project_ref=a.get("project"),
                issue_ref=a.get("issue"),
                kind=a.get("kind") or "activity",
                bot=a.get("bot"),
                details=a.get("details") or "",
                state=a.get("state"),
                priority=a.get("priority"),
                labels=a.get("labels"),
                pr_url=a.get("pr_url"),
                commit=a.get("commit"),
                item_id=a.get("item_id"),
                worktree=a.get("worktree"),
                build_version=a.get("build_version"),
            ),
            required=["summary"],
            annotations=WRITE_ANN,
        )

        self._add(
            "itsaplan_activity_feed",
            "Read recent cross-project or project-scoped activity, fix, and build logs.",
            {
                "project": {"type": "string"},
                "bot": {"type": "string"},
                "kind": {"type": "string", "enum": ["comment", "activity"]},
                "since_hours": {"type": "integer"},
                "limit": {"type": "integer"},
            },
            lambda a: activity_feed(
                self.db,
                project_ref=a.get("project"),
                bot=a.get("bot"),
                kind=a.get("kind"),
                since_hours=a.get("since_hours"),
                limit=int(a.get("limit") or 30),
            ),
            annotations=READ_ANN,
        )

    def _handle_manage_states(self, a: dict[str, Any]) -> Any:
        action = a["action"]
        proj = a["project"]
        if action == "list":
            return list_states(self.db, proj)
        if action == "add":
            return add_state(
                self.db,
                proj,
                name=a.get("name") or "",
                state_type=a.get("state_type") or "started",
                color=a.get("color") or "#6b7280",
                wip_limit=a.get("wip_limit"),
                wip_mode=a.get("wip_mode") or "soft",
            )
        if action == "update":
            return update_state(
                self.db,
                proj,
                a.get("state") or "",
                name=a.get("name"),
                state_type=a.get("state_type"),
                color=a.get("color"),
                wip_limit=a.get("wip_limit"),
                wip_mode=a.get("wip_mode"),
            )
        if action == "delete":
            return delete_state(self.db, proj, a.get("state") or "", move_to=a.get("move_to"))
        raise ItsaplanError(f"Unsupported state action: {action!r}")

    def _handle_manage_labels(self, a: dict[str, Any]) -> Any:
        action = a["action"]
        proj = a["project"]
        if action == "list":
            return list_labels(self.db, proj)
        if action == "create":
            return create_label(
                self.db, proj, name=a.get("name") or "", color=a.get("color") or "#6b7280"
            )
        if action == "update":
            return update_label(
                self.db, proj, a.get("name") or "", new_name=a.get("new_name"), color=a.get("color")
            )
        if action == "delete":
            return delete_label(self.db, proj, a.get("name") or "")
        raise ItsaplanError(f"Unsupported label action: {action!r}")

    def list_tools(self) -> list[dict[str, Any]]:
        return list(self._tools)

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        handler = self._handlers.get(name)
        if handler is None:
            return {
                "isError": True,
                "content": [{"type": "text", "text": f"Unknown tool: {name}"}],
            }
        try:
            result = handler(arguments or {})
            text = json.dumps(result, indent=2, ensure_ascii=False, default=str)
            return {
                "isError": False,
                "content": [{"type": "text", "text": text}],
            }
        except ItsaplanError as exc:
            return {
                "isError": True,
                "content": [{"type": "text", "text": f"Error: {exc}"}],
            }
        except KeyError as exc:
            return {
                "isError": True,
                "content": [{"type": "text", "text": f"Missing required argument: {exc}"}],
            }
        except Exception as exc:
            return {
                "isError": True,
                "content": [{"type": "text", "text": f"Internal error: {exc}"}],
            }

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        """Process one JSON-RPC 2.0 request/notification dict."""
        method = msg.get("method")
        msg_id = msg.get("id")
        params = msg.get("params") or {}

        # JSON-RPC notification (no id -> no response).
        if msg_id is None:
            return None

        if method == "initialize":
            req_version = params.get("protocolVersion") or "2024-11-05"
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": req_version,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {
                        "name": "itsaplan-local-mcp",
                        "version": __version__,
                    },
                    "instructions": SERVER_INSTRUCTIONS,
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": self.list_tools()}}

        if method == "tools/call":
            tool_name = params.get("name", "")
            tool_args = params.get("arguments") or {}
            res = self.call_tool(tool_name, tool_args)
            return {"jsonrpc": "2.0", "id": msg_id, "result": res}

        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }


def _read_mcp_message(stream) -> tuple[dict[str, Any] | None, bool]:
    """Read one JSON-RPC message from stdio (newline JSON or Content-Length framed)."""
    while True:
        line = stream.readline()
        if not line:
            return None, False
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith("content-length:"):
            length = int(stripped.split(":", 1)[1].strip())
            # Consume remaining headers until empty line.
            while True:
                hdr = stream.readline()
                if not hdr or hdr.strip() == "":
                    break
            body = stream.read(length)
            return json.loads(body), True
        return json.loads(stripped), False


def _write_mcp_message(stream, msg: dict[str, Any], framed: bool) -> None:
    payload = json.dumps(msg, ensure_ascii=False, default=str)
    if framed:
        raw = payload.encode("utf-8")
        stream.write(f"Content-Length: {len(raw)}\r\n\r\n{payload}")
    else:
        stream.write(payload + "\n")
    stream.flush()


def serve_stdio(db: DatabaseClient | None = None) -> None:
    """Run the local MCP stdio loop until EOF."""
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    dispatcher = McpDispatcher(db)
    while True:
        try:
            msg, framed = _read_mcp_message(sys.stdin)
        except json.JSONDecodeError as exc:
            _write_mcp_message(
                sys.stdout,
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                },
                framed=False,
            )
            continue
        if msg is None:
            break
        resp = dispatcher.handle_message(msg)
        if resp is not None:
            _write_mcp_message(sys.stdout, resp, framed=framed)


def main() -> None:
    """Entry point for `itsaplan-local-mcp` console script."""
    serve_stdio()


if __name__ == "__main__":
    main()
