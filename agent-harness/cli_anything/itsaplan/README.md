# cli-anything-itsaplan

Agent-native CLI and local stdio MCP server for **It's a Plan**, backed directly by the local PostgreSQL instance with zero browser-auth friction.

## Installation

```bash
python -m pip install ./agent-harness
```

Or invoke directly via PATH wrappers (`cli-anything-itsaplan`, `itsaplan-cli`, `itsaplan-local-mcp`).

## Quick Start

```bash
# 1. Idempotent local workspace, team, bots, and ORCA hub project bootstrap
cli-anything-itsaplan bootstrap

# 2. Top-level owner portfolio overview
cli-anything-itsaplan portfolio overview
cli-anything-itsaplan portfolio overview --json

# 3. PMO project, pipeline state, label, and bot management
cli-anything-itsaplan project create GAME "Game Studio" -d "Godot game production" --label gameplay --label build
cli-anything-itsaplan project state add GAME "QA Review" --type started --color "#0ea5e9"
cli-anything-itsaplan label create GAME "milestone-1" --color "#8b5cf6"
cli-anything-itsaplan bot register qa-worker --name "QA Worker" --project GAME

# 4. Issue lifecycle
cli-anything-itsaplan issue create -p GAME -t "Ship playable slice" --state "In Progress" --bot game-studio --priority high
cli-anything-itsaplan issue move GAME-1 Done -c "Playtest passed" --bot game-studio
cli-anything-itsaplan issue show GAME-1 --json

# 5. One-command high-level activity / fix / build logger
cli-anything-itsaplan activity log "Fixed combat hitbox desync" --project GAME --kind fix --bot game-studio --build v0.2.1 --details "Aligned collision mask with animation frame."
cli-anything-itsaplan activity feed --limit 15

# 6. Local stdio MCP server for Orca bots
cli-anything-itsaplan mcp serve
# or
itsaplan-local-mcp
```

## Registering with Orca Bots

```bash
orca bot tools add "cli-anything-itsaplan mcp serve" --name itsaplan --bot "Master of Everything"
orca bot tools add "cli-anything-itsaplan mcp serve" --name itsaplan --bot "Portfolio PM"
orca bot tools add "cli-anything-itsaplan mcp serve" --name itsaplan --bot "Engineering Lead"
orca bot tools add "cli-anything-itsaplan mcp serve" --name itsaplan --bot "Game Studio"
```

## Configuration

The CLI auto-discovers `.env` from `--env-file`, `ITSAPLAN_ENV_FILE`, `ITSAPLAN_HOME`, the current directory, the repo root, or `~/projects/itsaplan/.env`.

- `ITSAPLAN_DB_TRANSPORT`: `auto` (default), `docker`, or `tcp`
- `ITSAPLAN_DB_CONTAINER`: Docker Postgres container name (default auto-detected `itsaplan-postgres-1`)
- `ITSAPLAN_DATABASE_URL` / `DATABASE_URL`: direct Postgres URL when using TCP mode
- `ITSAPLAN_SESSION_FILE`: custom path for CLI session state

Secrets from `.env` are never logged or emitted in CLI or MCP responses.
