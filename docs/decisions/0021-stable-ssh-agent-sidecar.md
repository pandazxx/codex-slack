---
title: "ADR-0021: Run ssh-agent as a compose sidecar so the master's SSH identity survives host restarts"
status: accepted # ratified by the merge of PR #289; rejecting that PR rejects this ADR
date: 2026-12-29
decision-makers: [architect, project-owner]
consulted: [engineer, senior-sre, tester]
informed: [sre, doc-writer]
---

## Context and Problem Statement

Issue #288: operators configure a host-side `ssh-agent`, point
`MASTER_SSH_AUTH_SOCK_PATH` at its socket, and the master mounts it so both
master and spawned agents can push to SSH remotes. When the host
`ssh-agent` dies (logout, reboot, OOM) and respawns — or an operator runs
`ssh-add` against a fresh agent — the socket inode the container is
bind-mounted against is stale, master loses SSH, and agents fail
`stage_preflight`. The current workaround
(`export MASTER_SSH_AUTH_SOCK_PATH="$SSH_AUTH_SOCK" && docker compose restart master`;
see `docs/guides/runbooks/master-agent.md` lines 103–110) is manual, racy,
and useless on remote headless staging/prod hosts where no one is logged in
to re-run `ssh-add`.

Two independent failure modes drive this:

1. **Bind-mount pins the inode.** Even if the host path is unchanged, a
   recreated socket has a new inode; the container's mount still points at
   the dead one.
2. **Host agent is session-scoped.** `ssh-agent` on the Docker host lives
   inside a user login session; it dies on logout/reboot, and the private
   keys that were `ssh-add`-ed are not re-added by anything on restart.

Fix needs to work on remote Docker hosts (`DEV_DOCKER_HOST`,
`STAGING_DOCKER_HOST`, future `PROD_DOCKER_HOST`), survive host reboot, and
integrate with the singleton image-based deploy shape (ADR-0016) without a
new image.

## Decision Drivers

- The master and its sibling agent containers must keep a working
  `SSH_AUTH_SOCK` across host ssh-agent restarts and host reboots, with
  zero operator intervention beyond the initial key drop.
- Private keys must not be mounted into the master or agent containers;
  only the agent socket is shared. Agent code can request signing but
  cannot exfiltrate key material.
- Deploys are image-based and digest-pinned (ADR-0016). No new runtime
  image, no new registry push path, no new CI job.
- Works identically on dev (branch stacks via `just dev-up`) and
  staging/prod (singleton via `just deploy`). Dev packs N stacks per host,
  so names cannot collide across branches.
- Compose-overlay precedent is already established: `docker-compose.postgres.yml`
  gates the bundled Postgres behind the `db-bundled` profile. Follow it.
- Backward-compat for operators who are currently using
  `MASTER_SSH_AUTH_SOCK_PATH` with a live host agent — their setup must keep
  working until they opt in.

## Considered Options

1. **ssh-agent sidecar service in compose**, keyed off a named Docker volume
   that holds the socket as a *directory* mount; the master and sibling
   agents mount the volume by name. Host provides a key directory, sidecar
   loads keys at start and re-loads after any container restart.
2. **Keep the host agent, but mount the containing directory (not the
   socket file)** and ship a `systemd --user` unit template to keep the
   host agent alive and re-load keys on boot.
3. **Mount raw private keys into master and agents directly.** Drop
   `ssh-agent` entirely; `GIT_SSH_COMMAND` points at the key file.
4. **Status quo + sharper runbook.** Document the "re-export and restart"
   fix more loudly; no code change.

## Decision Outcome

*Chosen option:* **Option 1 — ssh-agent sidecar service in compose,
socket on a named volume mounted as a directory** — because it is the
only option that (a) survives a host reboot without human intervention,
(b) does not mount private keys into application containers, (c) fits the
image-based singleton deploy shape with no new image, and (d) works
identically for dev and staging/prod with a single compose-profile gate.

The sidecar runs from the existing `${MASTER_RUNTIME_IMAGE}` (the master
runtime image already includes `openssh-client`, see `Dockerfile.base`
line 34). A small script `scripts/ssh-agent-sidecar.sh`, copied into the
image by `Dockerfile`'s `COPY scripts ./scripts` step, starts
`ssh-agent` bound to `/run/ssh-agent/agent.sock`, `ssh-add`-s every file
in `/run/secrets/ssh-keys/` (read-only bind of a host-side key dir), and
waits on the agent process. `restart: unless-stopped` plus Docker's own
restart loop reloads keys on every container start — the host no longer
has to maintain any login-session state.

The socket lives on a named Docker volume (`ssh_agent_sock`, declared in
the `docker-compose.ssh-agent.yml` overlay with a deterministic `name:`
so master can pass it to sibling agent containers). Master and agents mount the volume at
`/run/ssh-agent/` as a *directory*; the socket file lives inside it.
Directory mounts tolerate socket recreation — the inode of the directory
is stable, only the socket inside changes.

Gating is a Compose profile `ssh-agent`, modelled on the `db-bundled`
precedent. When the profile is off, the sidecar service does not exist
and master falls back to the legacy `MASTER_SSH_AUTH_SOCK_PATH` behaviour
(deprecated, logged at WARN). When no SSH source is configured at all,
the stack runs as it does today and agents use `GH_TOKEN`.

### Consequences

- *Good:* fixes #288: master and agents keep a live SSH identity across
  host ssh-agent restarts, container restarts, and host reboots. No
  manual `ssh-add`, no runbook step.
- *Good:* works on remote headless hosts (staging/prod) where no human
  session exists to run `ssh-add`.
- *Good:* private keys never enter the master or agent containers; only
  the socket does. Blast radius of a compromised agent is unchanged from
  today (can sign; cannot exfiltrate the key).
- *Good:* no new image, no new CI job. Sidecar is `image:
  ${MASTER_RUNTIME_IMAGE}` plus a baked-in script.
- *Good:* reconciles the `src/master/service.py:581` bug where
  `_master_git_env` sets `SSH_AUTH_SOCK=/ssh-agent` while the compose
  mount is at `/run/ssh-agent.sock`. The new convention
  (`/run/ssh-agent/agent.sock`) is used consistently in compose,
  `agent_runner.spawn_agent`, and `service._master_git_env`.
- *Bad:* adds one service to the stack (one more container to think
  about in `just status` / `just logs`). ~40 MB RSS, negligible CPU.
- *Bad:* operators must now drop a passphrase-less private key into a
  host directory (`MASTER_SSH_KEY_DIR`) instead of running `ssh-add`
  interactively. This is the correct tradeoff for a headless deploy host
  but it is a real change for the dev workflow; documented in the
  runbook and in the migration section of the design doc.
- *Bad:* two SSH wiring modes coexist until the legacy
  `MASTER_SSH_AUTH_SOCK_PATH` path is retired. A deprecation window of
  one minor release is acceptable; see Confirmation below.
- *Neutral:* known_hosts handling is unchanged (still bound by
  `MASTER_SSH_KNOWN_HOSTS_PATH`).

### Confirmation

- Design doc `docs/design/stable-ssh-agent.md` is signed off before any
  code lands.
- After implementation, a staging deploy whose host `ssh-agent` is killed
  and re-spawned (or whose host is rebooted) does **not** require a
  `docker compose restart master` to recover SSH — verified by the
  regression test plan referenced in the design doc.
- `docs/guides/runbooks/master-agent.md` lines 103–110 are either
  deleted or rewritten to describe the sidecar flow.
- One minor release after merge: the deprecation WARN for the legacy
  `MASTER_SSH_AUTH_SOCK_PATH` path is promoted to a hard failure (or the
  variable is removed outright), tracked by a follow-up issue filed at
  merge time.

## Pros and Cons of the Options

### Option 1: ssh-agent sidecar on a named-volume directory mount (chosen)

Sidecar container in compose runs ssh-agent + ssh-add from a host key
directory; socket lives on a named Docker volume shared with master and
agents.

- Pro: survives host reboot and agent restarts automatically.
- Pro: directory mount avoids the stale-inode trap.
- Pro: keys never enter master/agent containers.
- Pro: no new image, no new CI job.
- Pro: one profile (`ssh-agent`) gates everything; mirrors `db-bundled`.
- Con: operators drop a passphrase-less key file on the host instead of
  running `ssh-add`. Acceptable for a deploy identity.
- Con: one more service in the stack.

### Option 2: keep host agent + mount containing directory + systemd --user

Preserve the current model but harden it: mount the directory
(`/run/user/1000/`) not the socket file, and ship a `systemd --user`
unit that keeps `ssh-agent` alive and re-`ssh-add`s on boot.

- Pro: minimal compose churn.
- Pro: operators keep the familiar `ssh-add` workflow.
- Con: requires `loginctl enable-linger` and a user-level systemd on
  every Docker host, including remote headless ones. One more thing that
  has to be set up right per host, with no good way to check from this
  repo's tooling.
- Con: directory mount from `/run/user/<uid>/` still ties the stack to a
  specific host user's session state; reinventing session-scoped
  behaviour instead of removing it.
- Con: does not solve the "key material has to be loaded at boot by
  *something*"; it just moves that something from a login shell to a
  per-host systemd unit this repo doesn't manage.

### Option 3: mount raw private keys into master and agents

Skip `ssh-agent` entirely. Mount `~/.ssh/id_ed25519` read-only and set
`GIT_SSH_COMMAND='ssh -i /run/secrets/deploy_key ...'` everywhere.

- Pro: simplest moving-parts count; no sidecar, no socket.
- Pro: survives any restart (keys are files, not sessions).
- Con: key material is now inside the master container's filesystem and
  every sibling agent container. An exploited agent can exfiltrate the
  private key, not just request signing — a strict downgrade from the
  ssh-agent model, especially given that agent containers run
  user-provided repo code.
- Con: inconsistent with the issue's stated setup ("mount the ssh-agent")
  — it is a different security model, not a fix for the reported one.

### Option 4: status quo + sharper runbook

Document the "re-export and restart" workaround more clearly.

- Pro: zero code change.
- Con: does nothing for remote headless hosts where no interactive
  session exists.
- Con: leaves the stale-inode trap in place; every host reboot is a
  manual recovery.
- Con: does not solve the issue as filed.
