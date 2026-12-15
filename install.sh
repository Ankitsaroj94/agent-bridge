#!/usr/bin/env bash
# Agent Bridge installer (macOS).
#
#   From a clone:   ./install.sh
#   One line:       curl -fsSL https://raw.githubusercontent.com/Ankitsaroj94/agent-bridge/main/install.sh | bash
#
# Steps: check macOS → install uv if missing → get the code → install dependencies →
# setup wizard (bot token, your Telegram id, projects folder) → background service →
# optional Claude Code / Cursor hooks. Safe to run again (it updates in place).
set -euo pipefail

REPO_URL="${AGENT_BRIDGE_REPO:-https://github.com/Ankitsaroj94/agent-bridge.git}"
DEST="${AGENT_BRIDGE_DIR:-$HOME/agent-bridge}"

say()  { printf "\033[1;34m==>\033[0m %s\n" "$*"; }
warn() { printf "\033[1;33m!!\033[0m  %s\n" "$*"; }
die()  { printf "\033[1;31mxx\033[0m  %s\n" "$*" >&2; exit 1; }
ask()  { local a; read -r -p "$1 [Y/n] " a </dev/tty || a=y; [[ -z "$a" || "$a" =~ ^[Yy] ]]; }

[[ "$(uname -s)" == "Darwin" ]] || die "Agent Bridge runs on macOS only."

# 1. uv (Python package manager; it also installs Python 3.13 for us)
if ! command -v uv >/dev/null 2>&1; then
  say "Installing uv (https://docs.astral.sh/uv/)"
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

# 2. the code: this checkout, or clone/update one
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [[ -n "$SCRIPT_DIR" && -f "$SCRIPT_DIR/pyproject.toml" && -d "$SCRIPT_DIR/src/agent_bridge" ]]; then
  DIR="$SCRIPT_DIR"
elif [[ -d "$DEST/.git" ]]; then
  say "Updating $DEST"
  git -C "$DEST" pull --ff-only
  DIR="$DEST"
else
  say "Cloning into $DEST"
  git clone --depth 1 "$REPO_URL" "$DEST"
  DIR="$DEST"
fi
cd "$DIR"

# 3. dependencies
say "Installing dependencies"
uv sync -q

# 4. optional tools
command -v claude >/dev/null 2>&1 || warn "Claude Code CLI not found: install it from https://docs.claude.com/claude-code and run \`claude\` once to log in."
command -v ffmpeg >/dev/null 2>&1 || warn "ffmpeg not found (smoother live screen, webcam photos): brew install ffmpeg"
command -v cursor-agent >/dev/null 2>&1 || warn "Cursor CLI not found (optional): curl https://cursor.com/install -fsS | bash"

# 5. configuration
if [[ -f "$HOME/.agent-bridge/.env" ]] && ! ask "Config exists. Run the setup wizard again?"; then
  say "Keeping $HOME/.agent-bridge/.env"
else
  uv run agent-bridge setup </dev/tty
fi

# 6. background service
if ask "Run Agent Bridge in the background (starts at login, restarts on crash)?"; then
  uv run agent-bridge install
fi

# 7. hooks for sessions you start yourself
if ask "Report Claude Code / Cursor sessions you start on this Mac to Telegram (adds hooks)?"; then
  uv run agent-bridge hooks install
fi

cat <<EOF

✅ Done. Open Telegram and send /start to your bot.

   Check everything:   cd "$DIR" && uv run agent-bridge doctor
   Logs:               uv run agent-bridge logs -f
   Phone access:       install Tailscale on the Mac and phone (https://tailscale.com/download)
   Permissions:        System Settings → Privacy & Security → Screen Recording + Accessibility
                       → add $DIR/.venv/bin/AgentBridge   (send /perm to the bot to check)
EOF
