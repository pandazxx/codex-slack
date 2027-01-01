# Container Runtime Guide

Operational reference for the v3 container runtime: image roles, mounts, sockets, auth forwarding, and Podman specifics. The canonical runtime contract for master-managed agent containers lives in [`docs/design/agent-container-runtime-design.md`](../design/agent-container-runtime-design.md).

## Image roles

| Image | Purpose |
|---|---|
| `Dockerfile` (stage `prod`) | Master image. FastAPI app + Vue 3 SPA build + `podman` / `gh` / `jq` / `make` for orchestration. |
| `Dockerfile` (stage `dev`) | Dev image, built from `prod`. Used by `docker-compose.dev.yml` via `just dev-up`. |
| `Dockerfile` (stage `test`) | Test runner image. Used by CI via `docker-compose.ci.yml` and `just test`. |
| `Dockerfile.agent-minimal` | Lean agent base image. Python 3.11, `claude` CLI, `codex` CLI, `git`, `openssh-client`, agent entrypoint. Published to GHCR for project-specific extension. |

The minimal agent image intentionally omits master-only tooling (`podman`, `gh`, `jq`, `make`).

## Required mounts

The standard `docker-compose.yml` mounts:

- `master_data` named volume → `/opt/codex-slack/data/master` — SQLite database, attachments.
- `${CONTAINER_SOCKET_PATH}` → container socket inside master so it can spawn agents.
- `mosquitto_data` named volume → mosquitto persistence.

Per-workspace agent containers add:

- `codex-claude-{workspace_id}` named volume → `/home/appuser/.claude` — Claude session state, persistent across restarts.

Auth and config flow into agents through environment variables, not host file mounts:

- `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN` for Claude.
- `GH_TOKEN` for GitHub HTTPS clone/push.
- `MASTER_SSH_KEY_DIR` + `ssh-agent` compose profile for SSH-based Git auth — a sidecar loads the keys; the socket is shared to master and agents via a named volume (see SSH agent sidecar section below). `MASTER_SSH_AUTH_SOCK_PATH` is the legacy single-socket path; deprecated.

## Configuration env vars (most common)

| Var | Default | Purpose |
|---|---|---|
| `CONTAINER_RUNTIME` | `docker` | Set to `podman` for rootless Podman. |
| `CONTAINER_SOCKET_PATH` | `/var/run/docker.sock` | Host path master mounts to talk to the engine. |
| `MASTER_AGENT_BASE_IMAGE` | `codex-slack-master:latest` | Image used to spawn new agent containers. |
| `MQTT_HOST` | `mosquitto` | Service name on the compose network. |
| `MASTER_GIT_USER_NAME`, `MASTER_GIT_USER_EMAIL` | – | Git author identity used inside agent containers. |
| `MASTER_DRY_RUN` | `false` | Skip container spawning; useful for tests. |
| `DOCKER_GID` | `999` | Numeric GID of the socket owner; required when running as non-root and the socket is owned by a group other than the container's. |

See [`docs/references/config.md`](../references/config.md) for the complete list.

## Starting the stack

The standard entry point is `just dev-up` (see `docs/sre.md`). Direct `docker compose` calls are for diagnostic use only.

```bash
# Direct compose (diagnostic — use just dev-up in normal ops)
docker compose -f docker-compose.yml -f docker-compose.dev.yml up --build -d
docker compose logs -f master
```

For Podman rootless:

```bash
export CONTAINER_RUNTIME=podman
export CONTAINER_SOCKET_PATH=/run/user/$(id -u)/podman/podman.sock
export DOCKER_GID="$(stat -c '%g' "$CONTAINER_SOCKET_PATH")"
podman compose -f docker-compose.yml -f docker-compose.dev.yml up --build -d
```

## SSH agent sidecar (no private key inside the image)

The recommended approach is the in-stack ssh-agent sidecar. Drop a passphrase-less private key into a host directory; the sidecar loads it automatically on start and reload, so SSH auth survives master restarts, sidecar restarts, and host reboots with no manual `ssh-add`.

Host setup:

```bash
# Create a key directory and place a passphrase-less deploy key there
mkdir -p /etc/codex-slack/ssh-keys
cp ~/.ssh/id_ed25519 /etc/codex-slack/ssh-keys/
# Confirm it has no passphrase (must exit 0)
ssh-keygen -y -P "" -f /etc/codex-slack/ssh-keys/id_ed25519 >/dev/null && echo "passphrase-less OK"
```

Add to `.env`:

```bash
MASTER_SSH_KEY_DIR=/etc/codex-slack/ssh-keys
MASTER_SSH_AGENT_VOLUME=codex-slack-ssh-agent   # or ${BRANCH_SLUG}-ssh-agent for dev branch stacks
COMPOSE_PROFILES=db-bundled,ssh-agent            # add ssh-agent to whatever profiles are already set
```

Bring up the stack with the sidecar overlay:

```bash
docker compose \
  -f docker-compose.yml \
  -f docker-compose.dev.yml \
  -f docker-compose.postgres.yml \
  -f docker-compose.ssh-agent.yml \
  up --build -d
```

Verify from inside the master container:

```bash
docker compose logs ssh-agent            # look for "loaded id_ed25519"
docker compose exec ssh-agent ssh-add -l # list loaded identities; exit 1 means agent up, no keys
docker compose exec master ssh -T git@github.com
```

Notes:

- Keys must be passphrase-less. `ssh-askpass` and passphrase-protected keys are not supported.
- `known_hosts`, `config`, `authorized_keys`, and `*.pub` files in `MASTER_SSH_KEY_DIR` are automatically skipped, so you can point the directory at a `~/.ssh/`-shaped layout.
- `MASTER_SSH_KNOWN_HOSTS_PATH` controls the separate known_hosts bind; if unset, SSH defaults to `StrictHostKeyChecking=no`. Create a known_hosts file with `ssh-keyscan github.com >> /etc/codex-slack/known_hosts` and set `MASTER_SSH_KNOWN_HOSTS_PATH=/etc/codex-slack/known_hosts`.
- The socket path inside every container is `/run/ssh-agent/agent.sock`. The directory `/run/ssh-agent/` is a named volume mount; sidecar restarts recreate the socket file inside a stable directory inode.
- For dev branch stacks using `just dev-up`, set `MASTER_SSH_KEY_DIR` and the justfile picks up the sidecar overlay automatically.

### Legacy mode (deprecated)

The old workflow — running `eval "$(ssh-agent -s)"`, `ssh-add`, and exporting `MASTER_SSH_AUTH_SOCK_PATH` — is still supported through `docker-compose.ssh-agent-legacy.yml` but is deprecated. It is subject to stale-inode failures whenever the host agent restarts (a bind-mounted socket file pins the inode; a restarted agent creates a new inode at the same path and the mount goes stale), and it cannot recover automatically on headless hosts. Scheduled for removal one minor release after PR #289 merges.

## Codex auth caching (when using the codex adapter)

If you use the `codex` adapter, the master mounts `~/.codex/auth.json` (host) into each agent at `/run/secrets/codex_auth.json:ro`. The agent entrypoint copies it into a writable `CODEX_HOME` (defaults to `/workspace/home/.codex`) so token-refresh writes do not propagate back to the host. Refresh on the host with `codex login` and restart agents to pick up new tokens.

## Sandbox bypass

Agent containers run Codex with `--dangerously-bypass-approvals-and-sandbox`, configured by:

- `CODEX_COMMAND_TEMPLATE=codex exec --dangerously-bypass-approvals-and-sandbox resume {session_id} -`
- `CODEX_COMMAND_TEMPLATE_NO_SESSION=codex exec --dangerously-bypass-approvals-and-sandbox -`

Use this only in trusted environments. The agent runs your repository's code with whatever credentials the master forwards.

Podman quirk: keep `{session_id}` as a literal in compose values; some Podman/compose versions misparse `${VAR:-...{session_id}...}` interpolation forms.

## Useful in-container checks

```bash
# Master state
docker logs codex-slack-master
docker exec codex-slack-master cat /opt/codex-slack/data/master/master_data.db | sqlite3 - .tables

# Agent state for a workspace
docker logs codex-agent-<workspace_id>
docker exec codex-agent-<workspace_id> cat /tmp/master-agent/status.json
docker exec codex-agent-<workspace_id> sh -lc 'ls -la /home/appuser/.claude'
```

For master/agent operational procedures, see [`docs/guides/runbooks/master-agent.md`](runbooks/master-agent.md). For project-specific image extension, see [`docs/guides/project-agent-image.md`](project-agent-image.md).
