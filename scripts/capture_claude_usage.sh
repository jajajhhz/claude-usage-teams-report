#!/bin/bash
# Claude Code statusLine hook — captures the JSON Claude Code pipes in on every
# turn (which includes `rate_limits` with used_percentage), caches the latest
# snapshot for the reporter to read, and prints nothing (no visible status).
set -eu
cache="$HOME/.claude/cache/usage.json"
mkdir -p "$(dirname "$cache")"
cat > "$cache.tmp" && mv "$cache.tmp" "$cache"
