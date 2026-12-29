# Configuration Reference

This page summarizes the configuration keys read by each runtime component.

## Master Service

The master service (`src/master/`) reads these environment variables on startup.

| Key | Required | Default | Purpose |
|-----|----------|---------|---------|
| `MASTER_DATA_DIR` | No | `/opt/codex-slack/data/master` | Host-visible directory for attachments and DB snapshots. No longer the DB location by default (Postgres is the default since v5.0). When `DATABASE_URL` is pointed at a SQLite file, that file conventionally lives here. |
| `MASTER_DRY_RUN` | No | `false` | Disable side-effecting runtime actions (container spawn/stop) |
| `MASTER_PORT` | No | `8080` | HTTP port the master FastAPI app listens on |
| `MASTER_AGENT_BASE_IMAGE` | No | `codex-slack-master:latest` | Container image used when spawning agent containers |
| `MASTER_AGENT_NETWORK` | No | `codex-slack_internal` | Docker/Podman network that agent containers are attached to |
| `MASTER_AGENT_MEM_LIMIT` | No | `1g` | Memory limit (Docker `mem_limit`, e.g. `512m`, `2g`) applied to each agent container master spawns. Empty string disables the limit. Forwarded from the host shell / `.env` by `docker-compose.yml`, so it can be set for `just deploy` and `just dev-up`. Only takes effect for agent containers created after master restarts (new workspace, agent restart, or respawn of a missing container); already-running or idle-stopped agents keep the limit they were created with. |
| `MQTT_HOST` | No | `mosquitto` | Hostname of the MQTT broker |
| `MQTT_PORT` | No | `1883` | Port of the MQTT broker |
| `CONTAINER_RUNTIME` | No | `podman` | Container runtime to use: `podman` or `docker` |
| `MASTER_GIT_USER_NAME` | No | unset | Git author name forwarded to agent containers |
| `MASTER_GIT_USER_EMAIL` | No | unset | Git author email forwarded to agent containers |
| `CLAUDE_CODE_OAUTH_TOKEN` | No | unset | Claude Code OAuth token forwarded to agent containers |
| `ANTHROPIC_API_KEY` | No | unset | Anthropic API key forwarded to agent containers |
| `OPENAI_API_KEY` | No | unset | OpenAI API key forwarded to agent containers |
| `GH_TOKEN` | No | unset | GitHub token forwarded to agent containers for repo access |
| `MASTER_CODEX_AUTH_JSON_PATH` | No | unset | Host path to the shared Codex `auth.json` mounted into agents |
| `MASTER_SSH_AUTH_SOCK_PATH` | No | unset | **Deprecated.** Legacy host path to the SSH agent socket. Honoured only when the `ssh-agent` compose profile is off. Subject to stale-inode failures on host ssh-agent restart. Scheduled for removal one minor release after PR #289. Migrate to `MASTER_SSH_KEY_DIR` + the `ssh-agent` profile. |
| `MASTER_SSH_KEY_DIR` | No | unset | Host directory containing passphrase-less private key file(s). Bind-mounted read-only into the `ssh-agent` sidecar at `/run/secrets/ssh-keys/`. Required when `COMPOSE_PROFILES` contains `ssh-agent`. Files named `*.pub`, `known_hosts`, `config`, or `authorized_keys` are skipped automatically. |
| `MASTER_SSH_AGENT_VOLUME` | No | `codex-slack-ssh-agent` (singleton) / `${BRANCH_SLUG}-ssh-agent` (dev) | Named Docker volume that carries the ssh-agent socket directory (`/run/ssh-agent/`). Must be set explicitly when the `ssh-agent` profile is active so master can pass the volume name to sibling agent containers via the Docker SDK. |
| `MASTER_SSH_KNOWN_HOSTS_PATH` | No | unset | Host path to `known_hosts` mounted into agent containers |
| `MASTER_PUBLIC_URL` | No | unset | Externally reachable base URL of the web UI (e.g. `https://codex.example.com`). Used to build deep links in notifications. If unset, notifications omit the URL. |
| `MASTER_NOTIFY_DISCORD_WEBHOOK_URL` | No | unset | Discord incoming-webhook URL for agent-reply notifications. Leave unset to disable Discord globally. |
| `MASTER_NOTIFY_TELEGRAM_BOT_TOKEN` | No | unset | Telegram bot token. Required together with `MASTER_NOTIFY_TELEGRAM_CHAT_ID`. |
| `MASTER_NOTIFY_TELEGRAM_CHAT_ID` | No | unset | Telegram chat or channel ID (numeric or `@channelusername`). Required together with `MASTER_NOTIFY_TELEGRAM_BOT_TOKEN`. |
| `MASTER_NOTIFY_PREVIEW_CHARS` | No | `200` | Max characters of the agent reply included as a preview in notifications. Set to `0` to omit the preview entirely. |

### System variables (sensitive and shared config)

System variables are stored in the `config` table with `scope_type='global'` and are exposed via `GET /api/config/system-variables`. They are set through the web UI System Settings panel and forwarded as environment variables into agent containers. Sensitive variables are masked in the UI.

| Key | Sensitive | Purpose |
|-----|-----------|---------|
| `GH_TOKEN` | Yes | GitHub token for repo access inside agent containers |
| `ANTHROPIC_API_KEY` | Yes | Anthropic API key for Claude authentication |
| `CLAUDE_CODE_OAUTH_TOKEN` | Yes | Claude Code OAuth token for Claude authentication |
| `OPENAI_API_KEY` | Yes | OpenAI API key forwarded to agent containers |
| `CODEX_AUTH_JSON` | Yes | JSON content written to `~/.codex/auth.json` (mode 600) by the agent worker on startup. Use this to configure Codex authentication without mounting a host file. |
| `OPENROUTER_API_KEY` | Yes | OpenRouter API key forwarded to agent containers; read by litellm for mr-deed staffs that target OpenRouter models. |
| `MASTER_PUBLIC_URL` | No | Externally reachable base URL; used to build deep links in notifications |
| `NOTIFY_DISCORD_WEBHOOK_URL` | Yes | Discord incoming-webhook URL for agent-reply notifications |
| `NOTIFY_TELEGRAM_BOT_TOKEN` | Yes | Telegram bot token |
| `NOTIFY_TELEGRAM_CHAT_ID` | No | Telegram chat or channel ID |
| `NOTIFY_PREVIEW_CHARS` | No | Max characters of the agent reply included in notification previews |

### System settings (runtime config table)

System settings are stored in the `config` table with `scope_type='global'` and are managed via `GET/PATCH /api/config/system-settings`. They are not environment variables.

| Key | Default | Purpose |
|-----|---------|---------|
| `system.timezone` | OS local TZ via `tzlocal.get_localzone()` | IANA timezone string used to interpret cron expressions in `topic_scheduler` event actions and to display scheduled times in the UI. All datetimes are stored as UTC; this setting only affects cron evaluation and display. Set via the system settings page in the web UI or via the API. Validated with `zoneinfo.ZoneInfo(value)` at write time — invalid values are rejected with 422. |

### Workspace config keys (notification overrides)

Per-workspace notification settings are stored in the `config` table and can be
managed via the workspace Env Vars panel in the web UI. Workspace rows override
the global env-var defaults above; an empty or absent value falls back to the
global default.

| Key | Effect |
|-----|--------|
| `NOTIFY_DISCORD_WEBHOOK_URL` | Override or set Discord destination for this workspace. |
| `NOTIFY_TELEGRAM_BOT_TOKEN` | Workspace-specific Telegram bot token. |
| `NOTIFY_TELEGRAM_CHAT_ID` | Workspace-specific Telegram chat or channel ID. |
| `NOTIFY_PREVIEW_CHARS` | Workspace-specific preview length (characters). |
| `NOTIFY_DISABLED` | If truthy (`1`, `true`, `yes`, `on`), skip all notifications for this workspace regardless of global config. |

### Database

The database provider and connection are configured through the following env vars. Postgres is the default since v5.0.

| Key | Required | Default | Purpose |
|-----|----------|---------|---------|
| `DATABASE_URL` | No¹ | (built from `POSTGRES_PASSWORD`) | SQLAlchemy URL. Supported schemes: `postgresql+psycopg` (default), `sqlite+pysqlite`. Setting this to a SQLite path opts out of Postgres entirely. A `mysql+pymysql` URL causes master to exit 1 (MySQL support is deferred). When set, it is used as-is and overrides all other DB config. |
| `POSTGRES_PASSWORD` | Yes¹ | — | Password for the bundled Postgres service. When `DATABASE_URL` is unset, master builds the connection URL as `postgresql+psycopg://master:<pw>@postgres:5432/master`. Master refuses to start if neither `DATABASE_URL` nor `POSTGRES_PASSWORD` is set. Use a hex value (e.g. `openssl rand -hex 24`): it is spliced into the URL unescaped. |
| `POSTGRES_HOST` | No | `postgres` | Hostname used when building the bundled Postgres URL. |
| `POSTGRES_PORT` | No | `5432` | Port used when building the bundled Postgres URL. |
| `POSTGRES_USER` | No | `master` | Username used when building the bundled Postgres URL. |
| `POSTGRES_DB` | No | `master` | Database name used when building the bundled Postgres URL. |
| `DB_POOL_SIZE` | No | `5` | SQLAlchemy `pool_size`. Ignored for SQLite (uses `StaticPool` for `:memory:` or `NullPool` for file-based). |
| `DB_POOL_MAX_OVERFLOW` | No | `10` | SQLAlchemy `max_overflow`. Ignored for SQLite. |
| `DB_ECHO_SQL` | No | `false` | Log every SQL statement to stdout. Accepts `1`, `true`, or `yes`. Off in production; dev-only debugging aid. |
| `COMPOSE_PROFILES` | No | — | Docker Compose variable. Comma-separated list of active profiles. `db-bundled` starts the bundled `postgres:17-alpine` service. `ssh-agent` starts the ssh-agent sidecar (requires `MASTER_SSH_KEY_DIR` and `MASTER_SSH_AGENT_VOLUME`, layers `docker-compose.ssh-agent.yml`). Leave `db-bundled` unset when using a managed external database. |

¹ Exactly one of `DATABASE_URL` or `POSTGRES_PASSWORD` must be set (or both, when `DATABASE_URL` is an explicit Postgres URL and `POSTGRES_PASSWORD` is also needed by the compose service).

**URL-building resolution order** (in `resolve_db_url()`):
1. `DATABASE_URL` — used as-is when non-empty.
2. Bundled URL built from `POSTGRES_HOST` / `POSTGRES_PORT` / `POSTGRES_USER` / `POSTGRES_DB` / `POSTGRES_PASSWORD`.
3. `alembic_ini_fallback` — Alembic offline mode only; never used at runtime.

**Startup behaviour** (in `startup_db()`):
- `mysql` scheme in `DATABASE_URL` → exits 1 with: `ERROR: MySQL support is deferred; see docs/decisions/0020-mysql-support-details.md`
- Empty DB → auto-runs `alembic upgrade head`.
- Up-to-date DB → proceeds.
- DB behind code → exits 1 with: `ERROR: DB schema is behind code (DB=<rev>, code=<head>). Run \`scripts/db.sh migrate\` before restarting master, or use \`scripts/db.sh snapshot-and-migrate\` to snapshot first.`
- DB ahead of code → exits 1 pointing at a likely accidental downgrade.
- Pre-baseline SQLite (no `alembic_version` table, `workspaces` exists) → applies pre-baseline fixups, stamps at baseline, proceeds.

Tables: `workspaces`, `staffs`, `staff_sessions`, `config`, `topics`, `sessions`, `messages`, `attachments`, `chunks`, `event_actions`, `notes`, `tasks`, `staged_dispatches`.

Soft-delete columns: `workspaces.archived_at TEXT` and `topics.archived_at TEXT`. Active records have `archived_at IS NULL`.

### Test-only database variables

These are set by the test runner (`.sre/test-db.sh` / `just test`) and are not read by the master application at runtime.

| Key | Purpose |
|-----|---------|
| `TEST_DATABASE_URL` | Primary database URL for the full test suite when running against Postgres. |
| `TEST_POSTGRES_URL` | Secondary Postgres URL used by cross-dialect tests that drop and recreate tables. Points at `master_xdialect` DB. |
| `TEST_MYSQL_URL` | Secondary MySQL URL. Experimental; the MySQL CI job is disabled (`if: false`). Set this only when running the MySQL leg manually (`just test "" mysql`). Not used in CI. |

## Agent Worker

Each agent container (`src/agent/`) reads these environment variables.

| Key | Required | Default | Purpose |
|-----|----------|---------|---------|
| `WORKSPACE_ID` | Yes | empty | The workspace UUID — used to subscribe to the correct MQTT topic namespace |
| `MQTT_HOST` | No | `localhost` | MQTT broker hostname |
| `MQTT_PORT` | No | `1883` | MQTT broker port |
| `CODEX_WORKSPACE_PATH` | No | `/workspace` | Root path inside the agent container for the repo clone and worktrees |
| `AGENT_REPO_URL` | No | empty | Repository to clone on startup |
| `AGENT_REPO_REF` | No | `main` | Branch/ref to check out |
| `AGENT_REPO_DIR` | No | `repo` | Subdirectory name under `CODEX_WORKSPACE_PATH` for the primary clone |
| `AGENT_STATUS_FILE` | No | `/tmp/master-agent/status.json` | File path where the worker writes its stage/status for inspection |
| `CODEX_HOME` | No | `/home/appuser/.codex` | Writable directory for Codex state |
| `AGENT_READY_POLL_SECONDS` | No | `5` | Polling interval used only if `WORKSPACE_ID` is absent (fallback idle loop) |
| `AGENT_GIT_USER_NAME` | No | empty | Git author name written into the cloned repo's local config |
| `AGENT_GIT_USER_EMAIL` | No | empty | Git author email written into the cloned repo's local config |
| `SSH_AUTH_SOCK` | No | empty | Path to the SSH agent socket inside the container. Canonical value when the `ssh-agent` compose profile is active: `/run/ssh-agent/agent.sock`. Set automatically by the compose overlay and by master when spawning sibling agents. |
| `GH_TOKEN` / `GITHUB_TOKEN` | No | empty | GitHub token for repo access (satisfies preflight auth check) |
| `GH_TOKEN_FILE` | No | empty | Absolute path to a file containing the GitHub token |
| `CLAUDE_CODE_OAUTH_TOKEN` | No | unset | Passed through from master for Claude authentication |
| `ANTHROPIC_API_KEY` | No | unset | Passed through from master for Claude authentication |

### Volumes — persistent agent state

Each agent container mounts two named Docker/Podman volumes:

| Volume name | Mount point | Purpose |
|-------------|-------------|---------|
| `codex-claude-{workspace_id}` | `/home/appuser/.claude` | Claude session state; ensures `claude` session IDs persist across container restarts |
| `codex-codex-{workspace_id}` | `/home/appuser/.codex` | Codex config and auth; `CODEX_AUTH_JSON` is written here as `auth.json` on startup |
| `codex-mrdeed-{workspace_id}` | `/home/appuser/.mr-deed` | mr-deed session trajectories (`sessions/<session_id>.traj.json`) |

All volumes are created automatically on first `docker run` / `podman run`.

**mr-deed environment variables:** set these as custom config variables (global or workspace). Like every config variable, they reach the agent container's environment on its next start.

| Variable | Read by | Effect |
|---|---|---|
| `OLLAMA_API_BASE` | litellm | Ollama endpoint for `ollama_chat/<model>` staffs, e.g. `http://192.168.1.20:11434`. Default `http://localhost:11434` (the agent container itself). |
| `MRDEED_COST_TRACKING` | mr-deed | `ignore_errors` lets models without a litellm price (cost $0) run; the default treats a $0 call as an error. The shipped `ollama` config already sets this. |
| `MRDEED_MODEL_RETRY_STOP_AFTER_ATTEMPT` | mr-deed | Max attempts for retryable model errors (default `10`, 4–60 s waits). |
| `MRDEED_MODEL_NAME` | mr-deed | Fallback model id when neither the staff Model nor the config sets one. |

**mr-deed session storage:** trajectory files are written to `/home/appuser/.mr-deed/sessions/` on the `codex-mrdeed-{workspace_id}` volume, so they survive container restarts and re-creation like claude/codex state.

### LLM CLI invocations

The agent selects the runner based on the `adapter` field in the MQTT prompt payload:

**claude-code adapter:**
```
claude --print --verbose --output-format stream-json --dangerously-skip-permissions [--resume <session_id>] <prompt>
```
`--resume` is omitted on the first turn in a topic (no session yet). `--verbose` is required for `stream-json` output to emit the `result` event that carries the new session ID.

Session expiry: if `--resume` fails with `No conversation found with session ID`, the agent automatically retries the same prompt without `--resume`.

**codex adapter:**
```
codex exec --json --dangerously-bypass-approvals-and-sandbox -s danger-full-access --ephemeral -o <tempfile> [-m <model>] <prompt>
```
The final agent response is read from `<tempfile>` after the process exits. Codex sessions are not explicitly resumed via flag; the `CODEX_HOME` directory preserves state.

**mr-deed adapter:**

Runs in-process on the agent-llm thread pool (no subprocess). `mr_deed.agents.default.DefaultAgent` is constructed with a `LocalEnvironment(cwd=<worktree>)` and called via `.run(prompt)` (new session) or `DefaultAgent.from_trajectory(<path>, ...).continue_run(prompt)` (resume). Config is resolved from the dispatch payload's `agent_config` field, then from `/opt/codex-slack/config/mr-deed/<name>.yaml`, then from mr-deed built-ins. `environment.type=local` is forced regardless of what the config specifies.

`LITELLM_MODE=PRODUCTION` is set via `os.environ.setdefault` before mr-deed is imported to prevent litellm from loading `.env` files into `os.environ` at import time.

## CD Daemon

The CD daemon (`src/cd/`) reads these environment variables.

| Key | Required | Default | Purpose |
|-----|----------|---------|---------|
| `CD_IMAGE` | Yes | — | Image repository to track (e.g. `ghcr.io/org/codex-slack-master`) |
| `CD_IMAGE_TAG` | No | `latest` | Tag to watch |
| `CD_CONTAINER_NAME` | No | `codex-slack-master` | Target container name on the host |
| `CD_COMPOSE_FILE` | No | `docker-compose.master-agent.example.yml` | Path inside the daemon container to the compose file |
| `CD_COMPOSE_SERVICE` | No | `codex-slack-master` | Compose service name |
| `CD_COMPOSE_BINARY` | No | `podman-compose` | Compose command |
| `CD_ENV_FILE` | No | unset | Path inside the daemon container to the env file passed to compose |
| `CD_STATE_FILE` | No | `data/cd/state.json` | Path inside the daemon container for persisted daemon state |
| `CD_POLL_INTERVAL_SECONDS` | No | `300` | Registry poll interval in seconds |
| `CD_HEALTH_CHECK_DELAY_SECONDS` | No | `30` | Post-deploy health check delay in seconds |
| `CD_ROLLBACK_ON_FAILURE` | No | `true` | Enable automatic rollback on failed deploy |
| `CD_DRY_RUN` | No | `false` | Disable side effects |
| `CD_NOTIFY_SLACK_WEBHOOK_URL` | No | unset | Slack incoming-webhook URL for deploy/rollback notifications |
| `CD_NOTIFY_DISCORD_WEBHOOK_URL` | No | unset | Discord incoming-webhook URL for deploy/rollback notifications |

## Notes MCP Server

The notes MCP server (`src/notes_mcp/`) is configured in two places: one for Codex sessions and one for Claude interactive sessions.

### Codex — `config/codex-global/config.toml`

```toml
[mcp_servers.notes]
command      = "bash"
args         = ["-c", "cd /opt/codex-slack && exec python -m src.notes_mcp"]
env_vars     = ["WORKSPACE_ID", "MASTER_URL", "TOPIC_ID"]
always_load  = true
instructions = "..."
```

| Field | Purpose |
|-------|---------|
| `command` / `args` | Launches the MCP server as a stdio subprocess. The `cd /opt/codex-slack` prefix ensures `src.notes_mcp` is importable regardless of the cwd set by Codex for the active worktree. |
| `env_vars` | Names of variables to copy from the Codex process environment into the subprocess env before exec. Codex does **not** automatically forward its process env to stdio subprocesses — `env_vars` is the required mechanism. Must include `WORKSPACE_ID`, `MASTER_URL`, and `TOPIC_ID`. |
| `always_load` | When `true`, the tool schemas are loaded into the context window at session start instead of being deferred via Tool Search. Required for memory/context tools that must be available proactively. |
| `instructions` | Natural-language guidance injected alongside the tool schemas. Instructs the agent to call `list_workspace_notes` at session start and to pass `$TOPIC_ID` as the `topic_id` argument to topic tools. |

### Claude interactive sessions — `config/notes-mcp.json` and `config/claude-global/settings.json`

Both files carry an equivalent `mcpServers.notes` block:

```json
{
  "mcpServers": {
    "notes": {
      "type": "stdio",
      "command": "bash",
      "args": ["-c", "cd /opt/codex-slack && WORKSPACE_ID=$WORKSPACE_ID MASTER_URL=$MASTER_URL TOPIC_ID=$TOPIC_ID exec python -m src.notes_mcp"],
      "alwaysLoad": true,
      "instructions": "..."
    }
  }
}
```

Because Claude does not have a `env_vars` equivalent, the bash inline expansion (`WORKSPACE_ID=$WORKSPACE_ID …`) is used to copy each variable into the subprocess env at exec time. The variables are resolved from the shell that launches Claude, so they must be set in the agent container's process environment (which `agent_runner.py` ensures via the standard env-forwarding path).

`config/notes-mcp.json` is passed to claude via `--mcp-config /opt/codex-slack/config/notes-mcp.json` in `src/agent/mqtt_loop.py`. `config/claude-global/settings.json` is the fallback for interactive Claude Code sessions not launched via the agent.

### Runtime environment variables read by the server

The server itself reads these at import time:

| Variable | Default | Purpose |
|----------|---------|---------|
| `MASTER_URL` | `http://master:8080` | Base URL of the master API |
| `WORKSPACE_ID` | `""` | Workspace UUID; used to construct workspace-scoped API paths |

`TOPIC_ID` is **not** read at module level. Topic tools accept `topic_id` as an explicit call-time argument to avoid stale captures (see lessons learned).
