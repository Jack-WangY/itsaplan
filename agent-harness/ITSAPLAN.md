# It's a Plan — CLI-Anything Agent Harness Architecture

## Target Software Analysis

- **Software**: It's a Plan (self-hosted project tracker; Bun + Elysia API + Next.js web + Drizzle ORM + PostgreSQL 17).
- **Local Deployment**: `C:/Users/harje/projects/itsaplan` via `docker-compose.yml` (`itsaplan-postgres-1`, `itsaplan-api-1` on `http://localhost:3000`, `itsaplan-web-1` on `http://localhost:3001`, `itsaplan-worker-1`, `itsaplan-bot-1`, `itsaplan-minio-1`).
- **Upstream Isolation**: All harness files live under `agent-harness/` without modifying upstream `apps/`, `packages/`, or compose files so future `upstream` rebases stay conflict-free.

## Database Schema & Live Invariants

Core PostgreSQL tables backed by `packages/db/src/schema/app.ts` and `auth.ts`:

| Domain | Tables | Key Invariants |
|--------|--------|----------------|
| Identity & Access | `"user"`, `workspace`, `workspace_manager`, `team`, `team_member`, `project_member` | First user has `role = 'god'`. Workspace has one `owner` in `workspace_manager`. Bot users are rows in `"user"` linked 1:1 from `ai_agent.user_id` and added to `team_member` (`role = 'agent'`) and `project_member`. |
| Projects & Pipelines | `project`, `project_column`, `issue_type`, `project_setting`, `label`, `label_group` | `project.key` matches `^[A-Z][A-Z0-9]{0,9}$` and is unique per team. `project.next_sequence` is atomically incremented on issue creation. `project_column.state_type` is one of `backlog`, `unstarted`, `started`, `completed`, `canceled`. |
| Work Items & Activity | `issue`, `issue_status`, `issue_label`, `issue_activity`, `issue_development_link` | Human key is `<PROJECT_KEY>-<sequence_number>`. Every column entry closes the open `issue_status` row (`left_at IS NULL`) and opens a new row. `issue_activity` holds both `kind = 'comment'` (`body`) and `kind = 'activity'` (`action`, `payload`). |
| Live UI Sync | `revision` + 36 Postgres triggers (`issue_rev`, `issue_activity_rev`, `issue_label_rev`, ...) | Direct SQL writes fire the same Postgres triggers as the Elysia API, so connected web clients receive live updates automatically. |

## Backend Transport Strategy

`docker-compose.yml` keeps PostgreSQL internal to the Docker network (port 5432 is not published on the host unless using `docker-compose.dev.yml`). To work out of the box with zero compose changes:

1. **Direct TCP (`psycopg`)**: Used when `DATABASE_URL` / `ITSAPLAN_DATABASE_URL` points to a reachable TCP Postgres port and `psycopg` is installed.
2. **Docker Exec (`docker exec -i <container> psql`)**: Auto-detected fallback (or explicit via `ITSAPLAN_DB_CONTAINER` / `--container`) against the local `itsaplan-postgres-1` container. Parameters are passed as base64-encoded JSONB (`convert_from(decode(..., 'base64'), 'UTF8')::jsonb`) so every query is injection-safe and preserves full UTF-8/markdown/newline fidelity.

Secrets from `.env` are never printed, logged, or returned in CLI/MCP output.

## Capability Map

1. **Local Bootstrap (`bootstrap`, `status`)**: Idempotent owner, workspace, team, default Orca bots, and hub project setup, plus human Web UI user attachment.
2. **Portfolio Overview (`portfolio overview`)**: Owner-facing summary across all projects, pipeline state counts, active bots/workers, in-progress and blocked attention queue, and recent build/fix/activity trail.
3. **PMO Project & Pipeline Management (`project`, `project state`, `label`, `bot`)**: Create/update projects, customize pipeline columns and WIP limits, maintain categorization labels, and register/attach Orca bots.
4. **Issue & Activity Logging (`issue`, `activity log|feed`)**: Full issue lifecycle with status timeline tracking, bot delegation, structured comments, PR/commit/Orca-item references, and one-command high-level activity/fix/build logging.
5. **Local Stdio MCP Server (`mcp serve` / `itsaplan-local-mcp`)**: JSON-RPC 2.0 stdio MCP server exposing all capabilities for `orca bot tools add` with zero browser-auth friction.
