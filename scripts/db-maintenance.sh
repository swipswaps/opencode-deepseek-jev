#!/usr/bin/env bash
# db-maintenance.sh — one-command check + recover + backup + verify for all DBs.
# Optional PostgreSQL runs when MESH_CONTROL_DSN is set; never prints DSN passwords.
set -o pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec python3 "$REPO/scripts/db-ops.py" --maintenance "$@"
