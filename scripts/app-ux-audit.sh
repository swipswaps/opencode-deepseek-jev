#!/usr/bin/env bash
# app-ux-audit.sh - run the Playwright UX audit with the app credential read
# from the running web container, without printing it.
#
# The password stays in a local shell variable and the child environment; it is
# never written to the terminal, a log, or a file. Mirrors the credential
# handling in dashboard-restart.sh.
#
# Usage (host):
#   bash scripts/app-ux-audit.sh --views network
#   bash scripts/app-ux-audit.sh --views network --json
#   bash scripts/app-ux-audit.sh --views network --shots logs/ux-closeout/network
#   bash scripts/app-ux-audit.sh --inventory
#   bash scripts/app-ux-audit.sh --inventory --view network
# Env:
#   OPENCODE_CONTAINER  web container name (default opencode-deepseek-web)
#   APP_BASE            dashboard base URL (default https://127.0.0.1:5099)
#
# Plain ASCII. No sed. No rm -rf. No set -e.

set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO" || exit 3
CONTAINER="${OPENCODE_CONTAINER:-opencode-deepseek-web}"
BASE="${APP_BASE:-https://127.0.0.1:5099}"

main() {
  local pw rc mode=audit
  if [ "${1:-}" = "--inventory" ]; then
    mode=inventory
    shift
  fi
  command -v docker >/dev/null || { printf 'FAIL: docker not found\n'; return 2; }
  docker inspect "$CONTAINER" >/dev/null || {
    printf 'FAIL: container %s not found\n' "$CONTAINER"
    return 2
  }
  pw=$(docker exec "$CONTAINER" sh -c 'printf %s "${OPENCODE_SERVER_PASSWORD:-}"') || {
    printf 'FAIL: cannot read the app credential from %s\n' "$CONTAINER"
    return 2
  }
  if [ -z "$pw" ]; then
    printf 'FAIL: app credential is empty in %s\n' "$CONTAINER"
    return 2
  fi
  if [ "$mode" = inventory ]; then
    OPENCODE_SERVER_PASSWORD="$pw" ./scripts/browser-python.sh scripts/audit-view-components.py --base "$BASE" "$@"
  else
    OPENCODE_SERVER_PASSWORD="$pw" ./scripts/browser-python.sh scripts/audit-app-ux.py --base "$BASE" "$@"
  fi
  rc=$?
  unset pw
  return "$rc"
}

main "$@"
