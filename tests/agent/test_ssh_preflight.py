"""
Unit tests for the bounded-retry socket-wait logic added to stage_preflight
as part of the stable-ssh-agent feature (issue #288).

The sidecar container may not have created the socket yet when a sibling
agent starts.  The fix adds a bounded retry (5 × 1s) before falling back
to the GH-token check.

Covers TC-18 through TC-22 from docs/test-plans/stable-ssh-agent.md.

time.sleep is monkeypatched so the tests run at unit-test speed.
"""
from __future__ import annotations

import time

import pytest

from src.agent.worker import AgentInitError, WorkerSettings, stage_preflight


def _settings(tmp_path):
    """Minimal WorkerSettings for preflight tests."""
    return WorkerSettings(
        workspace_path=str(tmp_path / "workspace"),
        repo_url="unused",
        repo_ref="main",
        repo_dir_name="repo",
        status_file=str(tmp_path / "status.json"),
        codex_home=str(tmp_path / "codex"),
        ready_poll_seconds=0.1,
    )


class TestWorkerPreflightSshRetry:

    def test_socket_exists_immediately_no_sleep_needed(self, tmp_path, monkeypatch):
        """TC-18: SSH_AUTH_SOCK set, socket file already exists → preflight passes
        without calling time.sleep (no retry needed).
        """
        socket_path = tmp_path / "agent.sock"
        socket_path.touch()
        monkeypatch.setenv("SSH_AUTH_SOCK", str(socket_path))
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.delenv("GH_TOKEN_FILE", raising=False)

        sleep_calls: list[float] = []
        monkeypatch.setattr(time, "sleep", lambda s: sleep_calls.append(s))

        stage_preflight(_settings(tmp_path))
        # Socket was present immediately; no sleep should have been needed.
        assert sleep_calls == [], (
            f"time.sleep called {len(sleep_calls)} time(s) even though socket existed immediately"
        )

    def test_socket_appears_during_retry_window(self, tmp_path, monkeypatch):
        """TC-19: SSH_AUTH_SOCK set, socket missing at first but appears on 3rd try → pass.

        time.sleep is replaced with a side-effect that creates the socket file
        after the second call, simulating the sidecar startup race.
        """
        socket_path = tmp_path / "agent.sock"
        monkeypatch.setenv("SSH_AUTH_SOCK", str(socket_path))
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.delenv("GH_TOKEN_FILE", raising=False)

        sleep_count = []

        def fake_sleep(s):
            sleep_count.append(s)
            if len(sleep_count) >= 2:
                socket_path.touch()

        monkeypatch.setattr(time, "sleep", fake_sleep)

        # Should complete without raising — socket appears on the 3rd check.
        stage_preflight(_settings(tmp_path))
        assert len(sleep_count) >= 2, (
            "Expected at least 2 sleep calls before socket appeared"
        )

    def test_socket_never_appears_gh_token_fallback_passes(self, tmp_path, monkeypatch):
        """TC-20: SSH_AUTH_SOCK set, socket never appears, GH_TOKEN set → pass via fallback."""
        socket_path = tmp_path / "nonexistent.sock"
        monkeypatch.setenv("SSH_AUTH_SOCK", str(socket_path))
        monkeypatch.setenv("GH_TOKEN", "valid-gh-token")
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.delenv("GH_TOKEN_FILE", raising=False)

        monkeypatch.setattr(time, "sleep", lambda _s: None)

        # GH_TOKEN fallback must save us after all socket retries are exhausted.
        stage_preflight(_settings(tmp_path))

    def test_socket_never_appears_no_gh_token_raises(self, tmp_path, monkeypatch):
        """TC-21: SSH_AUTH_SOCK set, socket never appears, no GH_TOKEN → AgentInitError.

        After all bounded retries are exhausted and no GH token is available,
        the preflight must raise AgentInitError (same as the current no-auth-source case).
        """
        socket_path = tmp_path / "nonexistent.sock"
        monkeypatch.setenv("SSH_AUTH_SOCK", str(socket_path))
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.delenv("GH_TOKEN_FILE", raising=False)

        monkeypatch.setattr(time, "sleep", lambda _s: None)

        with pytest.raises(AgentInitError):
            stage_preflight(_settings(tmp_path))

    def test_unset_ssh_auth_sock_does_not_trigger_retries(self, tmp_path, monkeypatch):
        """TC-22: SSH_AUTH_SOCK unset → time.sleep is never called, GH_TOKEN path is immediate.

        The bounded retry exists only to handle the sidecar startup race; it
        must not activate when no SSH is configured.
        """
        monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
        monkeypatch.setenv("GH_TOKEN", "valid-gh-token")
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.delenv("GH_TOKEN_FILE", raising=False)

        sleep_calls: list[float] = []
        monkeypatch.setattr(time, "sleep", lambda s: sleep_calls.append(s))

        stage_preflight(_settings(tmp_path))
        assert sleep_calls == [], (
            f"time.sleep was called {len(sleep_calls)} time(s) with SSH_AUTH_SOCK unset — "
            "retries must not fire when no SSH is configured"
        )

    def test_retry_is_bounded(self, tmp_path, monkeypatch):
        """TC-21b: Retry loop must be bounded — no more than 5 sleeps when socket never appears.

        This guards against an infinite loop regression.  GH_TOKEN is NOT set
        so we expect an AgentInitError; we also assert sleep was called at most 5 times.
        """
        socket_path = tmp_path / "nonexistent.sock"
        monkeypatch.setenv("SSH_AUTH_SOCK", str(socket_path))
        monkeypatch.delenv("GH_TOKEN", raising=False)
        monkeypatch.delenv("GITHUB_TOKEN", raising=False)
        monkeypatch.delenv("GH_TOKEN_FILE", raising=False)

        sleep_calls: list[float] = []
        monkeypatch.setattr(time, "sleep", lambda s: sleep_calls.append(s))

        with pytest.raises(AgentInitError):
            stage_preflight(_settings(tmp_path))

        assert len(sleep_calls) <= 5, (
            f"Retry loop exceeded 5 sleeps (got {len(sleep_calls)}) — "
            "the bounded retry must cap at 5 × 1s"
        )
