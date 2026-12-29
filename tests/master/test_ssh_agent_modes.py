"""
Unit tests for the stable-ssh-agent feature (issue #288).

Covers:
  - MasterSettings.master_ssh_agent_volume load behaviour (TC-01 through TC-03)
  - MasterSettings.effective_ssh_mode for all 4 mode combinations (TC-04 through TC-07)
  - spawn_agent SSH-mode behaviour: sidecar volumes/env, legacy volumes/env,
    off mode, and regression checks that old paths never appear (TC-08 through TC-11)
  - build_spawn_kwargs plumbs ssh_agent_volume (TC-12)
  - MasterService._build_agent_mounts sidecar and legacy paths (TC-13 through TC-14)
  - MasterService._build_agent_env canonical SSH_AUTH_SOCK (TC-15 through TC-16)
  - MasterService._master_git_env canonical path / /ssh-agent regression (TC-17)
"""
from __future__ import annotations

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import docker.errors
import pytest

from src.master.agent_runner import build_spawn_kwargs, spawn_agent
from src.master.config import load_master_settings
from src.master.registry import AgentRegistry
from src.master.service import MasterService


# ---------------------------------------------------------------------------
# Helpers shared by multiple sections
# ---------------------------------------------------------------------------

def _mock_docker_client():
    client = MagicMock()
    client.containers.get.side_effect = docker.errors.NotFound("not found")
    return client


def _load_settings(monkeypatch, **overrides):
    """Load MasterSettings with safe defaults; overrides replace individual vars.

    MASTER_SSH_AGENT_VOLUME is unset unless explicitly provided, so the
    default starting mode is "off".
    """
    defaults = {
        "MASTER_DATA_DIR": "/tmp/test",
        "MASTER_DRY_RUN": "false",
        "MASTER_AGENT_BASE_IMAGE": "img:latest",
        "MASTER_CODEX_AUTH_JSON_PATH": "",
        "MASTER_SSH_AUTH_SOCK_PATH": "",
        "MASTER_SSH_KNOWN_HOSTS_PATH": "",
        "MASTER_GIT_USER_NAME": "",
        "MASTER_GIT_USER_EMAIL": "",
        "MQTT_HOST": "mosquitto",
        "MQTT_PORT": "1883",
        "MASTER_PORT": "8080",
        "CONTAINER_RUNTIME": "docker",
    }
    for k, v in {**defaults, **overrides}.items():
        monkeypatch.setenv(k, v)
    # Ensure MASTER_SSH_AGENT_VOLUME is absent unless the caller set it.
    if "MASTER_SSH_AGENT_VOLUME" not in overrides:
        monkeypatch.delenv("MASTER_SSH_AGENT_VOLUME", raising=False)
    return load_master_settings()


# ---------------------------------------------------------------------------
# TC-01 through TC-03: MasterSettings.master_ssh_agent_volume load
# ---------------------------------------------------------------------------

class TestMasterSshAgentVolumeLoad:

    def test_load_volume_name_from_env(self, monkeypatch):
        """TC-01: MASTER_SSH_AGENT_VOLUME is surfaced as master_ssh_agent_volume."""
        s = _load_settings(monkeypatch, MASTER_SSH_AGENT_VOLUME="my-stack-ssh-agent")
        assert s.master_ssh_agent_volume == "my-stack-ssh-agent"

    def test_volume_name_strips_whitespace(self, monkeypatch):
        """TC-02: Surrounding whitespace is trimmed from MASTER_SSH_AGENT_VOLUME."""
        s = _load_settings(monkeypatch, MASTER_SSH_AGENT_VOLUME="  my-stack-ssh-agent  ")
        assert s.master_ssh_agent_volume == "my-stack-ssh-agent"

    def test_empty_volume_name_becomes_none(self, monkeypatch):
        """TC-03: Empty MASTER_SSH_AGENT_VOLUME normalises to None (off mode)."""
        s = _load_settings(monkeypatch, MASTER_SSH_AGENT_VOLUME="")
        assert s.master_ssh_agent_volume is None

    def test_absent_volume_name_is_none(self, monkeypatch):
        """TC-03b: Absent MASTER_SSH_AGENT_VOLUME is None."""
        s = _load_settings(monkeypatch)
        assert s.master_ssh_agent_volume is None


# ---------------------------------------------------------------------------
# TC-04 through TC-07: MasterSettings.effective_ssh_mode
# ---------------------------------------------------------------------------

class TestEffectiveSshMode:

    def test_sidecar_mode_when_volume_only(self, monkeypatch):
        """TC-04: effective_ssh_mode == "sidecar" when only volume is set."""
        s = _load_settings(
            monkeypatch,
            MASTER_SSH_AGENT_VOLUME="my-vol",
            MASTER_SSH_AUTH_SOCK_PATH="",
        )
        assert s.effective_ssh_mode == "sidecar"

    def test_legacy_mode_when_path_only(self, monkeypatch):
        """TC-05: effective_ssh_mode == "legacy" when only the path is set."""
        s = _load_settings(
            monkeypatch,
            MASTER_SSH_AUTH_SOCK_PATH="/run/user/1000/keyring/ssh",
        )
        assert s.effective_ssh_mode == "legacy"

    def test_sidecar_mode_wins_when_both_set(self, monkeypatch, caplog):
        """TC-06: effective_ssh_mode == "sidecar" and a WARNING is logged when
        both MASTER_SSH_AGENT_VOLUME and MASTER_SSH_AUTH_SOCK_PATH are set."""
        with caplog.at_level(logging.WARNING, logger="src.master.config"):
            s = _load_settings(
                monkeypatch,
                MASTER_SSH_AGENT_VOLUME="my-vol",
                MASTER_SSH_AUTH_SOCK_PATH="/run/user/1000/keyring/ssh",
            )
        assert s.effective_ssh_mode == "sidecar"
        assert any(
            "MASTER_SSH_AUTH_SOCK_PATH" in record.message or
            "deprecated" in record.message.lower() or
            "ignored" in record.message.lower()
            for record in caplog.records
        ), (
            "Expected a WARN log mentioning MASTER_SSH_AUTH_SOCK_PATH when "
            "both volume and path are set; got: "
            + str([r.message for r in caplog.records])
        )

    def test_off_mode_when_neither_set(self, monkeypatch):
        """TC-07: effective_ssh_mode == "off" when neither variable is set."""
        s = _load_settings(monkeypatch)
        assert s.effective_ssh_mode == "off"


# ---------------------------------------------------------------------------
# TC-08 through TC-11: spawn_agent SSH mode behaviour
# ---------------------------------------------------------------------------

def _spawn_kwargs_base():
    """Minimal kwargs for spawn_agent (no SSH)."""
    return dict(
        runtime="docker",
        workspace_id="ws1",
        repo_url="https://github.com/x/y",
        image="img:latest",
        mqtt_host="broker",
        mqtt_port=1883,
        network="codex-slack_internal",
    )


class TestSpawnAgentSshModes:

    def test_sidecar_mode_uses_named_volume_mount(self):
        """TC-08a: sidecar mode → volumes dict entry binds the directory, not a socket file."""
        mock_client = _mock_docker_client()
        with patch("src.master.agent_runner._client", return_value=mock_client):
            spawn_agent(**_spawn_kwargs_base(), ssh_agent_volume="my-stack-ssh-agent")
        _, kwargs = mock_client.containers.run.call_args
        volumes = kwargs["volumes"]
        assert "my-stack-ssh-agent" in volumes, (
            "Expected named volume 'my-stack-ssh-agent' in volumes dict"
        )
        entry = volumes["my-stack-ssh-agent"]
        assert entry["bind"] == "/run/ssh-agent", (
            f"Sidecar volume bind must be the DIRECTORY '/run/ssh-agent'; got {entry['bind']!r}"
        )
        assert entry["mode"] == "ro"

    def test_sidecar_mode_sets_canonical_ssh_auth_sock_env(self):
        """TC-08b: sidecar mode → SSH_AUTH_SOCK env is the canonical path."""
        mock_client = _mock_docker_client()
        with patch("src.master.agent_runner._client", return_value=mock_client):
            spawn_agent(**_spawn_kwargs_base(), ssh_agent_volume="my-stack-ssh-agent")
        _, kwargs = mock_client.containers.run.call_args
        assert kwargs["environment"]["SSH_AUTH_SOCK"] == "/run/ssh-agent/agent.sock"

    def test_legacy_mode_binds_socket_file_at_canonical_container_path(self):
        """TC-09a: legacy mode → socket file bound at /run/ssh-agent/agent.sock (not the old .sock path)."""
        mock_client = _mock_docker_client()
        with patch("src.master.agent_runner._client", return_value=mock_client):
            spawn_agent(
                **_spawn_kwargs_base(),
                ssh_auth_sock_path="/run/user/1000/keyring/ssh",
            )
        _, kwargs = mock_client.containers.run.call_args
        volumes = kwargs["volumes"]
        host_path = "/run/user/1000/keyring/ssh"
        assert host_path in volumes, f"Host socket path {host_path!r} not in volumes"
        entry = volumes[host_path]
        assert entry["bind"] == "/run/ssh-agent/agent.sock", (
            f"Legacy bind must be '/run/ssh-agent/agent.sock'; got {entry['bind']!r}"
        )

    def test_legacy_mode_sets_canonical_ssh_auth_sock_env(self):
        """TC-09b: legacy mode → SSH_AUTH_SOCK env is the canonical path."""
        mock_client = _mock_docker_client()
        with patch("src.master.agent_runner._client", return_value=mock_client):
            spawn_agent(
                **_spawn_kwargs_base(),
                ssh_auth_sock_path="/run/user/1000/keyring/ssh",
            )
        _, kwargs = mock_client.containers.run.call_args
        assert kwargs["environment"]["SSH_AUTH_SOCK"] == "/run/ssh-agent/agent.sock"

    def test_off_mode_does_not_set_ssh_auth_sock(self):
        """TC-10: off mode → SSH_AUTH_SOCK not present in environment."""
        mock_client = _mock_docker_client()
        with patch("src.master.agent_runner._client", return_value=mock_client):
            spawn_agent(**_spawn_kwargs_base())
        _, kwargs = mock_client.containers.run.call_args
        assert "SSH_AUTH_SOCK" not in kwargs["environment"], (
            "SSH_AUTH_SOCK must not be set in off mode"
        )

    def test_sidecar_old_socket_path_never_appears(self):
        """TC-11a: sidecar mode — old /run/ssh-agent.sock path must not appear."""
        mock_client = _mock_docker_client()
        with patch("src.master.agent_runner._client", return_value=mock_client):
            spawn_agent(**_spawn_kwargs_base(), ssh_agent_volume="my-vol")
        _, kwargs = mock_client.containers.run.call_args
        env = kwargs["environment"]
        volumes = kwargs["volumes"]
        for key, entry in volumes.items():
            assert "/run/ssh-agent.sock" not in str(entry.get("bind", "")), (
                f"Old /run/ssh-agent.sock bind appeared in sidecar volume entry: {entry}"
            )
        assert env.get("SSH_AUTH_SOCK", "") != "/run/ssh-agent.sock"

    def test_legacy_old_socket_path_never_appears(self):
        """TC-11b: legacy mode — old /run/ssh-agent.sock path must not appear."""
        mock_client = _mock_docker_client()
        with patch("src.master.agent_runner._client", return_value=mock_client):
            spawn_agent(
                **_spawn_kwargs_base(),
                ssh_auth_sock_path="/run/user/1000/keyring/ssh",
            )
        _, kwargs = mock_client.containers.run.call_args
        env = kwargs["environment"]
        volumes = kwargs["volumes"]
        for key, entry in volumes.items():
            assert "/run/ssh-agent.sock" not in str(entry.get("bind", "")), (
                f"Old /run/ssh-agent.sock bind appeared in legacy volume entry: {entry}"
            )
        assert env.get("SSH_AUTH_SOCK", "") != "/run/ssh-agent.sock", (
            "SSH_AUTH_SOCK must not be the old '/run/ssh-agent.sock' in legacy mode"
        )

    def test_sidecar_slash_ssh_agent_never_appears(self):
        """TC-11c: sidecar mode — /ssh-agent (master-git typo) must not appear in env."""
        mock_client = _mock_docker_client()
        with patch("src.master.agent_runner._client", return_value=mock_client):
            spawn_agent(**_spawn_kwargs_base(), ssh_agent_volume="my-vol")
        _, kwargs = mock_client.containers.run.call_args
        env = kwargs["environment"]
        assert env.get("SSH_AUTH_SOCK", "") != "/ssh-agent", (
            "SSH_AUTH_SOCK must not be the old '/ssh-agent' typo"
        )


# ---------------------------------------------------------------------------
# TC-12: build_spawn_kwargs plumbs ssh_agent_volume
# ---------------------------------------------------------------------------

class TestBuildSpawnKwargs:

    def _make_settings(self, *, master_ssh_agent_volume=None):
        return SimpleNamespace(
            container_runtime="docker",
            agent_base_image="codex-slack-master:latest",
            mqtt_host="mosquitto",
            mqtt_port=1883,
            agent_network="codex-slack_internal",
            claude_code_oauth_token=None,
            anthropic_api_key=None,
            openai_api_key=None,
            gh_token="gh-tok",
            agent_ssh_auth_sock_path=None,
            agent_ssh_known_hosts_path=None,
            dry_run=False,
            master_url="http://master:8080",
            agent_mem_limit="",
            master_ssh_agent_volume=master_ssh_agent_volume,
        )

    def test_volume_name_is_plumbed_when_set(self):
        """TC-12a: build_spawn_kwargs includes ssh_agent_volume when volume is configured."""
        settings = self._make_settings(master_ssh_agent_volume="my-stack-ssh-agent")
        with patch("src.master.runtime_config.load_agent_env", return_value={}):
            kwargs = build_spawn_kwargs(
                settings=settings, db_path=":memory:", workspace_id="ws1",
                repo_url="https://github.com/x/y",
            )
        assert "ssh_agent_volume" in kwargs, (
            "build_spawn_kwargs must include 'ssh_agent_volume' key"
        )
        assert kwargs["ssh_agent_volume"] == "my-stack-ssh-agent"

    def test_volume_name_is_none_when_off(self):
        """TC-12b: build_spawn_kwargs has ssh_agent_volume=None when no volume configured."""
        settings = self._make_settings(master_ssh_agent_volume=None)
        with patch("src.master.runtime_config.load_agent_env", return_value={}):
            kwargs = build_spawn_kwargs(
                settings=settings, db_path=":memory:", workspace_id="ws1",
                repo_url="https://github.com/x/y",
            )
        assert kwargs.get("ssh_agent_volume") is None

    def test_resulting_kwargs_are_consumable_by_spawn_agent_sidecar(self):
        """TC-12c: kwargs returned with volume set can be passed directly to spawn_agent."""
        settings = self._make_settings(master_ssh_agent_volume="my-vol")
        with patch("src.master.runtime_config.load_agent_env", return_value={}):
            kwargs = build_spawn_kwargs(
                settings=settings, db_path=":memory:", workspace_id="ws2",
                repo_url="https://github.com/x/y",
            )
        mock_client = _mock_docker_client()
        with patch("src.master.agent_runner._client", return_value=mock_client):
            spawn_agent(**kwargs)
        mock_client.containers.run.assert_called_once()


# ---------------------------------------------------------------------------
# TC-13 through TC-17: MasterService mount/env behaviour
# ---------------------------------------------------------------------------

class FakeRuntime:
    def __init__(self):
        self.calls: list = []
        self.inspect_result = {"Name": "agent", "State": "running"}

    def pull_image(self, image):
        self.calls.append(("pull_image", image))

    def build_image(self, *, name, repo_path, context_rel, dockerfile_rel):
        self.calls.append(("build_image", name))
        return f"codex-agent-{name}:latest"

    def create_or_update_agent(self, *, container_name, image, repo_volume,
                                env=None, mounts=None):
        self.calls.append(("create_or_update_agent", {
            "container_name": container_name, "image": image,
            "env": env or {}, "mounts": mounts or [],
        }))

    def start_agent(self, name):
        self.calls.append(("start_agent", name))

    def stop_agent(self, name):
        self.calls.append(("stop_agent", name))

    def remove_agent(self, name):
        self.calls.append(("remove_agent", name))

    def refresh_agent_auth(self, *, volume_name, host_auth_path):
        self.calls.append(("refresh_agent_auth", {}))

    def inspect_agent(self, name):
        self.calls.append(("inspect_agent", name))
        if self.inspect_result is None:
            return None
        payload = dict(self.inspect_result)
        payload["Name"] = name
        return payload

    def tail_logs(self, name, lines):
        self.calls.append(("tail_logs", name))
        return ""


def _start_agent_mounts_and_env(tmp_path, service):
    """Helper: load + start an agent via service, return (mounts, env) from runtime call."""
    registry = AgentRegistry(tmp_path / "agents.json")
    runtime = FakeRuntime()

    full_service = service(registry=registry, runtime=runtime)
    repo = tmp_path / "repo"
    repo.mkdir()
    load = full_service.load_agent(name="test-agent", repo_path=str(repo), channel_id="C123")
    assert load.ok, f"load_agent failed: {load.message}"
    start = full_service.start_agent(name="test-agent")
    assert start.ok, f"start_agent failed: {start.message}"

    create_call = next(c for c in runtime.calls if c[0] == "create_or_update_agent")
    return create_call[1]["mounts"], create_call[1]["env"]


class TestMasterServiceSshModes:

    def test_build_agent_mounts_sidecar_volume_string(self, tmp_path):
        """TC-13: sidecar mode → agent mount is '<volume>:/run/ssh-agent:ro'."""
        def make_service(registry, runtime):
            return MasterService(
                registry=registry,
                runtime=runtime,
                agent_ssh_agent_volume="my-stack-ssh-agent",
            )
        mounts, _ = _start_agent_mounts_and_env(tmp_path, make_service)
        assert "my-stack-ssh-agent:/run/ssh-agent:ro" in mounts, (
            f"Sidecar mount not found in {mounts!r}"
        )

    def test_build_agent_mounts_legacy_canonical_path(self, tmp_path):
        """TC-14: legacy mode → agent mount binds at /run/ssh-agent/agent.sock."""
        def make_service(registry, runtime):
            return MasterService(
                registry=registry,
                runtime=runtime,
                agent_ssh_auth_sock_path="/run/user/1000/keyring/ssh",
            )
        mounts, _ = _start_agent_mounts_and_env(tmp_path, make_service)
        assert any("/run/ssh-agent/agent.sock" in m for m in mounts), (
            f"Expected /run/ssh-agent/agent.sock in legacy mounts; got {mounts!r}"
        )

    def test_build_agent_mounts_legacy_old_path_absent(self, tmp_path):
        """TC-14b: legacy mode → old /run/ssh-agent.sock must not appear in mounts."""
        def make_service(registry, runtime):
            return MasterService(
                registry=registry,
                runtime=runtime,
                agent_ssh_auth_sock_path="/run/user/1000/keyring/ssh",
            )
        mounts, _ = _start_agent_mounts_and_env(tmp_path, make_service)
        assert not any("/run/ssh-agent.sock" in m for m in mounts), (
            f"Old /run/ssh-agent.sock appeared in legacy mounts: {mounts!r}"
        )

    def test_build_agent_env_sidecar_canonical_ssh_auth_sock(self, tmp_path):
        """TC-15: sidecar mode → agent env SSH_AUTH_SOCK is the canonical path."""
        def make_service(registry, runtime):
            return MasterService(
                registry=registry,
                runtime=runtime,
                agent_ssh_agent_volume="my-stack-ssh-agent",
            )
        _, env = _start_agent_mounts_and_env(tmp_path, make_service)
        assert env.get("SSH_AUTH_SOCK") == "/run/ssh-agent/agent.sock", (
            f"Sidecar agent env SSH_AUTH_SOCK should be '/run/ssh-agent/agent.sock'; got {env.get('SSH_AUTH_SOCK')!r}"
        )

    def test_build_agent_env_legacy_canonical_ssh_auth_sock(self, tmp_path):
        """TC-16: legacy mode → agent env SSH_AUTH_SOCK is the canonical path."""
        def make_service(registry, runtime):
            return MasterService(
                registry=registry,
                runtime=runtime,
                agent_ssh_auth_sock_path="/run/user/1000/keyring/ssh",
            )
        _, env = _start_agent_mounts_and_env(tmp_path, make_service)
        assert env.get("SSH_AUTH_SOCK") == "/run/ssh-agent/agent.sock", (
            f"Legacy agent env SSH_AUTH_SOCK should be '/run/ssh-agent/agent.sock'; got {env.get('SSH_AUTH_SOCK')!r}"
        )

    def test_build_agent_env_legacy_old_path_absent(self, tmp_path):
        """TC-16b: legacy mode → old /run/ssh-agent.sock must not appear in agent env."""
        def make_service(registry, runtime):
            return MasterService(
                registry=registry,
                runtime=runtime,
                agent_ssh_auth_sock_path="/run/user/1000/keyring/ssh",
            )
        _, env = _start_agent_mounts_and_env(tmp_path, make_service)
        assert env.get("SSH_AUTH_SOCK") != "/run/ssh-agent.sock", (
            "Agent env SSH_AUTH_SOCK must not be the old '/run/ssh-agent.sock'"
        )

    def test_master_git_env_legacy_canonical_path(self, tmp_path, monkeypatch):
        """TC-17a: _master_git_env returns canonical /run/ssh-agent/agent.sock for legacy mode.

        This is the direct regression for the /ssh-agent typo at service.py:581.
        """
        monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
        registry = AgentRegistry(tmp_path / "agents.json")
        runtime = FakeRuntime()
        service = MasterService(
            registry=registry,
            runtime=runtime,
            agent_ssh_auth_sock_path="/run/user/1000/keyring/ssh",
        )
        env = service._master_git_env()
        assert env.get("SSH_AUTH_SOCK") == "/run/ssh-agent/agent.sock", (
            f"_master_git_env must set SSH_AUTH_SOCK to '/run/ssh-agent/agent.sock'; "
            f"got {env.get('SSH_AUTH_SOCK')!r}"
        )

    def test_master_git_env_old_slash_ssh_agent_never_appears(self, tmp_path, monkeypatch):
        """TC-17b: /ssh-agent typo must NEVER appear in _master_git_env output.

        Regression test: the old code set SSH_AUTH_SOCK=/ssh-agent which
        is a non-existent path in-container.
        """
        monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
        registry = AgentRegistry(tmp_path / "agents.json")
        runtime = FakeRuntime()
        service = MasterService(
            registry=registry,
            runtime=runtime,
            agent_ssh_auth_sock_path="/run/user/1000/keyring/ssh",
        )
        env = service._master_git_env()
        ssh_sock_value = env.get("SSH_AUTH_SOCK", "")
        assert ssh_sock_value != "/ssh-agent", (
            "_master_git_env still returns the old /ssh-agent path — "
            "this is the bug reported in service.py:581"
        )

    def test_master_git_env_sidecar_canonical_path(self, tmp_path, monkeypatch):
        """TC-17c: _master_git_env returns canonical path in sidecar mode.

        In sidecar mode the compose env already sets SSH_AUTH_SOCK=
        /run/ssh-agent/agent.sock; this test verifies the method does not
        override it with an incorrect value.
        """
        # Simulate what compose sets in the master container's environment.
        monkeypatch.setenv("SSH_AUTH_SOCK", "/run/ssh-agent/agent.sock")
        registry = AgentRegistry(tmp_path / "agents.json")
        runtime = FakeRuntime()
        service = MasterService(
            registry=registry,
            runtime=runtime,
            agent_ssh_agent_volume="my-stack-ssh-agent",
        )
        env = service._master_git_env()
        # The canonical path must be preserved; /ssh-agent and /run/ssh-agent.sock must not appear.
        assert env.get("SSH_AUTH_SOCK") == "/run/ssh-agent/agent.sock", (
            f"_master_git_env must not clobber canonical SSH_AUTH_SOCK; got {env.get('SSH_AUTH_SOCK')!r}"
        )
