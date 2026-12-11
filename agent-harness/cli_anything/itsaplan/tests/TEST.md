# Test Plan & Verification — cli-anything-itsaplan

## Test Inventory

### 1. Unit Tests (`tests/test_core.py`)

Pure logic tests requiring no live database:

- **Env & Secret Safety (`utils/env.py`)**:
  - `.env` parsing with quotes, comments, blank lines.
  - `redact_database_url()` masks passwords cleanly and never leaks secrets in `ItsaplanConfig.safe_dict()`.
- **SQL Parameterization (`core/db.py`)**:
  - `encode_params_base64()` handles quotes, SQL metacharacters, newlines, and Unicode emojis losslessly.
  - `build_psql_script()` wraps SQL in `BEGIN; ... COMMIT;` with transaction-local `itsaplan.params`.
- **Validation & Parsing (`core/projects.py`, `core/issues.py`, `core/activity.py`, `core/bootstrap.py`)**:
  - `validate_project_key()` enforces `^[A-Z][A-Z0-9]{0,9}$`.
  - `validate_state_type()`, `validate_color()`, `validate_priority()`, `slugify_handle()`.
  - `parse_issue_ref()` parses `ORCA-42` and numeric IDs, rejects malformed strings.
  - `format_activity_markdown()` renders structured markdown with kind badge, bot, build, PR, commit, Orca item, and worktree metadata.
- **Locked Session State (`core/session.py`)**:
  - Atomic save/load round-trip and history cap enforcement.
- **Formatting (`utils/formatting.py`)**:
  - Table alignment, truncation, and JSON serialization.
- **MCP Protocol Dispatch (`mcp_server.py`)**:
  - `initialize` protocol negotiation, `ping`, notification silence (`id=None`), `tools/list` schema & annotation completeness, `tools/call` unknown-tool and error handling.

### 2. Real-Backend Integration & E2E Tests (`tests/test_full_e2e.py`)

Executed against the real local PostgreSQL instance (`itsaplan-postgres-1`) using isolated test project keys (`TCLI...`) cleaned up after each test run so real portfolio data stays clean:

- **Bootstrap Idempotency**: Running `bootstrap_local` twice produces the same workspace/team/owner/bots without duplicating rows.
- **PMO Project, Pipeline States, Labels, and Bots**:
  - Create test project -> verify default 5 columns, issue types, and labels.
  - Update project description -> add custom pipeline state (`QA Review`) -> update WIP limit -> create/rename/delete label -> register custom bot and attach to project.
- **Issue Lifecycle & Status Timeline**:
  - Create issue with labels, priority, bot delegation, PR & item refs -> verify `KEY-1` numbering and initial `issue_status` open row.
  - Move issue across states -> verify `issue_status` closed previous stretch and opened new stretch, plus `issue_activity` change-log row.
  - Post comment -> verify `issue_activity` comment row and attribution.
- **High-Level Activity / Fix / Build Logger & Feed**:
  - Log a `build` entry creating a tracked issue + structured comment.
  - Log a `fix` follow-up onto that same issue (`--issue`) and verify state transition + comment count + visibility in `activity_feed`.
- **Portfolio Overview**:
  - Verify `portfolio_overview` aggregates project counts, bot workload, attention queue, and recent logs accurately.
- **Installed CLI Subprocess E2E (`_resolve_cli`)**:
  - Invoke installed `cli-anything-itsaplan` via subprocess (`status --json`, `portfolio overview --json`, `project list --json`, `mcp tools --json`) and verify exit code 0 and valid JSON payload.
- **Live Stdio MCP Subprocess E2E**:
  - Spawn `cli-anything-itsaplan mcp serve`, send real JSON-RPC `initialize`, `tools/list`, and `tools/call` (`itsaplan_status`, `itsaplan_portfolio_overview`) over stdin, and verify valid JSON-RPC responses on stdout.

## Verification Results

Verified against local `itsaplan-postgres-1` (PostgreSQL 17) and `itsaplan-api-1` (`http://localhost:3000`):

- **Automated Test Suite**:
  - Command: `CLI_ANYTHING_FORCE_INSTALLED=1 python -X utf8 -m unittest discover -s agent-harness/cli_anything/itsaplan/tests -v`
  - Result: **19 / 19 tests passed (`OK`)** — 14 unit tests (`test_core.py`) + 5 full real-backend integration/E2E tests (`test_full_e2e.py`, including installed CLI subprocess and live stdio MCP JSON-RPC subprocess).
- **Live CLI & MCP Smoke Checks**:
  - `cli-anything-itsaplan bootstrap`: Idempotently created/verified owner, workspace `Orca Portfolio`, team `Orca Ops` (`slug=orca`), hub project `ORCA`, and 4 default Orca bots (`master-of-everything`, `portfolio-pm`, `engineering-lead`, `game-studio`).
  - `cli-anything-itsaplan activity log ... --project ORCA --kind build --bot engineering-lead`: Created `ORCA-1` with structured comment and fired Postgres `revision` triggers (`board:1 rev=3`, `issue:5 rev=5`).
  - `itsaplan-cli portfolio overview` and `cli-anything-itsaplan portfolio overview --json`: Returned accurate cross-project counts, bot workload, and recent build/fix trail.
  - `itsaplan-local-mcp`: Verified live stdio JSON-RPC `initialize` and `tools/call` (`itsaplan_list_projects`) returning persisted project data.
  - `curl http://localhost:3000/auth-config`: Confirmed live API reads bootstrapped database (`"hasUsers": true`).
