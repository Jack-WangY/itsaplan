---
name: cli-anything-itsaplan
description: Operate the local It's a Plan tracker from Orca agents via CLI (`cli-anything-itsaplan` / `itsaplan-cli`) or local stdio MCP (`itsaplan-local-mcp`) for portfolio overviews, PMO project/state/label/bot maintenance, and high-level activity/fix/build logging.
---

# cli-anything-itsaplan

Use this harness to read and write the local It's a Plan PostgreSQL instance directly without browser OAuth.

## Core Commands

| Goal | CLI Command | MCP Tool |
|------|-------------|----------|
| First-time or health check | `cli-anything-itsaplan bootstrap --json` | `itsaplan_bootstrap` |
| Owner portfolio dashboard | `cli-anything-itsaplan portfolio overview --json` | `itsaplan_portfolio_overview` |
| Log activity / fix / build | `cli-anything-itsaplan activity log "<summary>" -p <KEY> --kind fix --bot <bot> --json` | `itsaplan_log_activity` |
| Cross-project activity feed | `cli-anything-itsaplan activity feed --limit 20 --json` | `itsaplan_activity_feed` |
| List / create / update projects | `cli-anything-itsaplan project list\|create\|update --json` | `itsaplan_list_projects`, `itsaplan_create_project`, `itsaplan_update_project` |
| Manage pipeline states | `cli-anything-itsaplan project state list\|add\|update\|delete <KEY> ... --json` | `itsaplan_manage_states` |
| Manage labels | `cli-anything-itsaplan label list\|create\|update\|delete <KEY> ... --json` | `itsaplan_manage_labels` |
| Manage bots / workers | `cli-anything-itsaplan bot list\|register ... --json` | `itsaplan_list_bots`, `itsaplan_register_bot` |
| Full issue workflow | `cli-anything-itsaplan issue list\|show\|create\|update\|move\|comment ... --json` | `itsaplan_list_issues`, `itsaplan_show_issue`, `itsaplan_create_issue`, `itsaplan_update_issue`, `itsaplan_move_issue`, `itsaplan_comment_issue` |

## Conventions

- Pass `--json` on CLI calls from scripts/agents for deterministic parsing.
- Always pass `--bot <your-bot-handle>` when logging activities or updating issues so the owner's portfolio view attributes work accurately.
- Use `--kind fix`, `--kind build`, `--kind release`, `--kind activity`, `--kind milestone`, or `--kind incident` with `activity log` to keep the progress trail structured.
- Pass `--issue <KEY-N>` to `activity log` when appending progress to an existing tracked issue instead of creating a new one.
