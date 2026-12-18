"""`agent-bridge setup`: writes ~/.agent-bridge/.env, interactively or from flags.

The bot token is checked with Telegram (getMe). Your user id is detected by asking you to send
/start to the bot and reading that one update, so you don't have to look it up anywhere.
"""

from __future__ import annotations

import getpass
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from dotenv import dotenv_values

from .config import CONFIG_DIR, ENV_FILE

API = "https://api.telegram.org/bot{token}/{method}"

# (key, default, comment) in the order they're written to .env
KEYS: list[tuple[str, str, str]] = [
    ("TELEGRAM_BOT_TOKEN", "", "From @BotFather. Keep it secret."),
    ("ALLOWED_USER_ID", "", "Your numeric Telegram user id: the only account the bot answers."),
    ("PROJECTS_ROOT", "~/Desktop/projects", "Folder whose git repos show up in /projects."),
    ("DEFAULT_PROJECT", "", "Optional: project selected at start (name or part of it)."),
    ("CLAUDE_MODEL", "", "Optional: fixed Claude model; empty = Haiku for chat, Opus for work."),
    ("CURSOR_MODEL", "", "Optional: default Cursor model id (see `cursor-agent --list-models`)."),
    ("CURSOR_TIMEOUT_S", "1500", "Max seconds for one Cursor run."),
    ("APPROVAL_TIMEOUT_S", "1800", "How long an approval prompt waits for you."),
    ("WEB_PORT", "8765", "Port for file links and the remote screen (Tailscale peers only)."),
    ("SHARE_TTL_H", "24", "Hours a download/upload link stays valid."),
    ("REMOTE_TTL_MIN", "60", "Minutes a remote-screen link stays valid."),
    ("REMOTE_FPS", "8", "Remote screen frames per second."),
    ("PUBLIC_HOST", "", "Optional: host name for links (default: Tailscale MagicDNS name)."),
    ("WEB_ALLOW_LAN", "0", "1 = also accept devices on your private LAN, not only Tailscale."),
    ("SERVICE_LABEL", "", "Optional: launchd label (default io.github.agent-bridge)."),
    ("SIGN_ID", "", "Optional: code-signing identifier of the AgentBridge binary (default = label)."),
    ("BRIDGE_ROLE", "", "Several Mac accounts on one bot: hub (default, reads Telegram) or node (`agent-bridge users`)."),
    ("BRIDGE_NAME", "", "Optional: this account's name in /user (default: the macOS user name)."),
    ("BRIDGE_NODES", "", "Hub only: the other accounts' bridges as name:port, comma-separated."),
    ("RELAY_TOKEN", "", "Shared secret between the hub and its nodes (the same in every account)."),
    ("PASSKEY_HASH", "", "Passkey lock: hash written by `agent-bridge passkey set` (never the passkey itself)."),
    ("LOCK_HOUR", "5", "Hour (0-23) of the daily reset: the bot locks and every project gets a fresh session."),
]


class TelegramError(Exception):
    pass


def tg(token: str, method: str, **params) -> dict:
    url = API.format(token=token, method=method)
    if params:
        url += "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=params.get("timeout", 0) + 15) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            data = json.loads(e.read())
        except ValueError:
            raise TelegramError(f"HTTP {e.code}") from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise TelegramError(f"can't reach Telegram: {e}") from e
    if not data.get("ok"):
        raise TelegramError(f"{data.get('error_code', '')} {data.get('description', 'error')}".strip())
    return data["result"]


def detect_user_id(token: str, wait_s: int = 180) -> tuple[int, str] | None:
    """Waits for the next private message to the bot; returns (user id, name). Consumes that update."""
    try:
        pending = tg(token, "getUpdates", timeout=0)
    except TelegramError as e:
        if "409" in str(e) or "Conflict" in str(e):
            raise TelegramError(
                "the bot is already running somewhere (Telegram allows one reader). "
                "Stop it first (`agent-bridge stop`) or enter your user id by hand."
            ) from e
        raise
    offset = (pending[-1]["update_id"] + 1) if pending else 0  # ignore anything older than now
    end = time.monotonic() + wait_s
    while time.monotonic() < end:
        for u in tg(token, "getUpdates", offset=offset, timeout=20):
            offset = u["update_id"] + 1
            msg = u.get("message") or {}
            frm = msg.get("from") or {}
            if frm.get("id") and (msg.get("chat") or {}).get("type") == "private":
                tg(token, "getUpdates", offset=offset, timeout=0)  # mark it read
                name = " ".join(x for x in (frm.get("first_name"), frm.get("last_name")) if x) or frm.get("username", "")
                return int(frm["id"]), name
    return None


def read_env() -> dict[str, str]:
    return {k: v or "" for k, v in dotenv_values(ENV_FILE).items()} if ENV_FILE.exists() else {}


def write_env(values: dict[str, str]) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    known = {k for k, _, _ in KEYS}
    lines = ["# Agent Bridge settings (written by `agent-bridge setup`). Keep this file private.", ""]
    for key, default, comment in KEYS:
        val = values.get(key, default)
        lines.append(f"# {comment}")
        lines.append(f"{key}={val}" if val else f"# {key}=")
    extra = {k: v for k, v in values.items() if k not in known}
    if extra:
        lines += ["", "# Other settings"] + [f"{k}={v}" for k, v in extra.items()]
    tmp = ENV_FILE.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + "\n")
    os.chmod(tmp, 0o600)
    tmp.replace(ENV_FILE)
    os.chmod(CONFIG_DIR, 0o700)


def _ask(prompt: str, default: str = "", secret: bool = False) -> str:
    shown = f" [{default}]" if default and not secret else (" [keep current]" if default else "")
    fn = getpass.getpass if secret else input
    ans = fn(f"{prompt}{shown}: ").strip()
    return ans or default


def ask_passkey() -> str | None:
    """Asks twice without echo; None if empty or the two don't match."""
    first = getpass.getpass("   New passkey: ").strip()
    if not first:
        print("   ⚠️ Empty passkey, skipped.")
        return None
    if getpass.getpass("   Again: ").strip() != first:
        print("   ❌ The two entries don't match.")
        return None
    return first


def run(token: str | None = None, user_id: str | None = None, projects_root: str | None = None,
        interactive: bool = True, node: dict[str, str] | None = None) -> int:
    """node: {name, port, relay_token} to set this account up as a node of a hub in another account."""
    vals = read_env()
    print(f"Agent Bridge setup → {ENV_FILE}\n")

    # 1. bot token
    token = token or (vals.get("TELEGRAM_BOT_TOKEN") if not interactive else None)
    while True:
        if not token:
            if not interactive:
                print("❌ --token is required (create a bot with @BotFather).")
                return 1
            print("1) Bot token: in Telegram open @BotFather, send /newbot, then paste the token here.")
            token = _ask("   Token", vals.get("TELEGRAM_BOT_TOKEN", ""), secret=True)
        try:
            me = tg(token, "getMe")
            print(f"   ✅ Bot: @{me['username']} ({me.get('first_name', '')})")
            break
        except TelegramError as e:
            print(f"   ❌ Telegram rejected that token: {e}")
            if not interactive:
                return 1
            token = None
    vals["TELEGRAM_BOT_TOKEN"] = token

    # 2. your user id
    uid = user_id or (vals.get("ALLOWED_USER_ID") if not interactive else None)
    if interactive and not uid:
        current = vals.get("ALLOWED_USER_ID", "")
        print(f"\n2) Your Telegram account. Send /start to @{me['username']} now (I'm watching for 3 minutes).")
        if current:
            print(f"   Current: {current}. Press Ctrl+C to keep it.")
        try:
            found = detect_user_id(token)
        except TelegramError as e:
            print(f"   ⚠️ {e}")
            found = None
        except KeyboardInterrupt:
            print()
            found = None
        if found:
            print(f"   ✅ Found {found[1]} (id {found[0]})")
            uid = str(found[0])
        else:
            uid = _ask("   Enter your numeric user id", current)
    if not (uid or "").strip().lstrip("-").isdigit():
        print("❌ A numeric Telegram user id is required (--user-id).")
        return 1
    vals["ALLOWED_USER_ID"] = uid.strip()

    # 3. projects folder
    root = projects_root or vals.get("PROJECTS_ROOT") or "~/Desktop/projects"
    if interactive and not projects_root:
        print("\n3) Projects folder: its git repos appear in /projects.")
        root = _ask("   Folder", root)
    if not Path(root).expanduser().is_dir():
        print(f"   ⚠️ {root} doesn't exist yet; you can change PROJECTS_ROOT in {ENV_FILE} later.")
    vals["PROJECTS_ROOT"] = root

    if node:
        vals.update({"BRIDGE_ROLE": "node", "BRIDGE_NAME": node["name"], "WEB_PORT": node["port"],
                     "RELAY_TOKEN": node["relay_token"]})
        vals.pop("BRIDGE_NODES", None)
        print(f"\n👤 This account is the node {node['name']!r} (port {node['port']}): the hub's /user reaches it.")

    if interactive and not node and not vals.get("PASSKEY_HASH"):
        print("\n4) Passkey: the bot asks for it each day (after the 5 am reset) before it does anything.")
        if _ask("   Set a passkey now? [Y/n]", "y").lower().startswith("y"):
            pk = ask_passkey()
            if pk:
                from .lock import hash_passkey

                vals["PASSKEY_HASH"] = hash_passkey(pk)
                print("   ✅ Passkey set (only its hash is saved).")

    write_env(vals)
    print(f"\n✅ Saved {ENV_FILE} (chmod 600).")
    print("Next: `agent-bridge install` (background service) and `agent-bridge hooks install` (local sessions).")
    return 0
