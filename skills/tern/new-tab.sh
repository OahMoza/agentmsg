#!/usr/bin/env bash
# Open a tab in the right session, never in whatever session happens to be shown.
# Usage: new-tab.sh [--cwd DIR] [LAUNCH...]
#   DIR     project directory (default: $PWD); its basename names the fallback session
#   LAUNCH  passed to tern: flags (--keep-open ...), then -- COMMAND...
# Prints tern's JSON; .session is where the tab landed.
# Order: $TERN_PANE's session -> session named like DIR -> a new session named like DIR.
set -euo pipefail

dir=$PWD
if [ "${1:-}" = "--cwd" ]; then
  dir=${2:?--cwd needs a directory}
  shift 2
fi
base=$(basename "$dir")

session=""
if [ -n "${TERN_PANE:-}" ]; then
  session=$(tern ls --json | jq -r --argjson b "$TERN_PANE" \
    '.sessions[] | select(any(.tabs[].blocks[]; .id==$b)) | .id' | head -1)
fi

if [ -z "$session" ]; then
  session=$(tern ls --json | jq -r --arg n "$base" '.sessions[] | select(.name==$n) | .id' | head -1)
  if [ -z "$session" ]; then
    exec tern new session "$base" --cwd "$dir" --json ${1+"$@"}
  fi
fi

exec tern new tab "$session" --cwd "$dir" --json ${1+"$@"}