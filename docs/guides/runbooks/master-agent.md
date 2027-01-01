# Master-Agent Runbook (v3)

## Scope

Operational guide for the v3 codex-slack stack:
- `master` container: FastAPI app, REST API, Vue 3 SPA, WebSocket hub, MQTT client
- `mosquitto` container: MQTT broker
- Agent containers: one per workspace, runs `src/agent/mqtt_loop.py`

See [`docs/test-plans/v3-core-uat.md`](../../test-plans/v3-core-uat.md) for user acceptance test cases.

## Prerequisites

- Docker (or Podman) with Compose on the host.
- For rootless Podman: mount `/run/user/<uid>/podman/podman.sock` and set `CONTAINER_RUNTIME=podman`.
- `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN` for Claude Code agents.
- `GH_TOKEN` for private repository access (passed from master into agent containers).
- Optional (SSH auth, recommended): `MASTER_SSH_KEY_DIR` + `COMPOSE_PROFILES=ssh-agent` — host directory of passphrase-less private keys; the `ssh-agent` compose profile starts a sidecar that loads them automatically. Keys survive master restarts and host reboots with no manual `ssh-add`. Layer `docker-compose.ssh-agent.yml` and set `MASTER_SSH_AGENT_VOLUME` to match.
- Optional (SSH auth, **deprecated**): `MASTER_SSH_AUTH_SOCK_PATH` — legacy host path to an SSH agent socket. Scheduled for removal one minor release after PR #289 merges. Migrate to the `ssh-agent` profile instead.
- Optional: `MASTER_SSH_KNOWN_HOSTS_PATH` — host path to `known_hosts`; if omitted, SSH defaults to `StrictHostKeyChecking=no`.
- Docker/Podman socket accessible to master so it can spawn and stop agent containers.

## Starting the Stack

```bash
# Standard Docker Compose (includes bundled Postgres)
export ANTHROPIC_API_KEY="sk-ant-..."
export GH_TOKEN="ghp_..."
export MASTER_GIT_USER_NAME="Your Name"
export MASTER_GIT_USER_EMAIL="you@example.com"
export CONTAINER_SOCKET_PATH="/var/run/docker.sock"  # or podman socket path
export COMPOSE_PROFILES="db-bundled"
export POSTGRES_PASSWORD="$(openssl rand -hex 24)"  # persist this in .env

docker compose -f docker-compose.yml -f docker-compose.postgres.yml up -d
docker compose -f docker-compose.yml -f docker-compose.postgres.yml logs -f
```

For rootless Podman, add:
```bash
export CONTAINER_RUNTIME=podman
export CONTAINER_SOCKET_PATH="/run/user/$(id -u)/podman/podman.sock"
export DOCKER_GID="$(stat -c '%g' /var/run/docker.sock 2>/dev/null || echo 999)"
```

## Master Startup Verification

Check that startup logs contain:
- `master.startup mqtt=mosquitto:1883 ...`
- `startup_db: database is up-to-date` (or `startup_db: empty database — upgrading to head` on first start)
- `master.mqtt_loop_start host=mosquitto port=1883`
- No `docker connection refused` or socket permission errors

If all workspaces with a registered `container_name` are respawned on startup, you will see `master.respawned container=codex-agent-<id>` for each.

## Workspace Lifecycle (via UI)

1. **Create workspace** — UI form: name + repo URL. Master spawns agent container `codex-agent-{workspace_id}`.
2. **Use topics** — create topics, send messages, receive agent responses in real-time via WebSocket.
3. **Archive workspace** — Archive button in UI. Soft-deletes the workspace and all its active topics, stops the agent container.

Agent container naming:
```
codex-agent-{workspace_id}
```

Claude session volume naming:
```
codex-claude-{workspace_id}  →  /home/appuser/.claude  (inside agent container)
```

## Agent Container Management

Inspect a running agent:
```bash
docker logs codex-agent-<workspace_id>
docker inspect codex-agent-<workspace_id>
```

Check agent status file:
```bash
docker exec codex-agent-<workspace_id> cat /tmp/master-agent/status.json
```

Stop an agent manually (e.g. for debugging):
```bash
docker stop codex-agent-<workspace_id>
docker rm codex-agent-<workspace_id>
```

Master will respawn the container on next startup if the workspace is not archived.

## Failure Recovery

### Agent container not starting

1. Check `docker logs codex-agent-<workspace_id>` for stage failure.
2. Common stage failures:
   - `preflight`: missing auth — ensure `GH_TOKEN` or SSH socket is set.
   - `repo_sync`: `AGENT_REPO_URL` is invalid or unauthenticated.
   - `workspace_prepare`: filesystem permission error.
3. Fix the env/auth and archive+recreate the workspace if needed (or manually remove the container and restart master to trigger respawn).

### Agent exits with SSH agent socket error

Agents check the socket at `/run/ssh-agent/agent.sock` during `stage_preflight` and fall back to `GH_TOKEN` when it is absent or unreachable.

**Sidecar mode (recommended):** if the `ssh-agent` compose profile is active, the socket is owned by the sidecar container. Diagnose in this order:

1. Confirm the profile is active: `COMPOSE_PROFILES` must include `ssh-agent` and `docker-compose.ssh-agent.yml` must be layered.
2. Check the key directory is non-empty: `ls $MASTER_SSH_KEY_DIR` — the sidecar skips `*.pub`, `known_hosts`, `config`, and `authorized_keys` files.
3. Tail sidecar logs: `docker compose logs ssh-agent` — look for `loaded <key>` or `FAILED to load`.
4. Health check: `docker compose exec ssh-agent ssh-add -l` — exit 0 (keys loaded) or 1 (agent up, no keys) is healthy; exit 2 means the agent socket is not reachable.

If the sidecar is healthy but agents still fail preflight, the socket volume may need a moment after sidecar restart; agents retry up to 5 × 1 s automatically before failing.

**Legacy mode (deprecated):** if `MASTER_SSH_AUTH_SOCK_PATH` is set without the `ssh-agent` profile, the host SSH agent socket is bind-mounted. When the host agent restarts (new inode), the mount goes stale. The old workaround:
```bash
export MASTER_SSH_AUTH_SOCK_PATH="$SSH_AUTH_SOCK"
docker compose restart master
```
does not work on headless hosts and is not a permanent fix. Migrate to the `ssh-agent` compose profile to eliminate this failure mode entirely.

**Migrating existing deployments — two layers of stale state:**

1. *Agent containers* freeze their environment at creation, and master skips
   respawning agents that already exist (`respawn_skip reason=already_running`).
   After switching SSH modes, force-recreate them:
   `docker rm -f codex-agent-<workspace-id>` — master respawns on next use.
2. *Resumed tool sessions* inside an agent keep the environment captured when
   the session was first created (the CLI's shell state lives on the persistent
   per-workspace volume, so it survives container recreation). Symptom: PID 1
   and `docker exec` show the correct `SSH_AUTH_SOCK` while the session's shell
   tool still sees the old one. Start a fresh session for the workspace; old
   sessions can work around it by passing `SSH_AUTH_SOCK=/run/ssh-agent/agent.sock`
   explicitly per command until rotated.
3. *Workspace repos* may carry their own override from the legacy era: an
   `"env": {"SSH_AUTH_SOCK": ...}` block in the repo's `.claude/settings.json`
   (or a `.envrc`) re-pins every session in every topic of that workspace,
   even in a fresh container. Sweep and remove:
   `grep -rn "ssh-agent.sock" <repo>/.claude/ <repo>/.envrc` — the container
   env now provides the correct socket path natively.

### Claude session expired

The agent auto-retries without `--resume` when it receives `No conversation found with session ID`. No manual action needed; the new session ID is stored automatically.

### MQTT broker connectivity

If agents are not receiving prompts:
```bash
docker logs codex-slack-mosquitto
docker exec codex-slack-master python -c "
import paho.mqtt.client as mqtt
c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
c.connect('mosquitto', 1883, 5)
print('MQTT OK')
"
```

### Database recovery

The default database is Postgres (since v5.0), stored in the `postgres_data` volume. To inspect:

```bash
# Postgres (default)
docker compose -f docker-compose.yml -f docker-compose.postgres.yml \
  exec postgres psql -U master -d master -c '\dt'

# SQLite (if opted in via DATABASE_URL)
# The master_data volume is mounted at /data; master_data.db sits at the root.
docker run --rm \
  -v codex-slack_master_data:/data:ro \
  python:3.11-slim \
  python -c "import sqlite3; print(sqlite3.connect('file:/data/master_data.db?mode=ro', uri=True).execute(\"select name from sqlite_master where type='table'\").fetchall())"
```

If master exits at startup with `ERROR: DB schema is behind code`, run:
```bash
docker compose -f docker-compose.yml -f docker-compose.postgres.yml \
  exec master bash scripts/db.sh migrate
```

## Operational Notes

- Data source of truth: Postgres `postgres_data` volume (or `master_data.db` for SQLite opt-in installs). See [`docs/manuals/ops-manual.md`](../../manuals/ops-manual.md) § Database for backup procedures.
- Removing a workspace volume `codex-claude-{workspace_id}` deletes Claude session history; do this only after archiving the workspace.
- MQTT broker runs on the `internal` Docker network; it is not exposed on the host.
- The WebSocket endpoint is `/ws/{topic_id}` (no `/api/` prefix).
- All REST API endpoints are under `/api/`.
