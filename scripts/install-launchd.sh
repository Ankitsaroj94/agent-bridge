#!/bin/zsh
# Kept for compatibility: same as `agent-bridge install`.
set -e
cd "$(dirname "$0")/.."
uv sync -q
exec uv run agent-bridge install
