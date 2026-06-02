#!/usr/bin/env bash
# gen-world.sh — generate a Valheim world with a chosen seed, then drop it
# into a lloesche/valheim-server container's world directory.
#
# This routes around the dedicated server binary's broken `-seed` flag by
# writing the .fwl ourselves before the server boots.
#
# Usage:
#   gen-world.sh <world_name> <seed_string> [--target-dir <dir>] [--force]
#
# Examples:
#   gen-world.sh niflheim ForTheWort --target-dir ~/valheim/niflheim/config/worlds_local --force
#   gen-world.sh requiem ItsTimeToWake -o /tmp/inspect-only
#
# After writing the .fwl, boot the server with `-preset <name>` in
# SERVER_ARGS to have the dedicated binary stamp world modifiers
# itself — do NOT pre-stamp them in the .fwl (`needsDB=true` causes the
# server to look for a .db that doesn't exist yet and regenerate).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTOOL="$SCRIPT_DIR/gen_world.py"

if [[ ! -f "$PYTOOL" ]]; then
    echo "ERROR: $PYTOOL not found" >&2
    exit 1
fi

if [[ $# -lt 2 ]]; then
    cat >&2 <<EOF
Usage: $(basename "$0") <world_name> <seed_string> [-o <output_dir>] [--force] [--dry-run]

Generates <output_dir>/<world_name>.fwl with the specified seed, byte-compatible
with what Valheim's dedicated server would write itself.

Pass --preset hardcore if you want hardcore-mode world keys pre-stamped, BUT
note: doing so requires the .db to already exist or the server will treat the
world as corrupt. Recommended pattern: leave preset off here, set
SERVER_ARGS=-preset hardcore in the container's env so the binary stamps keys
itself on first boot.
EOF
    exit 1
fi

exec python3 "$PYTOOL" "$@"
