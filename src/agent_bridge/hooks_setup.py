"""Adds or removes the Agent Bridge hooks in the user's Claude Code and Cursor settings.

- ~/.claude/settings.json  ("hooks" section, Claude Code)
- ~/.cursor/hooks.json     (Cursor app and cursor-agent)

Other hooks already there are kept. Our entries are recognised by the hook_client.py path, so
installing again replaces them instead of duplicating. A timestamped backup of each file is
written before it changes.
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CLIENT = Path(__file__).resolve().parent / "hook_client.py"
PYTHON = ROOT / ".venv" / "bin" / "python"
MARK = "agent_bridge/hook_client.py"
CLAUDE_SETTINGS = Path.home() / ".claude" / "settings.json"
CURSOR_HOOKS = Path.home() / ".cursor" / "hooks.json"


def cmd(source: str) -> str:
    return f'"{PYTHON}" -I "{CLIENT}" {source}'


# Claude Code: event -> extra hook options. Sync where the bot may answer (approve / continue / stop).
CLAUDE_EVENTS = {
    "SessionStart": {"async": True},
    "UserPromptSubmit": {"timeout": 10},
    "PreToolUse": {"timeout": 10},
    "PermissionRequest": {"timeout": 660},
    "Notification": {"async": True},
    "Stop": {"timeout": 660},
    "SessionEnd": {"async": True},
}
# Cursor: event -> extra options
CURSOR_EVENTS = {
    "sessionStart": {},
    "beforeSubmitPrompt": {"timeout": 10},
    "preToolUse": {"timeout": 10},
    "beforeShellExecution": {"timeout": 660},
    "afterFileEdit": {"timeout": 10},
    "afterAgentResponse": {"timeout": 10},
    "stop": {"timeout": 660},
    "sessionEnd": {},
}


def _backup(path: Path) -> None:
    if path.exists():
        dst = path.with_name(f"{path.name}.bak-agent-bridge-{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(path, dst)
        print(f"  backup: {dst}")


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n")
    tmp.replace(path)


def claude(remove: bool) -> None:
    data = json.loads(CLAUDE_SETTINGS.read_text()) if CLAUDE_SETTINGS.exists() else {}
    hooks: dict = data.setdefault("hooks", {})
    for event in list(hooks):  # drop our old entries everywhere
        groups = []
        for g in hooks[event]:
            kept = [h for h in g.get("hooks", []) if MARK not in h.get("command", "")]
            if kept:
                groups.append({**g, "hooks": kept})
        if groups:
            hooks[event] = groups
        else:
            del hooks[event]
    if not remove:
        for event, opts in CLAUDE_EVENTS.items():
            hooks.setdefault(event, []).append({"hooks": [{"type": "command", "command": cmd("claude"), **opts}]})
    if not hooks:
        data.pop("hooks", None)
    _backup(CLAUDE_SETTINGS)
    _write(CLAUDE_SETTINGS, data)
    print(f"  {'removed from' if remove else 'installed in'} {CLAUDE_SETTINGS}")


def cursor(remove: bool) -> None:
    data = json.loads(CURSOR_HOOKS.read_text()) if CURSOR_HOOKS.exists() else {"version": 1, "hooks": {}}
    data.setdefault("version", 1)
    hooks: dict = data.setdefault("hooks", {})
    for event in list(hooks):
        kept = [h for h in hooks[event] if MARK not in h.get("command", "")]
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]
    if not remove:
        for event, opts in CURSOR_EVENTS.items():
            hooks.setdefault(event, []).append({"command": cmd("cursor"), **opts})
    _backup(CURSOR_HOOKS)
    _write(CURSOR_HOOKS, data)
    print(f"  {'removed from' if remove else 'installed in'} {CURSOR_HOOKS}")


def installed() -> dict[str, bool]:
    """Whether our hooks are present in each settings file."""
    out = {}
    for name, path in (("claude", CLAUDE_SETTINGS), ("cursor", CURSOR_HOOKS)):
        try:
            out[name] = MARK in path.read_text()
        except OSError:
            out[name] = False
    return out


def apply(remove: bool = False) -> None:
    if not remove and not (PYTHON.exists() and CLIENT.exists()):
        raise SystemExit(f"Missing {PYTHON} or {CLIENT}: run `uv sync` in {ROOT} first.")
    print("Claude Code:")
    claude(remove)
    print("Cursor:")
    cursor(remove)
