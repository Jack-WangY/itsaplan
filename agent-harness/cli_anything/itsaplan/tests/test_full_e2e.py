"""Real-backend integration and E2E tests against the local It's a Plan stack.

Creates an isolated temporary project (TCLI...) per test run and deletes it on
teardown so live portfolio projects stay clean.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest
import uuid

from cli_anything.itsaplan.core.activity import activity_feed, log_activity
from cli_anything.itsaplan.core.bootstrap import bootstrap_local
from cli_anything.itsaplan.core.db import DatabaseClient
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
    list_projects,
    register_bot,
    update_label,
    update_project,
    update_state,
)
from cli_anything.itsaplan.mcp_server import McpDispatcher


def _resolve_cli(name: str = "cli-anything-itsaplan") -> list[str]:
    """Resolve installed CLI executable (respects CLI_ANYTHING_FORCE_INSTALLED=1)."""
    found = shutil.which(name)
    if found:
        return [found]
    if os.environ.get("CLI_ANYTHING_FORCE_INSTALLED") == "1":
        raise RuntimeError(f"CLI_ANYTHING_FORCE_INSTALLED=1 but {name!r} was not found on PATH")
    return [sys.executable, "-X", "utf8", "-m", "cli_anything.itsaplan"]


class TestRealBackendE2E(unittest.TestCase):
    db: DatabaseClient
    test_key: str
    test_bot: str

    @classmethod
    def setUpClass(cls) -> None:
        cls.db = DatabaseClient()
        cls.test_key = f"TCLI{uuid.uuid4().hex[:4].upper()}"
        cls.test_bot = f"test-bot-{uuid.uuid4().hex[:6]}"
        # Ensure base workspace/team exists cleanly.
        bootstrap_local(cls.db)

    @classmethod
    def tearDownClass(cls) -> None:
        # Clean up isolated test project & test bot without touching real projects.
        cls.db.query_one(
            """
            WITH p AS (SELECT current_setting('itsaplan.params')::jsonb AS j),
            del_proj AS (
                DELETE FROM project WHERE key = (SELECT j->>'key' FROM p)
                RETURNING id
            ),
            del_bot_user AS (
                DELETE FROM "user"
                WHERE id IN (
                    SELECT user_id FROM ai_agent WHERE username = (SELECT j->>'bot' FROM p)
                )
                RETURNING id
            )
            SELECT json_build_object(
                'deleted_projects', (SELECT count(*)::int FROM del_proj),
                'deleted_bots', (SELECT count(*)::int FROM del_bot_user)
            )
            """,
            {"key": cls.test_key, "bot": cls.test_bot},
        )

    def test_01_bootstrap_is_idempotent(self) -> None:
        first = bootstrap_local(self.db)
        second = bootstrap_local(self.db)
        self.assertTrue(first["ok"])
        self.assertTrue(second["ok"])
        self.assertEqual(first["workspace"]["id"], second["workspace"]["id"])
        self.assertEqual(first["team"]["id"], second["team"]["id"])
        self.assertFalse(second["workspace"]["created"])
        self.assertFalse(second["team"]["created"])

    def test_02_pmo_project_states_labels_and_bots(self) -> None:
        proj = create_project(
            self.db,
            key=self.test_key,
            name="E2E Verification Project",
            description="Automated CLI-Anything verification project",
            preset="software",
            labels=["e2e", "pmo-test"],
        )
        self.assertEqual(proj["key"], self.test_key)
        self.assertEqual(len(proj["states"]), 5)
        self.assertIn("e2e", [l["name"] for l in proj["labels"]])

        # Update project metadata.
        updated = update_project(
            self.db, self.test_key, description="Updated PMO categorization scope"
        )
        self.assertEqual(updated["description"], "Updated PMO categorization scope")

        # Add, update, and delete custom pipeline state.
        qa_state = add_state(
            self.db, self.test_key, name="QA Review", state_type="started", color="#0ea5e9", wip_limit=3
        )
        self.assertEqual(qa_state["name"], "QA Review")
        self.assertEqual(qa_state["wip_limit"], 3)

        qa_upd = update_state(self.db, self.test_key, "QA Review", wip_limit=5, wip_mode="hard")
        self.assertEqual(qa_upd["wip_limit"], 5)
        self.assertEqual(qa_upd["wip_mode"], "hard")

        # Label CRUD.
        lbl = create_label(self.db, self.test_key, name="temp-tag", color="#8b5cf6")
        self.assertEqual(lbl["name"], "temp-tag")
        lbl2 = update_label(self.db, self.test_key, "temp-tag", new_name="renamed-tag")
        self.assertEqual(lbl2["name"], "renamed-tag")
        del_lbl = delete_label(self.db, self.test_key, "renamed-tag")
        self.assertTrue(del_lbl["deleted"])

        # Register custom bot and verify presence in list_bots.
        bot = register_bot(
            self.db,
            handle=self.test_bot,
            name="E2E Worker Bot",
            instructions="Runs E2E verification checks.",
            project_refs=[self.test_key],
            all_projects=False,
        )
        self.assertEqual(bot["username"], self.test_bot)
        all_bots = list_bots(self.db)
        self.assertIn(self.test_bot, [b["username"] for b in all_bots])

        # Clean up extra state.
        del_st = delete_state(self.db, self.test_key, "QA Review")
        self.assertTrue(del_st["deleted"])

        # Verify project appears in list_projects and get_project.
        projs = list_projects(self.db)
        self.assertIn(self.test_key, [p["key"] for p in projs])
        fetched = get_project(self.db, self.test_key)
        self.assertEqual(fetched["key"], self.test_key)

    def test_03_issue_lifecycle_and_activity_logging(self) -> None:
        # Ensure test project exists even if test ran standalone.
        create_project(
            self.db, key=self.test_key, name="E2E Verification Project", if_not_exists=True
        )

        # Create issue with labels, priority, bot delegation, PR & item refs.
        created = create_issue(
            self.db,
            project_ref=self.test_key,
            title="Build local CLI harness",
            description="Implement CLI and local stdio MCP.",
            state="Todo",
            priority="high",
            labels=["build", "cli"],
            bot=self.test_bot,
            pr_url="https://github.com/Jack-WangY/itsaplan/pull/999",
            item_ref="item_e2e_1",
        )
        issue_key = created["key"]
        self.assertTrue(issue_key.startswith(f"{self.test_key}-"))
        self.assertEqual(created["state"], "Todo")
        self.assertEqual(created["priority"], "high")
        self.assertEqual(created["delegate_username"], self.test_bot)
        self.assertEqual(len(created["status_timeline"]), 1)
        self.assertIn("pull/999", created["description"])

        # Move issue and add comment.
        moved = move_issue(
            self.db,
            issue_key,
            state="In Progress",
            comment="Started implementation pass.",
            actor_bot=self.test_bot,
        )
        self.assertEqual(moved["state"], "In Progress")
        self.assertEqual(len(moved["status_timeline"]), 2)
        self.assertIsNotNone(moved["status_timeline"][0]["left_at"])
        self.assertIsNone(moved["status_timeline"][1]["left_at"])

        # Update labels & priority.
        upd = update_issue(
            self.db,
            issue_key,
            priority="urgent",
            add_labels=["blocked"],
            remove_labels=["cli"],
            actor_bot=self.test_bot,
        )
        self.assertEqual(upd["priority"], "urgent")
        self.assertIn("blocked", upd["labels"])
        self.assertNotIn("cli", upd["labels"])

        # Post standalone comment.
        cmt = comment_issue(self.db, issue_key, body="Unblocked after schema check.", actor_bot=self.test_bot)
        self.assertEqual(cmt["issue_key"], issue_key)

        # One-command activity log: create new tracked build log.
        build_log = log_activity(
            self.db,
            project_ref=self.test_key,
            summary="Packaged cli-anything-itsaplan v0.1.0",
            kind="build",
            bot=self.test_bot,
            details="Verified PostgreSQL triggers and JSONB parameter binding.",
            build_version="0.1.0",
            commit="deadbeef",
        )
        self.assertEqual(build_log["action"], "created_and_logged")
        self.assertEqual(build_log["state"], "Done")
        self.assertIn("build", build_log["labels"])

        # Append a fix log onto the first issue and transition it to Done.
        fix_log = log_activity(
            self.db,
            issue_ref=issue_key,
            summary="Resolved Docker transport fallback",
            kind="fix",
            bot=self.test_bot,
            state="Done",
            details="Auto-detects itsaplan-postgres-1 when host port 5432 is not published.",
        )
        self.assertEqual(fix_log["action"], "logged_on_issue")
        self.assertEqual(fix_log["issue_key"], issue_key)
        self.assertEqual(fix_log["state"], "Done")

        # Verify listing, detail, feed, and portfolio overview.
        listed = list_issues(self.db, project_ref=self.test_key, bot=self.test_bot)
        self.assertGreaterEqual(len(listed), 2)

        detail = show_issue(self.db, issue_key)
        comment_bodies = [f["body"] for f in detail["feed"] if f["kind"] == "comment"]
        self.assertTrue(any("Resolved Docker transport fallback" in b for b in comment_bodies))

        feed = activity_feed(self.db, project_ref=self.test_key, limit=20)
        self.assertGreaterEqual(len(feed), 3)

        overview = portfolio_overview(self.db, recent_limit=10)
        self.assertGreaterEqual(overview["summary"]["project_count"], 1)
        self.assertIn(self.test_key, [p["key"] for p in overview["projects"]])
        self.assertIn(self.test_bot, [b["username"] for b in overview["bots"]])

    def test_04_mcp_in_process_and_stdio_subprocess(self) -> None:
        dispatcher = McpDispatcher(self.db)
        res = dispatcher.call_tool("itsaplan_portfolio_overview", {"recent_limit": 5})
        self.assertFalse(res["isError"])
        payload = json.loads(res["content"][0]["text"])
        self.assertIn("summary", payload)
        self.assertIn("projects", payload)

        # Spawn real stdio MCP server via installed CLI command.
        cmd = _resolve_cli("cli-anything-itsaplan") + ["mcp", "serve"]
        requests = "\n".join(
            [
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "initialize",
                        "params": {"protocolVersion": "2024-11-05"},
                    }
                ),
                json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
                json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {"name": "itsaplan_status", "arguments": {}},
                    }
                ),
            ]
        ) + "\n"
        proc = subprocess.run(
            cmd,
            input=requests,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, msg=f"stderr: {proc.stderr}")
        responses = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        self.assertEqual(len(responses), 3)
        self.assertEqual(responses[0]["id"], 1)
        self.assertEqual(responses[1]["id"], 2)
        self.assertGreaterEqual(len(responses[1]["result"]["tools"]), 18)
        self.assertEqual(responses[2]["id"], 3)
        self.assertFalse(responses[2]["result"]["isError"])
        status_data = json.loads(responses[2]["result"]["content"][0]["text"])
        self.assertTrue(status_data["ok"])

    def test_05_installed_cli_subprocess_smoke(self) -> None:
        cli_cmd = _resolve_cli("cli-anything-itsaplan")
        for sub in (
            ["status", "--json"],
            ["portfolio", "overview", "--json"],
            ["project", "list", "--json"],
            ["mcp", "tools", "--json"],
        ):
            proc = subprocess.run(
                cli_cmd + sub,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
            )
            self.assertEqual(proc.returncode, 0, msg=f"{sub} failed: {proc.stderr}")
            parsed = json.loads(proc.stdout)
            self.assertIsNotNone(parsed)


if __name__ == "__main__":
    unittest.main()
