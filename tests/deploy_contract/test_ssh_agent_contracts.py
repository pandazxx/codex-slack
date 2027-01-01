"""
Compose contract tests for the stable-ssh-agent feature (issue #288).

Covers TC-23 through TC-36 from docs/test-plans/stable-ssh-agent.md:
  - docker-compose.ssh-agent.yml structure (profile gating, volume name,
    healthcheck, restart policy, master depends_on, volume mounts)
  - docker-compose.ssh-agent-legacy.yml structure (canonical container path)
  - docker-compose.yml (base) regressions:
      - /dev/null SSH mount removed
      - SSH_AUTH_SOCK updated to canonical path
  - scripts/ssh-agent-sidecar.sh existence, executability, content

Intentionally mirrors the parsing and assertion style of test_compose_contracts.py.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]

BASE_FILE = REPO_ROOT / "docker-compose.yml"
SSH_AGENT_FILE = REPO_ROOT / "docker-compose.ssh-agent.yml"
SSH_AGENT_LEGACY_FILE = REPO_ROOT / "docker-compose.ssh-agent-legacy.yml"
SIDECAR_SCRIPT = REPO_ROOT / "scripts" / "ssh-agent-sidecar.sh"

# In-container socket path: single canonical constant used everywhere.
CANONICAL_SOCK = "/run/ssh-agent/agent.sock"
# Old (pre-fix) socket paths that must never appear after the design lands.
OLD_SOCK_DOT = "/run/ssh-agent.sock"
OLD_SOCK_SLASH = "/ssh-agent"


def _load(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _services(doc: dict[str, Any]) -> dict[str, Any]:
    return doc.get("services") or {}


# ---------------------------------------------------------------------------
# docker-compose.ssh-agent.yml — TC-23 through TC-29
# ---------------------------------------------------------------------------


def test_ssh_agent_overlay_parses_as_valid_yaml() -> None:
    """TC-23: docker-compose.ssh-agent.yml must be parseable YAML."""
    doc = _load(SSH_AGENT_FILE)
    assert isinstance(doc, dict), "Expected a YAML mapping at top level"


def test_ssh_agent_service_is_profile_gated() -> None:
    """TC-24: ssh-agent service must be gated by the 'ssh-agent' profile.

    Without the profile gate, the sidecar would start for every stack
    including those that have no SSH keys configured.
    """
    doc = _load(SSH_AGENT_FILE)
    svc = _services(doc).get("ssh-agent") or {}
    profiles = svc.get("profiles", [])
    assert "ssh-agent" in profiles, (
        f"'ssh-agent' service must list 'ssh-agent' in profiles:; got {profiles!r}"
    )


def test_ssh_agent_sock_volume_has_explicit_name() -> None:
    """TC-25: ssh_agent_sock volume must carry an explicit 'name:' field.

    Without an explicit name: the Docker daemon prefixes the volume with the
    compose project name, making it impossible for the master process to pass
    the volume by name to spawn_agent (which uses the Docker SDK, not compose).
    """
    doc = _load(SSH_AGENT_FILE)
    volumes = doc.get("volumes") or {}
    assert "ssh_agent_sock" in volumes, (
        "docker-compose.ssh-agent.yml missing 'ssh_agent_sock' volume declaration"
    )
    vol_cfg = volumes["ssh_agent_sock"] or {}
    assert "name" in vol_cfg and vol_cfg["name"], (
        "ssh_agent_sock volume must have an explicit 'name:' field so the "
        "volume name is predictable and can be passed to spawn_agent via "
        "MASTER_SSH_AGENT_VOLUME; got: "
        + str(vol_cfg)
    )


def test_ssh_agent_service_has_healthcheck() -> None:
    """TC-26: ssh-agent service must declare a healthcheck.

    The healthcheck is what master's depends_on condition waits for; without
    it, master starts before the sidecar is ready.
    """
    doc = _load(SSH_AGENT_FILE)
    svc = _services(doc).get("ssh-agent") or {}
    assert "healthcheck" in svc, (
        "docker-compose.ssh-agent.yml 'ssh-agent' service has no healthcheck"
    )


def test_ssh_agent_service_has_restart_policy() -> None:
    """TC-27: ssh-agent service must restart unless-stopped.

    This is the mechanism that re-adds keys after container restart
    (key re-load on every container start).
    """
    doc = _load(SSH_AGENT_FILE)
    svc = _services(doc).get("ssh-agent") or {}
    restart = svc.get("restart", "")
    assert restart == "unless-stopped", (
        f"'ssh-agent' service restart must be 'unless-stopped'; got {restart!r}"
    )


def test_master_depends_on_ssh_agent_with_required_false() -> None:
    """TC-28: master must declare depends_on ssh-agent with required: false.

    required: false prevents master from refusing to start when the ssh-agent
    profile is inactive (i.e. for stacks without SSH keys).
    """
    doc = _load(SSH_AGENT_FILE)
    master = _services(doc).get("master") or {}
    depends_on = master.get("depends_on") or {}
    assert "ssh-agent" in depends_on, (
        "master must declare 'depends_on: ssh-agent:' in docker-compose.ssh-agent.yml"
    )
    ssh_dep = depends_on["ssh-agent"] or {}
    # required: false may be represented as Python False after YAML parse.
    required = ssh_dep.get("required")
    assert required is False, (
        f"master depends_on ssh-agent must have 'required: false'; got required={required!r}"
    )


def test_sidecar_overlay_master_mounts_ssh_agent_volume_ro() -> None:
    """TC-29: master in the sidecar overlay must mount ssh_agent_sock at /run/ssh-agent ro."""
    doc = _load(SSH_AGENT_FILE)
    master = _services(doc).get("master") or {}
    volumes = master.get("volumes") or []
    # Volume entry may be "ssh_agent_sock:/run/ssh-agent:ro" or similar.
    expected = "ssh_agent_sock:/run/ssh-agent:ro"
    assert any(str(v) == expected for v in volumes), (
        f"master volumes in docker-compose.ssh-agent.yml must include '{expected}'; "
        f"got: {volumes!r}"
    )


# ---------------------------------------------------------------------------
# docker-compose.ssh-agent-legacy.yml — TC-30 through TC-31
# ---------------------------------------------------------------------------


def test_ssh_agent_legacy_overlay_parses_as_valid_yaml() -> None:
    """TC-30: docker-compose.ssh-agent-legacy.yml must be parseable YAML."""
    doc = _load(SSH_AGENT_LEGACY_FILE)
    assert isinstance(doc, dict), "Expected a YAML mapping at top level"


def test_legacy_overlay_mounts_at_canonical_container_path() -> None:
    """TC-31: legacy overlay must mount the socket at the canonical container path.

    The canonical path is /run/ssh-agent/agent.sock (directory + filename),
    not the old /run/ssh-agent.sock (flat file bind).  Legacy operators must
    still work but with the corrected in-container socket path.
    """
    doc = _load(SSH_AGENT_LEGACY_FILE)
    master = _services(doc).get("master") or {}
    volumes = master.get("volumes") or []
    volume_strs = [str(v) for v in volumes]
    assert any(CANONICAL_SOCK in v for v in volume_strs), (
        f"Legacy overlay master volumes must bind to '{CANONICAL_SOCK}'; "
        f"got: {volume_strs!r}"
    )
    assert not any(OLD_SOCK_DOT in v for v in volume_strs), (
        f"Legacy overlay master volumes must not use old '{OLD_SOCK_DOT}' path; "
        f"got: {volume_strs!r}"
    )


# ---------------------------------------------------------------------------
# docker-compose.yml (base) regressions — TC-32 through TC-33
# ---------------------------------------------------------------------------


def test_base_master_no_dev_null_ssh_mount() -> None:
    """TC-32: base docker-compose.yml master must not carry the /dev/null SSH bind.

    The old `${MASTER_SSH_AUTH_SOCK_PATH:-/dev/null}:/run/ssh-agent.sock`
    volume entry pinned the socket inode and fell back to /dev/null when no
    path was configured.  This entry is removed in the new design; sidecar
    and legacy overlays handle SSH explicitly.
    """
    doc = _load(BASE_FILE)
    master = _services(doc).get("master") or {}
    volumes = master.get("volumes") or []
    volume_strs = [str(v) for v in volumes]
    # The /dev/null fallback marker — if this string appears the old mount is still present.
    problematic = [v for v in volume_strs if "/dev/null" in v and "ssh" in v.lower()]
    assert not problematic, (
        f"Base docker-compose.yml still has the /dev/null SSH socket bind: {problematic!r}. "
        "This bind should be removed; SSH is now handled by the sidecar or legacy overlay."
    )


def test_base_master_ssh_auth_sock_is_canonical_path() -> None:
    """TC-33: base docker-compose.yml master SSH_AUTH_SOCK must be the canonical path.

    The old value was '/run/ssh-agent.sock' (flat file path).  The new canonical
    value is '/run/ssh-agent/agent.sock' (directory + filename) so both sidecar
    and legacy modes use the same in-container constant.
    """
    doc = _load(BASE_FILE)
    env = (_services(doc).get("master") or {}).get("environment") or {}
    ssh_auth_sock = str(env.get("SSH_AUTH_SOCK", ""))
    assert ssh_auth_sock == CANONICAL_SOCK, (
        f"Base docker-compose.yml master SSH_AUTH_SOCK must be '{CANONICAL_SOCK}'; "
        f"got {ssh_auth_sock!r}.  "
        f"The old '/run/ssh-agent.sock' and '/ssh-agent' paths are incorrect."
    )


# ---------------------------------------------------------------------------
# scripts/ssh-agent-sidecar.sh — TC-34 through TC-36
# ---------------------------------------------------------------------------


def test_sidecar_script_exists_and_is_executable() -> None:
    """TC-34: scripts/ssh-agent-sidecar.sh must exist and be executable."""
    assert SIDECAR_SCRIPT.is_file(), (
        f"{SIDECAR_SCRIPT} does not exist — the sidecar entrypoint script is missing"
    )
    assert os.access(SIDECAR_SCRIPT, os.X_OK), (
        f"{SIDECAR_SCRIPT} is not executable — "
        "run 'chmod +x scripts/ssh-agent-sidecar.sh' and check Dockerfile COPY"
    )


def test_sidecar_script_uses_explicit_socket_path_flag() -> None:
    """TC-35: sidecar script must invoke ssh-agent with -a <socket-path>.

    Without -a, ssh-agent picks an arbitrary socket path and the volume name
    is non-deterministic.  The design binds to /run/ssh-agent/agent.sock.
    """
    content = SIDECAR_SCRIPT.read_text(encoding="utf-8")
    assert "ssh-agent" in content, "Script must invoke ssh-agent"
    assert "-a" in content, (
        "ssh-agent invocation must include '-a <socket-path>' for a "
        "deterministic socket location; found no '-a' flag in script"
    )


def test_sidecar_script_skips_public_key_files() -> None:
    """TC-36: sidecar script must skip *.pub (and similar) files in the key dir.

    Operators may drop an entire ~/.ssh/-shaped directory into MASTER_SSH_KEY_DIR.
    The script must not attempt to load .pub, known_hosts, config, or
    authorized_keys as private keys (ssh-add would fail or hang).
    """
    content = SIDECAR_SCRIPT.read_text(encoding="utf-8")
    # The design shows an explicit *.pub | known_hosts | config | authorized_keys guard.
    assert "*.pub" in content, (
        "Sidecar script must explicitly skip *.pub files so operators can "
        "drop a whole ~/.ssh/ directory into MASTER_SSH_KEY_DIR"
    )


def test_dockerfile_creates_appuser_owned_ssh_agent_mountpoint() -> None:
    """TC-37: Dockerfile must create /run/ssh-agent owned by appuser.

    A fresh named volume inherits the mountpoint's ownership from the image.
    Without this directive the volume is created root-owned and the appuser
    sidecar cannot bind its socket, so the sidecar crash-loops and master
    skips it as a failed optional dependency.
    """
    dockerfile = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "install -d -o appuser -g appuser /run/ssh-agent" in dockerfile, (
        "Dockerfile no longer pre-creates /run/ssh-agent as appuser — "
        "a fresh ssh_agent_sock volume would be root-owned and the sidecar "
        "could not create its socket"
    )
