#!/usr/bin/env bash
# Sourced by justfile recipes — not run directly. Resolves which SSH compose
# overlay (if any) to include and exports the variables the overlay needs.
#
# Call order relative to .sre/db-env.sh:
#   source "${PROJECT_ROOT}/.sre/db-env.sh" && sre_db_env_dev  (or sre_db_env_singleton)
#   export MASTER_SSH_AGENT_VOLUME="<branch-or-singleton-name>"
#   source "${PROJECT_ROOT}/.sre/ssh-env.sh" && sre_ssh_env "$PROJECT_ROOT"
#
# Sets and exports SSH_OVERLAY_FILE (absolute path to the overlay, or empty).
# Recipes append to their compose file lists with the conditional expansion:
#   ${SSH_OVERLAY_FILE:+-f "$SSH_OVERLAY_FILE"}
# or for array-style recipes:
#   [ -n "${SSH_OVERLAY_FILE:-}" ] && COMPOSE_FILES+=(-f "$SSH_OVERLAY_FILE")

_sre_ssh_blank() { [[ -z "${1//[[:space:]]/}" ]]; }

sre_ssh_env() {
    local project_root="$1"
    if ! _sre_ssh_blank "${MASTER_SSH_KEY_DIR:-}"; then
        # Sidecar mode: host key directory is configured. Start the sidecar
        # service and share its socket via a named Docker volume.
        export MASTER_SSH_KEY_DIR
        export MASTER_SSH_AGENT_VOLUME
        # Append to whatever profiles sre_db_env_* already set.
        COMPOSE_PROFILES="${COMPOSE_PROFILES:+${COMPOSE_PROFILES},}ssh-agent"
        export COMPOSE_PROFILES
        export SSH_OVERLAY_FILE="${project_root}/docker-compose.ssh-agent.yml"
    elif ! _sre_ssh_blank "${MASTER_SSH_AUTH_SOCK_PATH:-}"; then
        # Legacy mode: bind-mount a host socket file. Deprecated; subject to
        # the stale-inode bug described in docs/design/stable-ssh-agent.md.
        export MASTER_SSH_AUTH_SOCK_PATH
        export SSH_OVERLAY_FILE="${project_root}/docker-compose.ssh-agent-legacy.yml"
    else
        # No SSH configured; master falls back to GH_TOKEN for HTTPS clones.
        export SSH_OVERLAY_FILE=""
    fi
}
