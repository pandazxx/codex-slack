#!/usr/bin/env bash
# Sidecar entrypoint: starts ssh-agent on a named-volume socket and loads
# private keys from SSH_AGENT_KEY_DIR. The container waits on the agent PID
# so compose restart: unless-stopped re-runs this script on failure, keeping
# keys loaded without any host session involvement (fixes #288).
#
# Keys must be passphrase-less. ssh-add fails non-interactively on protected
# keys; the loop logs the failure and continues so other keys still load.
# .pub, known_hosts, config, and authorized_keys are skipped so an operator
# can drop an entire ~/.ssh/-shaped directory without side-effects.

set -euo pipefail

SOCK="${SSH_AUTH_SOCK:-/run/ssh-agent/agent.sock}"
KEY_DIR="${SSH_AGENT_KEY_DIR:-/run/secrets/ssh-keys}"

mkdir -p "$(dirname "$SOCK")"
rm -f "$SOCK"

# -s prints shell commands; -a binds to an explicit path instead of a tmpdir.
eval "$(ssh-agent -s -a "$SOCK")"

# Same UID as master/agents; chmod is a best-effort cosmetic tightening since
# the named volume is owned by appuser (1000) already.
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

# Wait on the agent PID so this process exits exactly when ssh-agent exits.
# compose restart: unless-stopped then re-runs the whole script, re-binding
# the socket and re-adding all keys — no manual ssh-add after a restart.
exec tail --pid "$SSH_AGENT_PID" -f /dev/null
