# Operations Manual

This manual is the primary entry point for setting up, deploying, and operating the v3 codex-slack system.

## System Overview

codex-slack v3 is a self-hosted chat platform for LLM coding agents. There is no Slack or Discord dependency — the web UI is the only frontend.

**Runtime components:**

| Component | What it is | Port |
|-----------|-----------|------|
| **master** | FastAPI app: REST API + Vue 3 SPA + WebSocket hub + MQTT client | 8080 |
| **mosquitto** | MQTT broker (Eclipse Mosquitto 2) | 1883 (internal only) |
| **agent containers** | One container per workspace; runs the claude/codex CLI | none |

**Persistent storage:**

| Location | What is stored |
|----------|---------------|
| `postgres_data` Docker volume → `/var/lib/postgresql/data` | Postgres: workspaces, topics, messages, sessions, agent configs (default since v5.0; bundled Postgres only) |
| `master_data` Docker volume → `/opt/codex-slack/data/master/` | Attachments, DB snapshots, and — for SQLite installs — `master_data.db` |
| `codex-claude-{workspace_id}` Docker volume → `/home/appuser/.claude` | Per-workspace Claude Code session state |
| `codex-mrdeed-{workspace_id}` Docker volume → `/home/appuser/.mr-deed` | Per-workspace mr-deed session trajectories (`sessions/<session_id>.traj.json`) |

## Prerequisites

- Docker (or Podman) with Compose support on the host
- `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN` for Claude Code agents
- `GH_TOKEN` for private repository access
- SSH agent socket (optional) for SSH-based Git authentication

## Quick Start (Docker Compose)

```bash
# 1. Clone the repository
git clone https://github.com/<org>/codex-slack.git
cd codex-slack

# 2. Create an env file from the example and fill in your secrets
cp .env.example .env
# Set at minimum: ANTHROPIC_API_KEY, GH_TOKEN,
# DEV_DOCKER_HOST=unix:///var/run/docker.sock (for a local Docker socket),
# COMPOSE_PROFILES=db-bundled, and POSTGRES_PASSWORD=<openssl rand -hex 24>

# 3. Create the shared Traefik network once (dev stacks route through it)
docker network create sre-traefik-public

# 4. Build and start the dev stack for the current branch
just dev-up

# 5. Open the UI at the URL printed by dev-up:
#    http://master.<branch-slug>.<host-ip-dashed>.nip.io
```

The base compose file (`docker-compose.yml`) is a neutral shared layer — it has no `build:` and publishes no ports, so it is never used alone. `just dev-up` pairs it with `docker-compose.dev.yml` (builds from your working tree, routes via Traefik) and `docker-compose.postgres.yml` (starts the bundled Postgres service); `just deploy <env> <tag>` pairs it with `docker-compose.deploy.yml` (CI-built image pinned by digest, published on host port 8080) and `docker-compose.postgres.yml`. Both start `master`, `mosquitto`, and the bundled Postgres when `COMPOSE_PROFILES=db-bundled` is set. Agent containers are spawned by master when you create a workspace in the UI. Dev-shape routing requires the host Traefik harness — see [`docs/sre.md`](../sre.md).

## Compose Configuration

Key environment variables and bind-mounts (see [`docs/references/config.md`](../references/config.md) for full reference):

| Env Var | Default | Notes |
|---------|---------|-------|
| `MASTER_AGENT_BASE_IMAGE` | `codex-slack-master:latest` | Image used for new agent containers |
| `CONTAINER_RUNTIME` | `docker` | Use `podman` for rootless Podman |
| `CONTAINER_SOCKET_PATH` | `/var/run/docker.sock` | Host path to the container socket |
| `MQTT_HOST` | `mosquitto` | Set automatically by compose network DNS |
| `MASTER_DRY_RUN` | `false` | Set to `true` to disable container spawning |

For rootless Podman, set `CONTAINER_SOCKET_PATH=/run/user/$(id -u)/podman/podman.sock` and add the `DOCKER_GID` of the socket owner.

## Database

### Supported providers

Postgres (PostgreSQL 17) is the default provider since v5.0 and is the production-supported target. SQLite is also supported as an opt-in alternative (set `DATABASE_URL` to a `sqlite+pysqlite://` URL). MySQL support is deferred; master refuses to start if `DATABASE_URL` uses a `mysql` scheme. See [ADR-0020](../decisions/0020-mysql-support-details.md).

### Configuration

See [`docs/references/config.md`](../references/config.md) § Database for the full variable reference. The short version:

- **Bundled Postgres**: set `COMPOSE_PROFILES=db-bundled` and `POSTGRES_PASSWORD=<hex>` in `.env`. Master builds `postgresql+psycopg://master:<pw>@postgres:5432/master` automatically.
- **Managed (external) Postgres**: leave `COMPOSE_PROFILES` unset, set `DATABASE_URL=postgresql+psycopg://user:pw@host:5432/db`.
- **SQLite (opt-in)**: set `DATABASE_URL=sqlite+pysqlite:////path/to/master_data.db`.

Master refuses to start if neither `DATABASE_URL` nor `POSTGRES_PASSWORD` is set.

### Startup migration behaviour

On every start, `startup_db()` checks the Alembic revision:

- **Empty DB** (no tables): `alembic upgrade head` runs automatically, then master starts.
- **Up-to-date**: master starts immediately.
- **Behind** (older revision): master exits 1 with the message `ERROR: DB schema is behind code`. Run the migration before restarting:

  ```bash
  # In the running master container or a one-off container:
  bash scripts/db.sh migrate
  # — or, to snapshot first (recommended):
  bash scripts/db.sh snapshot-and-migrate
  ```

  For staging and prod, use `just migrate <env> <tag>` (prod: add `confirm=yes`) and then `just deploy <env> <tag>`: it runs the snapshot-and-migrate from the target tag's image with master stopped, is idempotent, and refuses a database that is ahead of the image. `just deploy` prints this hint itself when master reports `schema is behind`. The manual runbook `.sre/operations/db-snapshot-migrate.md` remains as a fallback.

- **Ahead** (newer revision than this code knows): master exits 1 pointing at a possible accidental downgrade. Do not modify the database; restore the correct version of the code.

- **Pre-baseline SQLite** (existing install from before v5.0, no `alembic_version` table): pre-baseline fixups are applied in-place and the baseline is stamped automatically. No operator action needed.

### Backup

#### Bundled Postgres

```bash
# pg_dump from inside the running container (streaming, no temp file on host)
docker compose -f docker-compose.yml -f docker-compose.postgres.yml \
  exec postgres pg_dump -U master -d master --no-owner \
  > "master-pg-$(date +%Y%m%d%H%M).sql"
```

Or export a provider-neutral JSONL snapshot (useful when migrating providers):

```bash
docker compose -f docker-compose.yml -f docker-compose.postgres.yml \
  exec master bash scripts/db.sh snapshot-and-migrate
# Snapshot written to: /opt/codex-slack/data/master/snapshots/<UTC timestamp>/
# Copy it out of the master_data volume with docker cp or a bind-mount.
```

#### Attachments

Attachment files live in the `master_data` Docker volume under `attachments/`. Back them up separately:

```bash
docker run --rm \
  -v codex-slack_master_data:/data:ro \
  -v $(pwd)/backup:/backup \
  alpine tar czf /backup/master_data-$(date +%Y%m%d).tar.gz /data/attachments
```

#### Claude session state

```bash
docker run --rm \
  -v codex-claude-<workspace_id>:/data:ro \
  -v $(pwd)/backup:/backup \
  alpine tar czf /backup/claude-sessions-<workspace_id>.tar.gz /data
```

### Upgrading from SQLite (v4.x and earlier)

If you are upgrading from a release that used SQLite as the default storage, master will refuse to start and print a migration message. See [`docs/guides/runbooks/migrate-sqlite-to-postgres.md`](../guides/runbooks/migrate-sqlite-to-postgres.md) for the full procedure. For SRE-managed staging/prod deploys, see `.sre/operations/deploy.md` § "Staging cut-over: SQLite to bundled Postgres".

---

## Day-to-Day Operations

### Creating a workspace

1. Open `http://master-host:8080`.
2. Click **New Workspace**, enter a name and repository URL.
3. Master clones the repo into the agent container and registers the workspace in the database.
4. Two default agents are created automatically: `claude` (claude-code adapter) and `codex` (codex adapter).

### Archiving (soft-deleting) a workspace

Use the **Archive** button in the workspace detail view. This:
- Sets `archived_at` in the `workspaces` table
- Cascades `archived_at` to all active topics in the workspace
- Stops and removes the agent container

Archived workspaces and their topics are viewable as read-only via `/archived` in the UI.

### Managing agent configurations

#### Workspace agents (legacy)

Add or remove named agents per workspace via the **Agents** section in the workspace detail view. Valid adapters: `claude-code`, `codex`. The `subagent` field (optional) injects `--agent <subagent>` into the claude-code CLI invocation.

#### Staffs (current system)

Staffs are named invocation profiles that cascade across global → workspace → topic scope. They support three adapters: `claude-code`, `codex`, and `mr-deed`. Manage them via **Settings** (global) or the **Staffs** section in the workspace or topic view.

For the `mr-deed` adapter, additional fields are required:

| Field | Purpose |
|---|---|
| **Adapter** | Set to `mr-deed` |
| **Sub-agent** | mr-deed config name; blank → `default` |
| **mr-deed Config** (YAML textarea) | Optional inline YAML config block (must be a YAML mapping). Overrides the named config entirely. May contain sensitive values — see the API reference security note. |
| **Model** | litellm model ID (e.g. `anthropic/claude-sonnet-4-5`, `openai/gpt-4o`). Required unless set in the config. |
| **System Prompt** | Text appended to the config's system template for new sessions. |

**Credentials for mr-deed:** provider API keys must be set as workspace config variables (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `OPENROUTER_API_KEY`). Codex `auth.json` and Claude subscription logins do not work — mr-deed uses litellm and requires a real API key.

**mr-deed session files** accumulate at `/home/appuser/.mr-deed/sessions/` on the `codex-mrdeed-{workspace_id}` volume. To reset a session (so the next turn starts fresh), identify the trajectory file by its session UUID and delete it:

```bash
docker exec codex-agent-<workspace_id> rm /home/appuser/.mr-deed/sessions/<session_id>.traj.json
```

### Monitoring

| What | Where |
|------|-------|
| Master logs | `docker logs codex-slack-master` |
| Agent logs | `docker logs codex-agent-{workspace_id}` |
| Health check | `curl http://master-host:8080/health` |
| DB schema | `curl http://master-host:8080/schema` |

### Version display

`GET /health` returns `{"status": "ok", "version": "<build-version>"}`. The `version` field is the value of the `APP_VERSION` environment variable baked into the image at CI build time.

**Production shows the RC string, not the release string.** The `promote-release.yml` workflow promotes a build to production by retagging the RC image (e.g. `:v4.0-rc3` → `:v4.0`) without rebuilding. Because the image is not rebuilt, its `APP_VERSION` env var still contains the RC string that was baked in at RC build time. A production container reporting `version: "v4.0-rc3"` is correct and expected — it is the build that passed UAT and was promoted. This is not a deployment error.

Startup logs follow the same convention: the first field of every `master.startup`, `agent.startup`, and `cd.daemon_start` log line is `version=<build-version>`.

To confirm the running build:

```bash
curl http://master-host:8080/health
# {"status":"ok","version":"v4.0-rc3"}
```

Local and non-tagged CI builds report `version: "dev"`, which is an unambiguous signal that the image was not produced by a tagged RC build.

## Data Backup

See the Database section above for backup procedures. The complete summary:

- **Postgres (default):** `pg_dump` via `docker compose exec postgres pg_dump ...`
- **SQLite (opt-in):** copy `master_data.db` out of the `master_data` volume
- **Attachments:** tar the `attachments/` subdirectory of the `master_data` volume
- **Claude session state:** tar each `codex-claude-{workspace_id}` volume

mr-deed session trajectories live in the named volume `codex-mrdeed-{workspace_id}`. Back them up the same way:

```bash
docker run --rm \
  -v codex-mrdeed-<workspace_id>:/data:ro \
  -v "$PWD/backup":/backup \
  alpine tar czf /backup/mr-deed-sessions-<workspace_id>.tar.gz /data
```

To move the named volumes (attachments, agent session state, workspace clones) to a new Docker host via offline tar export/import, see [`docs/guides/runbooks/migrate-docker-host.md`](../guides/runbooks/migrate-docker-host.md).

## Related References

- [`docs/references/config.md`](../references/config.md) — full configuration key reference
- [`docs/references/api.md`](../references/api.md) — REST API, WebSocket, MQTT reference
- [`docs/guides/runbooks/master-agent.md`](../guides/runbooks/master-agent.md) — operational runbook for production operation
- [`docs/sre.md`](../sre.md) — SRE reference: deploy recipes, compose files, env vars, runbooks
- `docs/releases/` — release-specific changes and migration notes
