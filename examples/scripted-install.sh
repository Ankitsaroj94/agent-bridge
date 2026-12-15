#!/usr/bin/env bash
# Set up Agent Bridge on a new Mac without any prompts (e.g. from your dotfiles).
# Fill in the three values, or export them before running.
set -euo pipefail
: "${AB_TOKEN:?set AB_TOKEN to your bot token}"
: "${AB_USER_ID:?set AB_USER_ID to your Telegram user id}"
AB_PROJECTS="${AB_PROJECTS:-$HOME/code}"

command -v uv >/dev/null || { curl -LsSf https://astral.sh/uv/install.sh | sh; export PATH="$HOME/.local/bin:$PATH"; }
git clone --depth 1 https://github.com/Ankitsaroj94/agent-bridge.git "$HOME/agent-bridge" 2>/dev/null || git -C "$HOME/agent-bridge" pull --ff-only
cd "$HOME/agent-bridge"
uv sync -q
uv run agent-bridge setup --non-interactive --token "$AB_TOKEN" --user-id "$AB_USER_ID" --projects-root "$AB_PROJECTS"
uv run agent-bridge install
uv run agent-bridge hooks install
uv run agent-bridge doctor || true   # shows the macOS permissions still to grant
