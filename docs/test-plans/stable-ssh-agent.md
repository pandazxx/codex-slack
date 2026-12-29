# Test Plan: Stable SSH Agent (issue #288)

**Design doc:** `docs/design/stable-ssh-agent.md`
**ADR:** `docs/decisions/0021-stable-ssh-agent-sidecar.md`
**Branch:** `fix/288-stable-ssh-agent`

---

## Scope

This plan covers every testable assertion produced by the stable-ssh-agent
design. Changes touch four areas:

1. `src/master/config.py` — `MasterSettings.master_ssh_agent_volume` field and
   `effective_ssh_mode` property.
2. `src/master/agent_runner.py` — `spawn_agent` new `ssh_agent_volume` kwarg;
   `build_spawn_kwargs` plumbing.
3. `src/master/service.py` — `_build_agent_mounts` new volume-string form;
   `_build_agent_env` and `_master_git_env` canonical socket path fix.
4. `src/agent/worker.py` — `stage_preflight` bounded retry for sidecar startup
   window.
5. New compose files and sidecar script.

Non-goals (out of scope for this plan): key rotation workflow, multi-tenant
agent auth, `MASTER_SSH_KNOWN_HOSTS_PATH` changes.

---

## Test cases

### Unit tests (automated, no dev env required)

#### TC-01 — MasterSettings loads MASTER_SSH_AGENT_VOLUME
*File:* `tests/master/test_ssh_agent_modes.py`
Pass: `settings.master_ssh_agent_volume == "my-vol"` when env is set.

#### TC-02 — MASTER_SSH_AGENT_VOLUME strips whitespace
Pass: leading/trailing whitespace trimmed to bare name.

#### TC-03 — MASTER_SSH_AGENT_VOLUME empty string → None
Pass: `settings.master_ssh_agent_volume is None`.

#### TC-04 — effective_ssh_mode = "sidecar" when only volume set
Pass: `settings.effective_ssh_mode == "sidecar"` with MASTER_SSH_AGENT_VOLUME
set, MASTER_SSH_AUTH_SOCK_PATH unset.

#### TC-05 — effective_ssh_mode = "legacy" when only path set
Pass: `settings.effective_ssh_mode == "legacy"` with MASTER_SSH_AUTH_SOCK_PATH
set, MASTER_SSH_AGENT_VOLUME unset.

#### TC-06 — effective_ssh_mode = "sidecar" with WARN when both set
Pass: `settings.effective_ssh_mode == "sidecar"` and a WARNING is logged when
both MASTER_SSH_AGENT_VOLUME and MASTER_SSH_AUTH_SOCK_PATH are set.

#### TC-07 — effective_ssh_mode = "off" when neither set
Pass: `settings.effective_ssh_mode == "off"`.

#### TC-08 — spawn_agent sidecar: named-volume mount + canonical SSH_AUTH_SOCK
Pass: `volumes[ssh_agent_volume] == {"bind": "/run/ssh-agent", "mode": "ro"}`
and `env["SSH_AUTH_SOCK"] == "/run/ssh-agent/agent.sock"`.

#### TC-09 — spawn_agent legacy: file bind at canonical container path
Pass: legacy socket `volumes[ssh_auth_sock_path]["bind"] == "/run/ssh-agent/agent.sock"`
and `env["SSH_AUTH_SOCK"] == "/run/ssh-agent/agent.sock"`.
The OLD `/run/ssh-agent.sock` path must not appear anywhere in volumes or env.

#### TC-10 — spawn_agent neither: no SSH_AUTH_SOCK in env
Pass: `"SSH_AUTH_SOCK"` not in environment dict when neither kwarg is set.

#### TC-11 — spawn_agent: old paths never appear (regression)
Pass: neither `/run/ssh-agent.sock` nor `/ssh-agent` appears in any volume
bind or env value across all three modes.

#### TC-12 — build_spawn_kwargs plumbs ssh_agent_volume from settings
Pass: `build_spawn_kwargs(settings=...)["ssh_agent_volume"]` equals
`settings.master_ssh_agent_volume` when volume is set; None when off.

#### TC-13 — MasterService._build_agent_mounts sidecar: volume string
Pass: mount list includes `"{volume}:/run/ssh-agent:ro"`.

#### TC-14 — MasterService._build_agent_mounts legacy: canonical container path
Pass: mount list includes `"{path}:/run/ssh-agent/agent.sock"` for legacy mode.
The OLD `/run/ssh-agent.sock` path must not appear in any mount.

#### TC-15 — MasterService._build_agent_env sidecar: canonical SSH_AUTH_SOCK
Pass: `env["SSH_AUTH_SOCK"] == "/run/ssh-agent/agent.sock"` when
`agent_ssh_agent_volume` is set.

#### TC-16 — MasterService._build_agent_env legacy: canonical SSH_AUTH_SOCK
Pass: `env["SSH_AUTH_SOCK"] == "/run/ssh-agent/agent.sock"` when
`agent_ssh_auth_sock_path` is set.
The OLD `/run/ssh-agent.sock` must not be the value.

#### TC-17 — MasterService._master_git_env canonical path (regression for /ssh-agent bug)
Pass: when `agent_ssh_auth_sock_path` is set,
`_master_git_env()["SSH_AUTH_SOCK"] == "/run/ssh-agent/agent.sock"`.
The OLD `/ssh-agent` must not be the value. This is the direct fix for the
latent bug identified in the design doc (service.py:581).

#### TC-18 — worker preflight: SSH_AUTH_SOCK set, socket exists immediately → pass
*File:* `tests/agent/test_ssh_preflight.py`
Pass: `stage_preflight` succeeds without calling `time.sleep` (socket present
on first check, no GH_TOKEN required).

#### TC-19 — worker preflight: SSH_AUTH_SOCK set, socket appears on 3rd retry → pass
Pass: `stage_preflight` succeeds after 2 sleep calls when the socket file is
created after the 2nd call. Monkeypatched `time.sleep` avoids real wall-clock
delay.

#### TC-20 — worker preflight: SSH_AUTH_SOCK set, socket never appears, GH_TOKEN set → pass
Pass: `stage_preflight` completes without error via GH_TOKEN fallback when
the socket never materializes (all retries exhausted).

#### TC-21 — worker preflight: SSH_AUTH_SOCK set, socket never appears, no GH_TOKEN → AgentInitError
Pass: `AgentInitError` is raised after all retries when no GH_TOKEN is
available.

#### TC-22 — worker preflight: SSH_AUTH_SOCK unset → no retries, immediate GH token path
Pass: `time.sleep` is never called; `stage_preflight` succeeds immediately
via GH_TOKEN when SSH_AUTH_SOCK is not set.

---

### Compose contract tests (automated)

*File:* `tests/deploy_contract/test_ssh_agent_contracts.py`

#### TC-23 — docker-compose.ssh-agent.yml parses as valid YAML
Pass: file exists and parses without error.

#### TC-24 — ssh-agent service is gated by the "ssh-agent" profile
Pass: `profiles == ["ssh-agent"]` on the `ssh-agent` service.

#### TC-25 — ssh_agent_sock volume has explicit name: field
Pass: `volumes.ssh_agent_sock.name` is set (not empty); prevents compose
project-name prefixing so master can reference the volume by its literal name.

#### TC-26 — ssh-agent service has a healthcheck
Pass: `healthcheck` key is present on the `ssh-agent` service.

#### TC-27 — ssh-agent service has restart: unless-stopped
Pass: `restart == "unless-stopped"` on the `ssh-agent` service.

#### TC-28 — master depends_on ssh-agent with required: false
Pass: `depends_on.ssh-agent.required == false` in the sidecar overlay.
This prevents master from failing to start when the profile is inactive.

#### TC-29 — sidecar overlay: master volumes include ssh_agent_sock:/run/ssh-agent:ro
Pass: master's volumes list in the sidecar overlay contains
`"ssh_agent_sock:/run/ssh-agent:ro"`.

#### TC-30 — docker-compose.ssh-agent-legacy.yml parses as valid YAML
Pass: file exists and parses without error.

#### TC-31 — legacy overlay: SSH socket mounted at canonical container path
Pass: master's volume entry in the legacy overlay binds to
`/run/ssh-agent/agent.sock`, not the old `/run/ssh-agent.sock`.

#### TC-32 — base docker-compose.yml: /dev/null SSH mount removed
Pass: no volume entry in the base master service matches the old
`${MASTER_SSH_AUTH_SOCK_PATH:-/dev/null}:/run/ssh-agent.sock` pattern.
The `/dev/null` fallback was the signal for the original fragile bind.

#### TC-33 — base docker-compose.yml: SSH_AUTH_SOCK canonical path
Pass: `environment.SSH_AUTH_SOCK == "/run/ssh-agent/agent.sock"` in the base
master service (not the old `/run/ssh-agent.sock`).

#### TC-34 — scripts/ssh-agent-sidecar.sh exists and is executable
Pass: `Path("scripts/ssh-agent-sidecar.sh").is_file()` and
`os.access(..., os.X_OK)`.

#### TC-35 — sidecar script uses ssh-agent -a (explicit socket path)
Pass: script content includes `ssh-agent` with `-a` flag so the socket path
is deterministic.

#### TC-36 — sidecar script skips *.pub files
Pass: script content includes logic to skip `*.pub` (and `known_hosts`,
`config`, `authorized_keys`) so an operator can drop a whole `~/.ssh/`-shaped
directory into `MASTER_SSH_KEY_DIR`.

---

### Stack / UAT tests (against live dev env)

The following cases require a running dev env and in most cases a real SSH
deploy key. Each case is marked `automated` (tester can verify via CLI or log
inspection without human interaction) or `needs-human` (requires a real Slack
message, real SSH credential, or real host reboot).

#### UAT-01 — #288 regression: sidecar kill → recover → SSH works without master restart `needs-human`

**Setup:** Dev env with `MASTER_SSH_KEY_DIR` set, `ssh-agent` profile active,
valid passphrase-less deploy key in the key dir.

**Steps:**
1. Confirm `git ls-remote git@github.com:<org/repo>` succeeds from master
   (`docker compose exec master git ls-remote ...`).
2. Kill the sidecar: `docker kill <stack>-ssh-agent-1`.
3. Wait for compose to restart it (observe `docker compose ps` → healthy).
4. Without restarting master, repeat the `git ls-remote` command.

**Pass:** Step 4 succeeds; master's SSH identity is restored automatically.
**Fail:** Step 4 fails with "Could not read from remote repository".

#### UAT-02 — #288 regression: sidecar kill → recover → SSH works from spawned agent `needs-human`

Same setup as UAT-01. After sidecar restart (step 3), trigger a workspace
task that causes a spawned agent to perform a `git push` to an SSH remote.

**Pass:** Push succeeds from the spawned agent without any manual intervention.

#### UAT-03 — Sidecar reboot survival `needs-human`

**Steps:**
1. Confirm SSH works (step 1 of UAT-01).
2. Reboot the Docker host.
3. After containers restart (compose `restart: unless-stopped`), repeat the
   `git ls-remote` command from master.

**Pass:** SSH works without running `ssh-add` or restarting master manually.

#### UAT-04 — Legacy mode: existing deployment keeps working, deprecation WARN in logs `needs-human`

**Setup:** Dev env with `MASTER_SSH_AUTH_SOCK_PATH` set, `ssh-agent` profile
NOT active.

**Pass:** Master starts; a `WARN` deprecation message for
`MASTER_SSH_AUTH_SOCK_PATH` appears in logs; SSH git operations work (or fail
with the same pre-existing stale-inode fragility — the deprecation warning,
not a crash, is what this test verifies).

#### UAT-05 — Off mode: no SSH configured, GH_TOKEN path works `automated`

**Setup:** Dev env with neither `MASTER_SSH_KEY_DIR` nor
`MASTER_SSH_AUTH_SOCK_PATH` set.

**Pass:** Master starts cleanly; `effective_ssh_mode=off` is logged; a
workspace task that uses `GH_TOKEN` completes without SSH errors.

Verifiable via log inspection: `docker compose logs master | grep effective_ssh_mode`.

#### UAT-06 — Sidecar startup race: fast agent spawn `needs-human`

**Setup:** Sidecar profile active. Trigger 3+ workspace tasks simultaneously
so multiple agents start within the first few seconds of sidecar startup.

**Pass:** All agents complete their `stage_preflight` successfully; no
`AgentInitError` for socket-not-found even if any agent starts before the
sidecar is fully healthy.

#### UAT-07 — Volume naming: branch-scoped (dev) vs. singleton (staging) `needs-human`

**Steps:**
1. Dev env: verify `docker volume ls` shows `<branch-slug>-ssh-agent`.
2. Staging deploy: verify `docker volume ls` shows `codex-slack-ssh-agent`.

**Pass:** Volume names match their respective patterns.

---

## Non-functional requirements

- **No new runtime image.** The sidecar runs `${MASTER_RUNTIME_IMAGE}`. Verify
  no new image is built in CI.
- **Private keys never enter master/agent containers.** The sidecar container
  holds the host key-dir bind; master and agents only see the socket volume.
  Verify no key-shaped files appear in `docker inspect` volume lists for
  master or agent containers.
- **Bounded retry limit.** Worker preflight retries exactly 5 times, sleeping
  1s each. It must not loop indefinitely. TC-21 covers this.

---

## Failure modes

| Mode | Expected behaviour |
|------|--------------------|
| Sidecar container absent (profile off) | Master falls back to legacy or off; no crash |
| Socket never created (sidecar bug) | Agents retry 5×, then fall back to GH_TOKEN or raise AgentInitError |
| Both MASTER_SSH_AGENT_VOLUME and MASTER_SSH_AUTH_SOCK_PATH set | Sidecar wins, legacy var ignored, WARN logged |
| `MASTER_SSH_KEY_DIR` empty / no key files | Sidecar starts, `ssh-add` loads nothing, socket exists; push fails at git level, not compose level |
| Host volume name collision (two branches, same `MASTER_SSH_AGENT_VOLUME`) | Shared socket — not a failure mode in practice because dev-up sets branch-scoped names |
