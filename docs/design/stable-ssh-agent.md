# Design: Stable ssh-agent for master and sibling agents

**Status:** final (implemented in PR #289)
**Author:** architect
**Date:** 2026-12-29
**Related ADRs:** ADR-0021 (this), ADR-0001 (Agent provisioning orchestration), ADR-0016 (Singleton tag-based deploys), ADR-0019 (Backend database provider — compose-profile precedent)
**Related issues:** #288

## Context

Master and spawned agent containers push to SSH remotes using an ssh-agent
whose socket is bind-mounted from the Docker host. Two failure modes make
this fragile (#288):

1. The container bind-mount pins the *inode* of the host socket file. When
   the host `ssh-agent` restarts, the recreated socket has a new inode and
   the container holds a dead reference even though the path matches.
2. The host `ssh-agent` is scoped to a user login session. It dies on
   logout/reboot, and `ssh-add`-ed keys are not restored automatically.
   On remote headless Docker hosts (`DEV_DOCKER_HOST`, `STAGING_DOCKER_HOST`,
   future `PROD_DOCKER_HOST`), no interactive session exists to recover.

The current "fix" is manual (`docs/guides/runbooks/master-agent.md` lines
103–110) and does not work on headless hosts.

There is also a latent inconsistency in the master itself: `agent_runner.spawn_agent`
and `service._build_agent_mounts` mount the socket at `/run/ssh-agent.sock`
and set `SSH_AUTH_SOCK=/run/ssh-agent.sock`, while `service._master_git_env`
sets `SSH_AUTH_SOCK=/ssh-agent` (`src/master/service.py:581`). The master's
own git invocations therefore never find the agent socket at the path the
code advertises. This design fixes that as part of the same change.

## Goals

- Master and all sibling agent containers hold a working `SSH_AUTH_SOCK`
  across host ssh-agent restarts, container restarts, and host reboot,
  with zero human action after the initial key drop.
- Works on remote headless Docker hosts.
- Works identically for dev (branch stacks, N per host) and staging/prod
  (singleton, one per host).
- No new runtime image, no new CI job. Reuse `${MASTER_RUNTIME_IMAGE}`.
- Private keys never land inside the master or agent containers; only
  the ssh-agent socket does.
- Single `SSH_AUTH_SOCK` path convention used consistently across compose
  env, `agent_runner.spawn_agent`, and `service._master_git_env`.
- Backward-compatible migration: existing deployments using
  `MASTER_SSH_AUTH_SOCK_PATH` keep working through one deprecation window.

## Non-Goals

- Automated private-key rotation.
- GUI or API for uploading SSH keys through master.
- Multi-tenant ssh-agent (one agent socket per workspace). All agents
  share one deploy identity, as they do today.
- Supporting `ssh-askpass` / passphrase-protected keys. The deploy key
  must be passphrase-less; operators who need stronger key protection
  use a managed secret store and re-provision.
- Changing `MASTER_SSH_KNOWN_HOSTS_PATH` plumbing. Known-hosts remains a
  direct read-only bind of a host file; its inode does not churn.

## Proposed Design

### Shape

```mermaid
flowchart LR
    hostkeys["host dir<br/>MASTER_SSH_KEY_DIR<br/>(ro)"] -->|bind ro| sidecar
    subgraph stack["compose stack (profile: ssh-agent)"]
        sidecar["ssh-agent (sidecar)<br/>ssh-agent -a /run/ssh-agent/agent.sock"]
        master["master"]
        agent1["codex-agent-ws1"]
        agentN["codex-agent-wsN"]
    end
    sidecar -->|writes| vol[("named volume<br/>ssh_agent_sock")]
    vol -->|mount /run/ssh-agent/ ro| master
    vol -->|mount /run/ssh-agent/ ro| agent1
    vol -->|mount /run/ssh-agent/ ro| agentN
```

The sidecar owns the socket; master and every spawned agent container
mount the *directory* that contains it. Directory inodes do not change
when a file inside is recreated, so an ssh-agent restart no longer
strands the consumers.

### New env var surface

| Variable | Scope | Default | Purpose |
|---|---|---|---|
| `MASTER_SSH_KEY_DIR` | host (sidecar only) | unset | Host directory holding passphrase-less private key file(s). Bind-mounted read-only into the sidecar at `/run/secrets/ssh-keys/`. Required when `COMPOSE_PROFILES` contains `ssh-agent`. |
| `MASTER_SSH_AGENT_VOLUME` | compose | `${BRANCH_SLUG}-ssh-agent` (dev) / `codex-slack-ssh-agent` (singleton) | Explicit, deterministic Docker volume name for the socket. Master passes this to the Docker SDK when spawning sibling agents; a predictable name is mandatory because compose project prefixing would otherwise make the volume name unknowable to master. |
| `MASTER_SSH_AGENT_SOCK` | master + agent containers | `/run/ssh-agent/agent.sock` | In-container socket path. Not operator-tunable in normal use; exported so tests and runbooks reference one constant. |
| `COMPOSE_PROFILES` (addition: `ssh-agent`) | compose | unset | Gates the sidecar service. Mirrors the `db-bundled` precedent. |

Carried forward, with changed meaning:

| Variable | Change |
|---|---|
| `MASTER_SSH_AUTH_SOCK_PATH` | **Deprecated.** When the `ssh-agent` profile is active this variable is ignored and a WARN is logged on master startup. When the profile is off and this variable is set, the old bind-mount behaviour runs unchanged (legacy mode). Scheduled for removal one minor release after merge; follow-up issue filed at merge time. |
| `MASTER_SSH_KNOWN_HOSTS_PATH` | Unchanged. Still a host-file bind at `/run/secrets/ssh_known_hosts`. |

### Compose topology

**New overlay** `docker-compose.ssh-agent.yml` (layered by justfile when
the profile is active). Reasons for a dedicated overlay rather than
cramming everything into the base file:

- Mirrors the `docker-compose.postgres.yml` precedent exactly: profile +
  overlay + volume declaration all in one file.
- Keeps the base `docker-compose.yml` free of SSH plumbing when the
  profile is off.
- Clear single point to read "what the sidecar does".

```yaml
# docker-compose.ssh-agent.yml
services:
  ssh-agent:
    profiles: ["ssh-agent"]
    image: ${MASTER_RUNTIME_IMAGE:-codex-slack-master:latest}
    # No `user:` override needed: the image's default USER is appuser (UID 1000),
    # the same identity master and spawned agents run as, so the socket is readable.
    command: ["/opt/codex-slack/scripts/ssh-agent-sidecar.sh"]
    environment:
      SSH_AUTH_SOCK: /run/ssh-agent/agent.sock
      SSH_AGENT_KEY_DIR: /run/secrets/ssh-keys
    volumes:
      - ${MASTER_SSH_KEY_DIR:?MASTER_SSH_KEY_DIR must be set when ssh-agent profile is active}:/run/secrets/ssh-keys:ro
      - ssh_agent_sock:/run/ssh-agent
    healthcheck:
      # ssh-add -l returns 0 (keys), 1 (no keys but agent up), 2 (agent unreachable).
      # We consider agent-up healthy regardless of key count; keys may be being added.
      test: ["CMD-SHELL", "SSH_AUTH_SOCK=/run/ssh-agent/agent.sock ssh-add -l; [ $$? -ne 2 ]"]
      interval: 10s
      timeout: 3s
      retries: 3
      start_period: 5s
    deploy:
      resources:
        limits:
          memory: 64m
          cpus: "0.1"
    restart: unless-stopped

  master:
    environment:
      SSH_AUTH_SOCK: /run/ssh-agent/agent.sock
      MASTER_SSH_AGENT_VOLUME: ${MASTER_SSH_AGENT_VOLUME:?MASTER_SSH_AGENT_VOLUME must be set when ssh-agent profile is active}
    volumes:
      - ssh_agent_sock:/run/ssh-agent:ro
    depends_on:
      ssh-agent:
        condition: service_healthy
        required: false

volumes:
  ssh_agent_sock:
    name: ${MASTER_SSH_AGENT_VOLUME:-codex-slack-ssh-agent}
```

**Changes to `docker-compose.yml`** (base file):

- Remove the current `${MASTER_SSH_AUTH_SOCK_PATH:-/dev/null}:/run/ssh-agent.sock`
  mount from the `master` service. Legacy-mode operators layer a small
  legacy overlay (`docker-compose.ssh-agent-legacy.yml`, shipped as a
  deprecation aid, or they keep layering nothing and rely on the master
  reading `MASTER_SSH_AUTH_SOCK_PATH` directly to spawn agents — see
  "Migration & backward compatibility" below).
- Change `SSH_AUTH_SOCK: /run/ssh-agent.sock` → `SSH_AUTH_SOCK: /run/ssh-agent/agent.sock`.
  This makes the in-container socket path identical in sidecar mode and
  legacy mode, so no master code path forks on the mode.

### Sidecar script

New file `scripts/ssh-agent-sidecar.sh` (copied into the image by the
existing `COPY scripts ./scripts` step in `Dockerfile` line 51).

```bash
#!/usr/bin/env bash
# ssh-agent sidecar entrypoint.
# - Starts ssh-agent bound to a known socket path on a shared volume.
# - Loads every file in SSH_AGENT_KEY_DIR as a private key.
# - Waits on the agent process so container exit == agent exit; compose's
#   restart policy then re-runs this script and re-adds keys.

set -euo pipefail

SOCK="${SSH_AUTH_SOCK:-/run/ssh-agent/agent.sock}"
KEY_DIR="${SSH_AGENT_KEY_DIR:-/run/secrets/ssh-keys}"

mkdir -p "$(dirname "$SOCK")"
rm -f "$SOCK"

# -a <path> is explicit socket path; without -D we get a backgrounded
# agent and the SSH_AGENT_PID on stdout.
eval "$(ssh-agent -s -a "$SOCK")"

# ssh-agent creates the socket srwx------ by default. Consumers (master,
# agents) run as the same UID (1000) so no widening is required. Log
# and continue if chmod fails — the test is still "can consumers connect?".
chmod 600 "$SOCK" 2>/dev/null || true

if [ -d "$KEY_DIR" ]; then
    shopt -s nullglob
    for key in "$KEY_DIR"/*; do
        [ -f "$key" ] || continue
        case "$(basename "$key")" in
            *.pub|known_hosts|config|authorized_keys) continue ;;
        esac
        if ssh-add "$key" 2>&1; then
            echo "ssh-agent-sidecar: loaded $(basename "$key")"
        else
            echo "ssh-agent-sidecar: FAILED to load $(basename "$key") (passphrase-protected? wrong mode?)" >&2
        fi
    done
fi

# Replace this shell with a process that exits when ssh-agent exits, so
# compose's restart policy correctly loops the whole script (agent + keys).
exec tail --pid "$SSH_AGENT_PID" -f /dev/null
```

Operational notes:

- Keys must be passphrase-less. `ssh-askpass` is explicitly out of scope
  (non-goal).
- File-mode requirement for keys is relaxed by mounting the host dir
  read-only (ssh-add tolerates any mode on files it cannot write).
- `known_hosts`, `config`, `authorized_keys`, and `*.pub` files are
  skipped so an operator can drop a whole `~/.ssh/`-shaped directory if
  they prefer.

### Master code changes

All touch points are in `src/master/`. File:line numbers are current as
of the branch's head.

**`src/master/config.py` (lines 83–87, plus new field in `MasterSettings`):**

- Keep `MASTER_SSH_AUTH_SOCK_PATH` loading as today; it is only honoured
  in legacy mode now.
- Add `master_ssh_agent_volume: str | None = None` to `MasterSettings`
  and load `MASTER_SSH_AGENT_VOLUME`.
- Add a derived property `effective_ssh_mode` returning `"sidecar"`,
  `"legacy"`, or `"off"` based on which of `MASTER_SSH_AGENT_VOLUME` and
  `MASTER_SSH_AUTH_SOCK_PATH` is set. Log the effective mode at startup.
  If both are set, pick `sidecar` and WARN about the legacy variable.

**`src/master/service.py:525–527, 563–591` (`_build_agent_mounts`,
`_agent_git_ssh_command`, `_master_git_env`):**

- `_build_agent_mounts` returns a mount for the ssh-agent that is either
  `f"{volume_name}:/run/ssh-agent:ro"` (sidecar mode — a named volume,
  which docker compose accepts in the same `-v` string form as a bind
  mount) or the existing `f"{path}:/run/ssh-agent/agent.sock:ro"` form
  for legacy mode (note: path is to the *socket*, container-side path is
  **the single new convention**; legacy still works because the master
  container has the socket at the same path).
- `_master_git_env`: set `SSH_AUTH_SOCK=/run/ssh-agent/agent.sock`. This
  replaces the current `/ssh-agent` typo at line 581 and matches the
  compose env. This is a functional bug fix bundled with the feature;
  called out in the PR description.
- `_agent_git_ssh_command` unchanged.

**`src/master/agent_runner.py:109–170` (`spawn_agent`):**

- New kw-arg `ssh_agent_volume: str | None = None` (sidecar mode).
- When `ssh_agent_volume` is set, use the Docker SDK `volumes` dict with
  the volume *name* as the key:
  `volumes[ssh_agent_volume] = {"bind": "/run/ssh-agent", "mode": "ro"}`.
  The Docker SDK resolves a non-path key as a named volume — the same
  mechanism `claude_volume`/`codex_volume` already use on lines 158–160.
- `env["SSH_AUTH_SOCK"] = "/run/ssh-agent/agent.sock"` (single constant;
  works for both modes because the master's own mount point is the same).
- When `ssh_auth_sock_path` is set *and* `ssh_agent_volume` is not, keep
  today's legacy behaviour — but adjust the in-container path to
  `/run/ssh-agent/agent.sock` so there is only one path convention.
  Legacy operators need to update to read via a directory bind rather
  than a file bind for the inode-staleness fix to apply; this is
  documented in the migration section.

**`src/master/agent_runner.py:314–340` (`build_spawn_kwargs`):**

- Plumb `settings.master_ssh_agent_volume` into the `spawn_kwargs` dict.

**`src/agent/worker.py:85–109` (`stage_preflight`):**

- The preflight checks `Path(ssh_sock).exists()`. In sidecar mode the
  socket may be absent for a brief window between container start and
  the sidecar's `ssh-agent -a` call. The compose `depends_on:
  ssh-agent: condition: service_healthy` on master handles master, but
  spawned agents are Docker-SDK-created children not governed by compose
  `depends_on`. Change the preflight to accept the socket's parent
  directory existing *or* the socket itself existing, with a bounded
  retry (e.g. 5 × 1s) before failing. Keep the GH-token fallback intact.

**No change** to `src/master/runtime_config.py`, agent entrypoint, or the
agent-minimal image: all SSH plumbing is in the master runtime path and
the sidecar.

### Justfile wiring

- `dev-up` recipe: when `MASTER_SSH_KEY_DIR` is set, add
  `-f docker-compose.ssh-agent.yml` to the compose invocation and
  include `ssh-agent` in `COMPOSE_PROFILES`. Export
  `MASTER_SSH_AGENT_VOLUME="${BRANCH_SLUG}-ssh-agent"`. When
  `MASTER_SSH_KEY_DIR` is unset, do not layer the overlay — dev stays
  key-less by default.
- `deploy` recipe: same logic but
  `MASTER_SSH_AGENT_VOLUME="codex-slack-ssh-agent"` (singleton name).
  `.env` carries `MASTER_SSH_KEY_DIR` and `COMPOSE_PROFILES=ssh-agent`
  for operators who want SSH deploys.
- `dev-down` / `destroy` / `undeploy`: layer the same overlay files so
  `down --volumes` removes `ssh_agent_sock`. The socket volume holds no
  durable data; losing it is harmless.
- `post-merge-cleanup`: already calls `just deploy staging master`; the
  overlay layering in `deploy` carries through.

### Migration & backward compatibility

Three operator paths:

1. **No SSH needed** (status quo for most dev envs): don't set
   `MASTER_SSH_KEY_DIR`, don't enable the profile. Behaviour unchanged;
   agents use `GH_TOKEN`.
2. **Adopting the sidecar**: drop a passphrase-less key file into a host
   directory (e.g. `/etc/codex-slack/ssh-keys/`), set
   `MASTER_SSH_KEY_DIR=/etc/codex-slack/ssh-keys`, add `ssh-agent` to
   `COMPOSE_PROFILES` in `.env`. Redeploy. No `ssh-add`, no host
   ssh-agent, survives reboot.
3. **Legacy host-agent** (existing deployments): keep
   `MASTER_SSH_AUTH_SOCK_PATH` set; do **not** enable the `ssh-agent`
   profile. Master logs a deprecation WARN at startup. Behaviour matches
   today's buggy behaviour (socket inode may go stale). Scheduled for
   removal one minor release after merge; a follow-up issue tracks the
   drop.

The runbook (`docs/guides/runbooks/master-agent.md`) is rewritten by
`doc-writer` during the feature workflow's step 11: lines 103–110 become
"use the sidecar — if you hit this symptom, your profile is off or your
key dir is empty".

## Alternatives Considered

See ADR-0021 for the full comparison. In brief:

- **Host ssh-agent + mount containing directory + systemd --user unit.**
  Moves the session-state problem from a login shell to a per-host
  systemd unit this repo does not manage. Solves the inode problem but
  not the headless-host problem.
- **Mount raw private keys into master and agents.** Strictly weaker
  security (an agent container running user repo code can exfiltrate
  the key). Rejected.
- **Status quo + sharper runbook.** Does not fix the headless-host case
  the issue explicitly asks about. Rejected.

## Open Questions

- [ ] **Agent-side preflight wait bound.** 5 × 1s is a guess for the
      window between `docker run` and the sidecar's first
      `ssh-agent` call. `tester` to measure during stack-test loop and
      tune. Owner: `engineer`.
- [ ] **Key rotation workflow.** This design assumes manual rotation
      (edit the file in `MASTER_SSH_KEY_DIR`, `docker restart
      ssh-agent`). If an operator asks for a hot-reload trigger, file a
      follow-up — out of scope for #288. Owner: `architect` (defer).
- [ ] **Removing legacy `MASTER_SSH_AUTH_SOCK_PATH`.** File the follow-up
      issue at merge time; decide the minor-version target in the
      release that merges this fix. Owner: `doc-writer` at merge.
- [ ] **Sidecar startup race on dev stacks that spawn many agents fast.**
      `depends_on: condition: service_healthy` protects master, but
      master-created sibling agents start at arbitrary times. The
      preflight retry above should cover it; verify under the stack
      test loop. Owner: `tester`.

## Implementation Plan

Single engineer, roughly in this order:

1. Write `scripts/ssh-agent-sidecar.sh` and the new
   `docker-compose.ssh-agent.yml` overlay. No code change in master yet.
2. Wire justfile `dev-up` / `deploy` to conditionally layer the overlay
   and set `MASTER_SSH_AGENT_VOLUME`.
3. Update `src/master/config.py` to load `MASTER_SSH_AGENT_VOLUME` and
   derive `effective_ssh_mode`.
4. Update `src/master/agent_runner.py:spawn_agent` + `build_spawn_kwargs`
   to use the volume name when present.
5. Fix `src/master/service.py:_master_git_env` path to
   `/run/ssh-agent/agent.sock`. Update `_build_agent_mounts`.
6. Update `src/agent/worker.py:stage_preflight` with the bounded socket
   retry.
7. Change the base `docker-compose.yml` master `SSH_AUTH_SOCK` env to
   the new convention; remove the legacy file bind.
8. Regression tests (owned by `tester`, per the test plan written
   alongside this design):
   - Unit: `agent_runner` emits a named-volume mount when
     `ssh_agent_volume` is set; emits the legacy mount otherwise.
   - Unit: `service._master_git_env` sets the canonical path.
   - Unit: `MasterSettings.effective_ssh_mode` resolves all
     sidecar/legacy/off combinations deterministically.
   - Stack: in the dev env, kill the `ssh-agent` container
     (`docker kill`), let compose restart it, `git ls-remote
     git@github.com:...` from master and from a spawned agent still
     succeed. This is the direct #288 regression.
9. Doc updates in step 11 of the feature workflow:
   `docs/guides/runbooks/master-agent.md`,
   `docs/references/config.md` (env var table),
   `docs/knowledge-base/lessons-learned.md` (append-only entry).
