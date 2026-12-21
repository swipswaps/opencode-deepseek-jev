#!/usr/bin/env bash
# docker-install.sh — install a Docker-compatible container runtime on Fedora.
#
# Replaces the failed one-liner that mixed Docker CE names (absent from Fedora
# repos) with Fedora packages, so dnf aborted the whole transaction and even
# git/sqlite3/shellcheck were not installed.
#
# Usage:
#   bash scripts/docker-install.sh [--dry-run] [--docker-ce] [--data-root DIR]
#
# Default: Fedora-native moby-engine + docker-cli + docker-compose + docker-buildx.
# --docker-ce: use Docker's upstream repo (docker-ce, containerd.io, compose plugin).
# --data-root: write /etc/docker/daemon.json {"data-root": DIR} before enabling.
#
# Exits: 0 ok, 1 usage/verify failure, 2 environment blocker.

set -u
set -o pipefail

DRY_RUN=0
USE_DOCKER_CE=0
DATA_ROOT=""

say() { printf '%s\n' "$*"; }
ts() { date '+%Y-%m-%dT%H:%M:%S%z'; }
log() { say "[$(ts)] $*"; }

usage() {
    say "usage: bash scripts/docker-install.sh [--dry-run] [--docker-ce] [--data-root DIR]"
}

parse_args() {
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --dry-run) DRY_RUN=1 ;;
            --docker-ce) USE_DOCKER_CE=1 ;;
            --data-root)
                shift
                if [ "$#" -eq 0 ]; then log "FAIL: --data-root needs a DIR"; return 2; fi
                DATA_ROOT="$1"
                ;;
            -h|--help) usage; exit 0 ;;
            *) log "FAIL: unknown argument: $1"; usage; return 2 ;;
        esac
        shift
    done
    return 0
}

telemetry() {
    log "=== telemetry ==="
    say "host:        $(hostname)"
    say "os:          $(grep -E '^(NAME|VERSION_ID)=' /etc/os-release | tr '\n' ' ')"
    say "user:        $(id -un) uid=$(id -u)"
    for c in dnf git sqlite3 shellcheck docker; do
        if command -v "$c" > /dev/null; then
            say "have:        $c = $(command -v "$c")"
        else
            say "missing:     $c"
        fi
    done
    if command -v docker > /dev/null && docker info > /dev/null; then
        say "daemon:      reachable ($(docker info --format '{{.ServerVersion}}' ))"
        say "data-root:   $(docker info --format '{{.DockerRootDir}}')"
    else
        say "daemon:      not reachable"
    fi
    if [ -f .env.local ]; then
        say "env:         .env.local present (mode $(stat -c '%a' .env.local))"
    else
        say "env:         .env.local MISSING (compose env_file will fail)"
    fi
}

run() {
    if [ "$DRY_RUN" -eq 1 ]; then
        say "DRY-RUN: $*"
        return 0
    fi
    "$@"
}

install_baseline() {
    log "=== baseline tools (separate transaction) ==="
    run sudo dnf install -y git sqlite3 shellcheck
    return $?
}

install_moby() {
    log "=== container runtime: Fedora moby-engine ==="
    run sudo dnf install -y moby-engine docker-cli docker-compose docker-buildx
    return $?
}

install_docker_ce() {
    log "=== container runtime: Docker CE upstream repo ==="
    run sudo dnf config-manager addrepo --from-repofile=https://download.docker.com/linux/fedora/docker-ce.repo
    if [ "$?" -ne 0 ]; then
        log "FAIL: could not add Docker CE repo"
        return 1
    fi
    run sudo dnf install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin docker-buildx-plugin
    return $?
}

configure_data_root() {
    [ -n "$DATA_ROOT" ] || return 0
    log "=== data-root -> $DATA_ROOT ==="
    if [ "$DRY_RUN" -eq 0 ]; then
        sudo mkdir -p "$DATA_ROOT"
        printf '{ "data-root": "%s" }\n' "$DATA_ROOT" | sudo tee /etc/docker/daemon.json > /dev/null
        say "wrote /etc/docker/daemon.json"
    else
        say "DRY-RUN: write /etc/docker/daemon.json data-root=$DATA_ROOT"
    fi
    return 0
}

enable_and_group() {
    log "=== enable docker + group ==="
    run sudo systemctl enable --now docker
    if [ "$DRY_RUN" -eq 0 ]; then
        sudo usermod -aG docker "$(id -un)"
        say "added $(id -un) to group docker (re-login or run: newgrp docker)"
    fi
    return 0
}

verify() {
    log "=== verify ==="
    if [ "$DRY_RUN" -eq 1 ]; then
        say "DRY-RUN: would verify docker/compose/daemon"
        return 0
    fi
    if command -v docker > /dev/null; then
        say "docker:        $(docker --version)"
    else
        log "FAIL: docker not on PATH"
        return 1
    fi
    if docker compose version > /dev/null; then
        say "compose:       $(docker compose version)"
    else
        log "FAIL: docker compose plugin missing"
        return 1
    fi
    if docker info > /dev/null; then
        say "daemon:        reachable"
        say "data-root:     $(docker info --format '{{.DockerRootDir}}')"
    else
        log "FAIL: docker daemon not reachable (group or service)"
        return 1
    fi
    say ""
    say "Next (web dashboard on :5099 / :4096):"
    say "  cd $(pwd)"
    say "  docker compose -f docker/docker-compose.yml up -d --build opencode-web"
    say "  docker compose -f docker/docker-compose.yml ps"
    say "  curl -fsS http://127.0.0.1:5099/ > /dev/null && printf '5099 OK\\n'"
    return 0
}

main() {
    log "=== docker-install $(ts) ==="
    parse_args "$@" || return 2
    telemetry
    if command -v docker > /dev/null && docker info > /dev/null; then
        log "docker already installed and running; skipping install"
        verify
        return $?
    fi
    install_baseline
    if [ "$?" -ne 0 ]; then
        log "FAIL: baseline install failed; fix repo/network then rerun"
        return 1
    fi
    if [ "$USE_DOCKER_CE" -eq 1 ]; then
        install_docker_ce
    else
        install_moby
    fi
    if [ "$?" -ne 0 ]; then
        log "FAIL: runtime install failed; retry with --docker-ce if moby is unavailable"
        return 1
    fi
    configure_data_root
    enable_and_group
    verify
    return $?
}

main "$@"
