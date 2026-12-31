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

SOCK_DIR="$(dirname "$SOCK")"
mkdir -p "$SOCK_DIR"
# A named volume created by an image that lacked /run/ssh-agent is root-owned
# and this container runs as appuser — ssh-agent would fail to bind with a
# cryptic error. Fail fast with the remediation instead.
if [ ! -w "$SOCK_DIR" ]; then
    echo "ssh-agent-sidecar: FATAL: $SOCK_DIR is not writable by uid $(id -u)." >&2
    echo "The socket volume was likely created by an image that predates the" >&2
    echo "/run/ssh-agent mount point. It holds no durable data — remove it and" >&2
    echo "redeploy: docker volume rm <ssh-agent volume name>" >&2
    exit 1
fi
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
            *.pub|known_hosts*|config|authorized_keys*) continue ;;
        esac
        # Only feed real private keys to ssh-add: an ~/.ssh-shaped directory
        # also carries backups and misc files (known_hosts.old, .bak, …) that
        # would otherwise produce scary UNPROTECTED PRIVATE KEY warnings.
        head -n 1 "$key" 2>/dev/null | grep -q "PRIVATE KEY" || continue
        if ssh-add "$key"; then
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
