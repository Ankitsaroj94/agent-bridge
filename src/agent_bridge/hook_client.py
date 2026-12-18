"""Hook command for Claude Code and Cursor: forwards the hook's JSON to the Agent Bridge bot.

Usage (from ~/.claude/settings.json or ~/.cursor/hooks.json):
    <python> -I /path/to/hook_client.py claude|cursor

Standard library only and fail-open: if the bot isn't running or anything goes wrong it prints
nothing and exits 0, so Claude Code / Cursor behave exactly as without the hook.
Sessions started by the bot itself set AGENT_BRIDGE_SESSION=1 and are skipped (no echo).
"""

import json
import os
import sys
import urllib.request
from pathlib import Path

TOKEN_FILE = Path.home() / ".agent-bridge" / "hook_token"
PORT_FILE = TOKEN_FILE.with_name("port")  # written by the bot: each Mac account's bridge has its own port
# Events where the bot may hold the answer (phone approval / reply-back); everything else is quick.
LONG = {"PermissionRequest", "Stop", "beforeShellExecution", "stop"}


def port() -> str:
    env = os.environ.get("AGENT_BRIDGE_PORT", "").strip()
    if env.isdigit():
        return env
    try:
        saved = PORT_FILE.read_text().strip()
    except OSError:
        saved = ""
    return saved if saved.isdigit() else "8765"


def main(source: str) -> str:
    """Returns what to print. Cursor needs valid JSON from permission hooks, so it always gets one."""
    if os.environ.get("AGENT_BRIDGE_SESSION"):
        return ""
    raw = sys.stdin.read()
    try:
        event = json.loads(raw).get("hook_event_name", "")
        token = TOKEN_FILE.read_text().strip()
    except (ValueError, OSError, AttributeError):
        return ""
    req = urllib.request.Request(
        f"http://127.0.0.1:{port()}/hook/{source}",
        data=raw.encode(),
        headers={"Content-Type": "application/json", "X-Hook-Token": token},
        method="POST",
    )
    timeout = 650 if event in LONG else 4
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode()
    except Exception:  # noqa: BLE001 - fail open, never break the user's session
        return ""
    return body.strip() if body.strip() not in ("", "{}") else ""


if __name__ == "__main__":
    src = sys.argv[1] if len(sys.argv) > 1 else "claude"
    out = ""
    try:
        out = main(src)
    except Exception:  # noqa: BLE001
        out = ""
    if out:
        sys.stdout.write(out)
    elif src == "cursor":
        sys.stdout.write("{}")  # "no opinion": Cursor carries on as without the hook
    sys.exit(0)
