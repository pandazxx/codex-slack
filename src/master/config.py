from __future__ import annotations

import logging
import os
from dataclasses import dataclass

LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True)
class MasterSettings:
    data_dir: str
    dry_run: bool
    agent_base_image: str
    agent_network: str
    agent_codex_auth_json_path: str | None
    agent_ssh_auth_sock_path: str | None
    agent_ssh_known_hosts_path: str | None
    git_user_name: str | None
    git_user_email: str | None
    claude_code_oauth_token: str | None
    anthropic_api_key: str | None
    openai_api_key: str | None
    gh_token: str | None
    mqtt_host: str
    mqtt_port: int
    master_port: int
    container_runtime: str
    attachment_max_size_mb: int = 20
    attachment_data_dir: str = ""
    master_url: str = "http://master:8080"
    agent_idle_timeout_seconds: int = 3600
    agent_auth_refresh_interval_seconds: int = 43200
    agent_mem_limit: str = "1g"
    master_public_url: str = ""
    notify_discord_webhook_url: str = ""
    notify_telegram_bot_token: str = ""
    notify_telegram_chat_id: str = ""
    notify_preview_chars: int = 200
    master_ssh_agent_volume: str | None = None

    @property
    def attachment_max_size_bytes(self) -> int:
        return self.attachment_max_size_mb * 1024 * 1024

    def effective_attachment_data_dir(self) -> str:
        return self.attachment_data_dir or f"{self.data_dir}/attachments"

    @property
    def effective_ssh_mode(self) -> str:
        """Return the active SSH wiring mode: 'sidecar', 'legacy', or 'off'.

        'sidecar' — MASTER_SSH_AGENT_VOLUME is set; the named-volume socket
            is shared with master and all spawned agents (the new, stable mode).
        'legacy'  — Only MASTER_SSH_AUTH_SOCK_PATH is set; a host socket file
            is bind-mounted directly (deprecated; subject to stale-inode bug).
        'off'     — No SSH source configured; agents use GH_TOKEN.
        When both variables are set, sidecar wins and legacy is ignored.
        """
        if self.master_ssh_agent_volume:
            return "sidecar"
        if self.agent_ssh_auth_sock_path:
            return "legacy"
        return "off"


def _parse_bool(raw_value: str) -> bool:
    return raw_value.strip().lower() in {"1", "true", "yes", "on"}


def _log_env(name: str, value: str | None) -> None:
    if value is None:
        LOGGER.info("master.env %s=<not set> (using default)", name)
    else:
        LOGGER.info("master.env %s=%r", name, value)


def load_master_settings() -> MasterSettings:
    LOGGER.info("master.env_load start")

    data_dir = os.getenv("MASTER_DATA_DIR", "/opt/codex-slack/data/master").strip()
    _log_env("MASTER_DATA_DIR", os.getenv("MASTER_DATA_DIR"))

    dry_run = _parse_bool(os.getenv("MASTER_DRY_RUN", "false"))
    _log_env("MASTER_DRY_RUN", os.getenv("MASTER_DRY_RUN"))

    agent_base_image = (
        os.getenv("MASTER_AGENT_BASE_IMAGE", "").strip()
        or os.getenv("MASTER_RUNTIME_IMAGE", "").strip()
        or "codex-slack-master:latest"
    )
    _log_env("MASTER_AGENT_BASE_IMAGE", os.getenv("MASTER_AGENT_BASE_IMAGE"))
    _log_env("MASTER_RUNTIME_IMAGE", os.getenv("MASTER_RUNTIME_IMAGE"))

    agent_network = os.getenv("MASTER_AGENT_NETWORK", "codex-slack_internal").strip() or "codex-slack_internal"
    _log_env("MASTER_AGENT_NETWORK", os.getenv("MASTER_AGENT_NETWORK"))

    agent_codex_auth_json_path = os.getenv("MASTER_CODEX_AUTH_JSON_PATH", "").strip() or None
    _log_env("MASTER_CODEX_AUTH_JSON_PATH", os.getenv("MASTER_CODEX_AUTH_JSON_PATH"))

    agent_ssh_auth_sock_path = os.getenv("MASTER_SSH_AUTH_SOCK_PATH", "").strip() or None
    _log_env("MASTER_SSH_AUTH_SOCK_PATH", os.getenv("MASTER_SSH_AUTH_SOCK_PATH"))

    master_ssh_agent_volume = os.getenv("MASTER_SSH_AGENT_VOLUME", "").strip() or None
    _log_env("MASTER_SSH_AGENT_VOLUME", os.getenv("MASTER_SSH_AGENT_VOLUME"))

    agent_ssh_known_hosts_path = os.getenv("MASTER_SSH_KNOWN_HOSTS_PATH", "").strip() or None
    _log_env("MASTER_SSH_KNOWN_HOSTS_PATH", os.getenv("MASTER_SSH_KNOWN_HOSTS_PATH"))

    git_user_name = os.getenv("MASTER_GIT_USER_NAME", "").strip() or None
    _log_env("MASTER_GIT_USER_NAME", os.getenv("MASTER_GIT_USER_NAME"))

    git_user_email = os.getenv("MASTER_GIT_USER_EMAIL", "").strip() or None
    _log_env("MASTER_GIT_USER_EMAIL", os.getenv("MASTER_GIT_USER_EMAIL"))

    claude_code_oauth_token = os.getenv("CLAUDE_CODE_OAUTH_TOKEN", "").strip() or None
    _log_env("CLAUDE_CODE_OAUTH_TOKEN", "<redacted>" if os.getenv("CLAUDE_CODE_OAUTH_TOKEN") else None)

    anthropic_api_key = os.getenv("ANTHROPIC_API_KEY", "").strip() or None
    _log_env("ANTHROPIC_API_KEY", "<redacted>" if os.getenv("ANTHROPIC_API_KEY") else None)

    openai_api_key = os.getenv("OPENAI_API_KEY", "").strip() or None
    _log_env("OPENAI_API_KEY", "<redacted>" if os.getenv("OPENAI_API_KEY") else None)

    gh_token = os.getenv("GH_TOKEN", "").strip() or None
    _log_env("GH_TOKEN", "<redacted>" if os.getenv("GH_TOKEN") else None)

    mqtt_host = os.getenv("MQTT_HOST", "mosquitto").strip() or "mosquitto"
    _log_env("MQTT_HOST", os.getenv("MQTT_HOST"))

    raw_mqtt_port = os.getenv("MQTT_PORT", "1883").strip()
    _log_env("MQTT_PORT", os.getenv("MQTT_PORT"))
    mqtt_port = int(raw_mqtt_port) if raw_mqtt_port else 1883

    raw_master_port = os.getenv("MASTER_PORT", "8080").strip()
    _log_env("MASTER_PORT", os.getenv("MASTER_PORT"))
    master_port = int(raw_master_port) if raw_master_port else 8080

    container_runtime = os.getenv("CONTAINER_RUNTIME", "docker").strip().lower() or "docker"
    _log_env("CONTAINER_RUNTIME", os.getenv("CONTAINER_RUNTIME"))
    if container_runtime != "docker":
        raise ValueError(f"CONTAINER_RUNTIME must be 'docker', got: {container_runtime!r}")

    raw_attachment_max_size_mb = os.getenv("ATTACHMENT_MAX_SIZE_MB", "20").strip()
    _log_env("ATTACHMENT_MAX_SIZE_MB", os.getenv("ATTACHMENT_MAX_SIZE_MB"))
    attachment_max_size_mb = int(raw_attachment_max_size_mb) if raw_attachment_max_size_mb else 20

    attachment_data_dir = os.getenv("ATTACHMENT_DATA_DIR", "").strip()
    _log_env("ATTACHMENT_DATA_DIR", os.getenv("ATTACHMENT_DATA_DIR"))

    master_url = os.getenv("MASTER_URL", "http://master:8080").strip() or "http://master:8080"
    _log_env("MASTER_URL", os.getenv("MASTER_URL"))

    agent_idle_timeout_seconds = int(os.getenv("AGENT_IDLE_TIMEOUT_SECONDS", "3600") or "3600")
    _log_env("AGENT_IDLE_TIMEOUT_SECONDS", os.getenv("AGENT_IDLE_TIMEOUT_SECONDS"))

    agent_auth_refresh_interval_seconds = int(os.getenv("AGENT_AUTH_REFRESH_INTERVAL_SECONDS", "43200") or "43200")
    _log_env("AGENT_AUTH_REFRESH_INTERVAL_SECONDS", os.getenv("AGENT_AUTH_REFRESH_INTERVAL_SECONDS"))

    # Empty string disables the limit (no --memory flag passed). Default 1g
    # gives OOM visibility on this host class without over-tightening.
    agent_mem_limit = os.getenv("MASTER_AGENT_MEM_LIMIT", "1g").strip()
    _log_env("MASTER_AGENT_MEM_LIMIT", os.getenv("MASTER_AGENT_MEM_LIMIT"))

    master_public_url = os.getenv("MASTER_PUBLIC_URL", "").strip()
    _log_env("MASTER_PUBLIC_URL", os.getenv("MASTER_PUBLIC_URL"))

    notify_discord_webhook_url = os.getenv("MASTER_NOTIFY_DISCORD_WEBHOOK_URL", "").strip()
    _log_env("MASTER_NOTIFY_DISCORD_WEBHOOK_URL", "<redacted>" if os.getenv("MASTER_NOTIFY_DISCORD_WEBHOOK_URL") else None)

    notify_telegram_bot_token = os.getenv("MASTER_NOTIFY_TELEGRAM_BOT_TOKEN", "").strip()
    _log_env("MASTER_NOTIFY_TELEGRAM_BOT_TOKEN", "<redacted>" if os.getenv("MASTER_NOTIFY_TELEGRAM_BOT_TOKEN") else None)

    notify_telegram_chat_id = os.getenv("MASTER_NOTIFY_TELEGRAM_CHAT_ID", "").strip()
    _log_env("MASTER_NOTIFY_TELEGRAM_CHAT_ID", os.getenv("MASTER_NOTIFY_TELEGRAM_CHAT_ID"))

    raw_notify_preview_chars = os.getenv("MASTER_NOTIFY_PREVIEW_CHARS", "200").strip()
    _log_env("MASTER_NOTIFY_PREVIEW_CHARS", os.getenv("MASTER_NOTIFY_PREVIEW_CHARS"))
    notify_preview_chars = int(raw_notify_preview_chars) if raw_notify_preview_chars else 200

    settings = MasterSettings(
        data_dir=data_dir,
        dry_run=dry_run,
        agent_base_image=agent_base_image,
        agent_network=agent_network,
        agent_codex_auth_json_path=agent_codex_auth_json_path,
        agent_ssh_auth_sock_path=agent_ssh_auth_sock_path,
        agent_ssh_known_hosts_path=agent_ssh_known_hosts_path,
        git_user_name=git_user_name,
        git_user_email=git_user_email,
        claude_code_oauth_token=claude_code_oauth_token,
        anthropic_api_key=anthropic_api_key,
        openai_api_key=openai_api_key,
        gh_token=gh_token,
        mqtt_host=mqtt_host,
        mqtt_port=mqtt_port,
        master_port=master_port,
        container_runtime=container_runtime,
        attachment_max_size_mb=attachment_max_size_mb,
        attachment_data_dir=attachment_data_dir,
        master_url=master_url,
        agent_idle_timeout_seconds=agent_idle_timeout_seconds,
        agent_auth_refresh_interval_seconds=agent_auth_refresh_interval_seconds,
        agent_mem_limit=agent_mem_limit,
        master_public_url=master_public_url,
        notify_discord_webhook_url=notify_discord_webhook_url,
        notify_telegram_bot_token=notify_telegram_bot_token,
        notify_telegram_chat_id=notify_telegram_chat_id,
        notify_preview_chars=notify_preview_chars,
        master_ssh_agent_volume=master_ssh_agent_volume,
    )

    if settings.effective_ssh_mode == "sidecar" and agent_ssh_auth_sock_path:
        LOGGER.warning(
            "master.ssh_mode=sidecar MASTER_SSH_AUTH_SOCK_PATH=%s is set but ignored "
            "(sidecar mode takes precedence via MASTER_SSH_AGENT_VOLUME)",
            agent_ssh_auth_sock_path,
        )
    elif settings.effective_ssh_mode == "legacy":
        LOGGER.warning(
            "master.ssh_mode=legacy (MASTER_SSH_AUTH_SOCK_PATH) is deprecated and subject "
            "to the stale-inode bug. Migrate to MASTER_SSH_KEY_DIR + ssh-agent sidecar. "
            "See docs/design/stable-ssh-agent.md."
        )

    LOGGER.info(
        "master.env_load done data_dir=%s dry_run=%s mqtt=%s:%s runtime=%s master_url=%s ssh_mode=%s",
        data_dir, dry_run, mqtt_host, mqtt_port, container_runtime, master_url,
        settings.effective_ssh_mode,
    )

    return settings
