"""Unit tests for cli_anything.itsaplan (no live database required)."""

from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path

from cli_anything.itsaplan.core.activity import format_activity_markdown
from cli_anything.itsaplan.core.bootstrap import slugify_handle
from cli_anything.itsaplan.core.db import (
    DatabaseClient,
    ValidationError,
    build_psql_script,
    encode_params_base64,
)
from cli_anything.itsaplan.core.issues import parse_issue_ref, validate_priority
from cli_anything.itsaplan.core.projects import (
    validate_color,
    validate_project_key,
    validate_state_type,
)
from cli_anything.itsaplan.core.session import (
    SessionState,
    load_session,
    record_history,
    save_session,
)
from cli_anything.itsaplan.mcp_server import McpDispatcher
from cli_anything.itsaplan.utils.env import (
    ItsaplanConfig,
    parse_dotenv,
    redact_database_url,
)
from cli_anything.itsaplan.utils.formatting import dump_json, format_table, short_ts


class TestEnvAndSecrets(unittest.TestCase):
    def test_parse_dotenv_handles_quotes_and_comments(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / ".env"
            p.write_text(
                "\n".join(
                    [
                        "# comment",
                        "POSTGRES_USER=itsaplan",
                        'POSTGRES_PASSWORD="super-secret-value"',
                        "API_URL='http://localhost:3000'",
                        "APP_URL=http://localhost:3001 # inline comment",
                        "INVALID LINE",
                    ]
                ),
                encoding="utf-8",
            )
            parsed = parse_dotenv(p)
            self.assertEqual(parsed["POSTGRES_USER"], "itsaplan")
            self.assertEqual(parsed["POSTGRES_PASSWORD"], "super-secret-value")
            self.assertEqual(parsed["API_URL"], "http://localhost:3000")
            self.assertEqual(parsed["APP_URL"], "http://localhost:3001")

    def test_redact_database_url_masks_password(self) -> None:
        raw = "postgres://itsaplan:TopSecret123!@127.0.0.1:5432/itsaplan"
        redacted = redact_database_url(raw)
        self.assertIsNotNone(redacted)
        assert redacted is not None
        self.assertNotIn("TopSecret123!", redacted)
        self.assertIn("itsaplan:***@127.0.0.1:5432/itsaplan", redacted)

    def test_safe_dict_never_contains_password(self) -> None:
        cfg = ItsaplanConfig(
            transport="tcp",
            database_url="postgres://user:my_secret_pw@localhost:5432/itsaplan",
            docker_container=None,
            pg_user="user",
            pg_database="itsaplan",
            api_url="http://localhost:3000",
            app_url="http://localhost:3001",
            env_file="/tmp/.env",
        )
        serialized = dump_json(cfg.safe_dict())
        self.assertNotIn("my_secret_pw", serialized)


class TestSqlParameterization(unittest.TestCase):
    def test_encode_params_base64_roundtrips_special_chars(self) -> None:
        params = {
            "title": "Fix 'quotes' and \"double\"; DROP TABLE issue; --",
            "body": "Line 1\nLine 2 🚀",
            "count": 7,
        }
        b64 = encode_params_base64(params)
        self.assertRegex(b64, r"^[A-Za-z0-9+/=]+$")
        decoded = json.loads(base64.b64decode(b64).decode("utf-8"))
        self.assertEqual(decoded, params)

    def test_build_psql_script_wraps_transaction(self) -> None:
        script = build_psql_script("SELECT json_build_object('ok', true)", {"x": 1})
        self.assertTrue(script.startswith("BEGIN;\n"))
        self.assertIn("set_config('itsaplan.params'", script)
        self.assertTrue(script.strip().endswith("COMMIT;"))


class TestValidationAndParsing(unittest.TestCase):
    def test_validate_project_key(self) -> None:
        self.assertEqual(validate_project_key("orca"), "ORCA")
        self.assertEqual(validate_project_key("G2D"), "G2D")
        for bad in ("", "1ABC", "TOOLONGKEY123", "A-B", "A_B"):
            with self.assertRaises(ValidationError):
                validate_project_key(bad)

    def test_validate_state_type_and_color_and_priority(self) -> None:
        self.assertEqual(validate_state_type("STARTED"), "started")
        with self.assertRaises(ValidationError):
            validate_state_type("invalid")

        self.assertEqual(validate_color("#0EA5E9"), "#0ea5e9")
        with self.assertRaises(ValidationError):
            validate_color("red")

        self.assertEqual(validate_priority("HIGH"), "high")
        self.assertIsNone(validate_priority("none"))
        with self.assertRaises(ValidationError):
            validate_priority("critical")

    def test_slugify_handle(self) -> None:
        self.assertEqual(slugify_handle("Master of Everything"), "master-of-everything")
        self.assertEqual(slugify_handle("Portfolio_PM!!"), "portfolio-pm")
        with self.assertRaises(ValidationError):
            slugify_handle("!!!")

    def test_parse_issue_ref(self) -> None:
        self.assertEqual(parse_issue_ref("orca-42"), ("ORCA", 42, None))
        self.assertEqual(parse_issue_ref("123"), (None, None, 123))
        for bad in ("", "ORCA", "ORCA-", "-5", "123-4"):
            with self.assertRaises(ValidationError):
                parse_issue_ref(bad)

    def test_format_activity_markdown(self) -> None:
        md = format_activity_markdown(
            kind="build",
            summary="Shipped v0.4.0 local harness",
            details="Added CLI + stdio MCP server.",
            bot="engineering-lead",
            pr_url="https://github.com/Jack-WangY/itsaplan/pull/1",
            commit="abc1234",
            item_id="item_99",
            worktree="itsaplan-local-cli-mcp",
            build_version="0.4.0",
        )
        self.assertIn("**[BUILD]** Shipped v0.4.0 local harness", md)
        self.assertIn("`engineering-lead`", md)
        self.assertIn("`0.4.0`", md)
        self.assertIn("https://github.com/Jack-WangY/itsaplan/pull/1", md)
        self.assertIn("`abc1234`", md)
        self.assertIn("`item_99`", md)
        self.assertIn("`itsaplan-local-cli-mcp`", md)


class TestSessionAndFormatting(unittest.TestCase):
    def test_session_roundtrip_and_history_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            sp = Path(tmp) / "session.json"
            save_session(SessionState(project_key="ORCA", bot="portfolio-pm"), path=sp)
            loaded = load_session(path=sp)
            self.assertEqual(loaded.project_key, "ORCA")
            self.assertEqual(loaded.bot, "portfolio-pm")

            for idx in range(55):
                record_history("activity log", f"entry {idx}", path=sp)
            loaded2 = load_session(path=sp)
            self.assertEqual(len(loaded2.history), 50)
            self.assertEqual(loaded2.history[-1]["summary"], "entry 54")

    def test_formatting_helpers(self) -> None:
        tbl = format_table(["KEY", "TITLE"], [["ORCA-1", "Short title"]])
        self.assertIn("ORCA-1", tbl)
        self.assertIn("Short title", tbl)
        self.assertEqual(short_ts("2026-12-11T06:30:12.000Z"), "2026-12-11 06:30")
        self.assertEqual(short_ts(None), "-")


class TestMcpProtocolUnit(unittest.TestCase):
    def setUp(self) -> None:
        cfg = ItsaplanConfig(
            transport="docker",
            database_url=None,
            docker_container="nonexistent-test-container",
            pg_user="itsaplan",
            pg_database="itsaplan",
            api_url="http://localhost:3000",
            app_url="http://localhost:3001",
            env_file=None,
        )
        self.dispatcher = McpDispatcher(DatabaseClient(cfg))

    def test_initialize_ping_and_notification(self) -> None:
        init_resp = self.dispatcher.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-03-26"},
            }
        )
        assert init_resp is not None
        self.assertEqual(init_resp["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "itsaplan-local-mcp")

        # Notifications without id must produce no response.
        notif = self.dispatcher.handle_message(
            {"jsonrpc": "2.0", "method": "notifications/initialized"}
        )
        self.assertIsNone(notif)

        ping = self.dispatcher.handle_message({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        assert ping is not None
        self.assertEqual(ping["result"], {})

    def test_tools_list_and_unknown_tool(self) -> None:
        resp = self.dispatcher.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/list"})
        assert resp is not None
        tools = resp["result"]["tools"]
        names = {t["name"] for t in tools}
        expected = {
            "itsaplan_bootstrap",
            "itsaplan_status",
            "itsaplan_portfolio_overview",
            "itsaplan_list_projects",
            "itsaplan_get_project",
            "itsaplan_create_project",
            "itsaplan_update_project",
            "itsaplan_manage_states",
            "itsaplan_manage_labels",
            "itsaplan_list_bots",
            "itsaplan_register_bot",
            "itsaplan_list_issues",
            "itsaplan_show_issue",
            "itsaplan_create_issue",
            "itsaplan_update_issue",
            "itsaplan_move_issue",
            "itsaplan_comment_issue",
            "itsaplan_log_activity",
            "itsaplan_activity_feed",
        }
        self.assertTrue(expected.issubset(names))
        for tool in tools:
            self.assertIn("inputSchema", tool)
            self.assertIn("annotations", tool)

        unknown = self.dispatcher.handle_message(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "no_such_tool", "arguments": {}},
            }
        )
        assert unknown is not None
        self.assertTrue(unknown["result"]["isError"])


if __name__ == "__main__":
    unittest.main()
