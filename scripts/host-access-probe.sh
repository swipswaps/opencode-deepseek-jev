#!/usr/bin/env bash
#
# host-access-probe.sh — answer "why can this container not ssh to the host?"
# with evidence instead of another guess.
#
# The container image is minimal: there is normally no `openssh-client`, no
# persistent /tmp/sshroot, and no docker socket. The host-side key file may
# exist, but a key without a client cannot connect. The host/policy actions
# therefore have to run from the host shell; this script prints those exact
# commands with the host checkout path.
#
# usage:
#   bash scripts/host-access-probe.sh
#   HOST_REPO=/home/owner/Documents/.../repo bash scripts/host-access-probe.sh
#   bash scripts/host-access-probe.sh --self-test
#
# Read-only. No secrets, no host mutation. Exit 0 on a successful probe,
# 2 on usage/self-test failure.
#
# Constraints: no set -e, no top-level exit, no stderr suppression, printf,
# main() wrapper.

set -o pipefail

REPO="${REPO:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
HOST_REPO="${HOST_REPO:-/home/owner/Documents/9e3e0363-0237-4c38-93dc-ce25e2f1ec37/repo}"
SKILL="${HOME}/.config/opencode/skills/agent-host-ops"
SELF="${BASH_SOURCE[0]}"

say()  { printf '%s\n' "$*"; }
have() { command -v "$1" >/dev/null; }

# The same script runs on the host and in the sandbox. The old output called
# the host "container host=ws24", which made a host run look like a container
# run. Detect the environment from the filesystem markers instead.
env_name() {
    if [ -d /workspace ] && [ -d /home/node ] && [ ! -d /home/owner ]; then
        printf 'container'
    elif [ -d /home/owner ]; then
        printf 'host'
    else
        printf 'unknown'
    fi
}

probe() {
    say "=== host access probe ==="
    say "environment=$(env_name) host=$(hostname) user=$(id -un) repo=$REPO"
    say "host repo expected=$HOST_REPO"
    say ""

    say "--- ssh client ---"
    if have ssh; then
        say "ssh: $(command -v ssh)"
    else
        say "ssh: MISSING (no openssh-client in this image)"
    fi
    if [ -x /tmp/sshroot/usr/bin/ssh ]; then
        say "temporary client: /tmp/sshroot/usr/bin/ssh present"
    else
        say "temporary client: /tmp/sshroot/usr/bin/ssh ABSENT (wiped on restart)"
    fi
    if [ -f "${HOME}/.config/opencode/container_key" ]; then
        say "key: ${HOME}/.config/opencode/container_key present (client still required)"
    else
        say "key: ${HOME}/.config/opencode/container_key ABSENT"
    fi
    say ""

    say "--- host execution ---"
    if have docker && [ -S /var/run/docker.sock ]; then
        say "docker: client + /var/run/docker.sock present"
    else
        say "docker: unavailable (client missing and/or /var/run/docker.sock absent)"
    fi
    say ""

    say "--- verdict ---"
    if [ "$(env_name)" = "host" ]; then
        if have ssh; then
            say "environment=host: ssh and docker are expected here. This run says"
            say "nothing about the sandbox; run the probe INSIDE the container to"
            say "see its missing client. The container image is the blocker there."
        else
            say "environment=host but ssh is missing; install openssh-client."
        fi
    elif have ssh || [ -x /tmp/sshroot/usr/bin/ssh ]; then
        say "environment=container and an ssh client exists; the remaining blockers"
        say "are the key, the host authorized_keys entry, the route, and BatchMode."
    else
        say "environment=container and NO ssh client -> the container cannot ssh"
        say "out, even though the key file exists. This is an image capability gap,"
        say "not a key problem. Run host/policy actions from the host shell."
    fi
    say ""

    say "--- run these on the host ---"
    say "  cd ${HOST_REPO}"
    say "  ./scripts/doctor.sh --full"
    say "  ./scripts/harness.sh"
    say "  bash ${SKILL}/gh-protect-main.sh"
    say "  bash ${SKILL}/tailnet-acl-check.sh --check"
    say "  # ACL console: https://login.tailscale.com/admin/acls"
    say "  # G4/G5 (proxy routing) and G7 (n8n/Blockly) remain operator decisions."
    return 0
}

self_test() {
    local fails=0
    if [ -n "$REPO" ] && [ -d "$REPO" ]; then
        say "  PASS repo resolves: $REPO"
    else
        say "  FAIL repo does not resolve"; fails=$((fails + 1))
    fi
    if [ -f "$REPO/scripts/lineage.mjs" ]; then
        say "  PASS lineage tool present"
    else
        say "  FAIL lineage tool missing"; fails=$((fails + 1))
    fi
    if [ -f "$REPO/scripts/host-access-probe.sh" ]; then
        say "  PASS probe is installed"
    else
        say "  FAIL probe is not at scripts/host-access-probe.sh"; fails=$((fails + 1))
    fi
    if [ -n "$(env_name)" ] && [ "$(env_name)" != "unknown" ]; then
        say "  PASS environment detected: $(env_name)"
    else
        say "  FAIL environment unknown"; fails=$((fails + 1))
    fi
    if [ "$fails" -eq 0 ]; then
        say "self-test: PASS"
        return 0
    fi
    say "self-test: FAIL ($fails)"
    return 1
}

main() {
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --self-test) self_test; return $? ;;
            -h|--help)
                printf 'usage: %s [--self-test]\n' "$0"
                printf 'env: REPO, HOST_REPO\n'
                return 0 ;;
            *) printf 'unknown argument: %s\n' "$1"; return 2 ;;
        esac
    done
    probe
    return 0
}

main "$@"
