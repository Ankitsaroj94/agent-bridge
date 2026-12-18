"""`agent-bridge doctor`: checks everything the bridge needs and says how to fix what's missing."""

from __future__ import annotations

import platform
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from . import hooks_setup, service
from .config import ENV_FILE, _tailscale_cli, parse_nodes, tailscale_ip
from .screen import ffmpeg_bin
from .setup_wizard import TelegramError, read_env, tg

OK, WARN, BAD = "✅", "⚠️ ", "❌"


def _line(mark: str, what: str, hint: str = "") -> bool:
    print(f"{mark} {what}" + (f"\n     → {hint}" if hint else ""))
    return mark != BAD


def _probe_permissions() -> tuple[bool, bool] | None:
    """Asks a throw-away launchd job running the AgentBridge binary what macOS grants it."""
    if not service.BINARY.exists():
        return None
    with tempfile.TemporaryDirectory() as td:
        out = Path(td) / "probe.txt"
        lbl = f"{service.label()}.probe"
        code = ("import agent_bridge.input_events as ie;"
                "print(int(ie.has_accessibility()), int(ie.has_screen_recording()))")
        subprocess.run(["launchctl", "submit", "-l", lbl, "-o", str(out), "-e", str(out), "--",
                        str(service.BINARY), "-c", code], capture_output=True, check=False)
        try:
            for _ in range(20):
                time.sleep(0.5)
                txt = out.read_text() if out.exists() else ""
                nums = [ln for ln in txt.splitlines() if ln[:1] in "01" and len(ln.split()) == 2]
                if nums:
                    ax, sr = (bool(int(x)) for x in nums[-1].split())
                    return ax, sr
        finally:
            subprocess.run(["launchctl", "remove", lbl], capture_output=True, check=False)
    return None


def run() -> int:
    ok = True
    print("Agent Bridge doctor\n")

    # --- system & tools ---
    mac = platform.mac_ver()[0]
    ok &= _line(OK if mac else BAD, f"macOS {mac or '(not macOS)'}", "" if mac else "Agent Bridge only runs on macOS.")
    ok &= _line(OK if sys.version_info >= (3, 13) else BAD, f"Python {platform.python_version()}")
    _line(OK if shutil.which("uv") else WARN, "uv", "" if shutil.which("uv") else "Install: curl -LsSf https://astral.sh/uv/install.sh | sh")
    claude = shutil.which("claude")
    _line(OK if claude else WARN, f"Claude Code CLI {'(' + claude + ')' if claude else 'not found'}",
          "" if claude else "Needed for tasks: https://docs.claude.com/claude-code (log in once with `claude`).")
    cursor = shutil.which("cursor-agent")
    _line(OK if cursor else WARN, f"Cursor CLI {'found' if cursor else 'not found (optional)'}",
          "" if cursor else "Optional: curl https://cursor.com/install -fsS | bash")
    ff = ffmpeg_bin()
    _line(OK if ff else WARN, f"ffmpeg {'found' if ff else 'not found'}",
          "" if ff else "Needed for a smooth live screen and webcam photos: brew install ffmpeg")

    # --- config ---
    vals = read_env()
    if not ENV_FILE.exists():
        ok &= _line(BAD, f"Config {ENV_FILE} missing", "Run: agent-bridge setup")
    else:
        token = vals.get("TELEGRAM_BOT_TOKEN", "")
        try:
            me = tg(token, "getMe") if token else None
            ok &= _line(OK if me else BAD, f"Bot token ({'@' + me['username'] if me else 'missing'})",
                        "" if me else "Run: agent-bridge setup")
        except TelegramError as e:
            ok &= _line(BAD, f"Bot token rejected: {e}", "Run: agent-bridge setup")
        uid = vals.get("ALLOWED_USER_ID", "")
        ok &= _line(OK if uid.isdigit() else BAD, f"Allowed user id {uid or 'missing'}",
                    "" if uid.isdigit() else "Run: agent-bridge setup")
        root = Path(vals.get("PROJECTS_ROOT", "~/Desktop/projects")).expanduser()
        _line(OK if root.is_dir() else WARN, f"Projects folder {root}", "" if root.is_dir() else "Set PROJECTS_ROOT in the config.")

    # --- network ---
    ts = tailscale_ip()
    _line(OK if ts else WARN, f"Tailscale {'connected (' + ts + ')' if ts else 'not connected' if _tailscale_cli() else 'not installed'}",
          "" if ts else "Needed for file links and the remote screen: https://tailscale.com/download (Mac + phone, same account).")

    # --- service ---
    st = service.status()
    if not st.installed:
        _line(WARN, "Background service not installed", "Run: agent-bridge install")
    else:
        _line(OK if st.running else BAD, f"Background service {service.label()} "
              + (f"running (pid {st.pid})" if st.running else f"not running (last exit {st.last_exit})"),
              "" if st.running else "See: agent-bridge logs")
        port = int(vals.get("WEB_PORT", "8765") or 8765)
        with socket.socket() as s:
            s.settimeout(1)
            listening = s.connect_ex(("127.0.0.1", port)) == 0
        _line(OK if listening else WARN, f"Web server on port {port}", "" if listening else "Starts with the service; check agent-bridge logs.")

    # --- permissions (as the service's own binary) ---
    perms = _probe_permissions()
    if perms is None:
        _line(WARN, "macOS permissions: not checked (service binary not built yet)", "Run: agent-bridge install")
    else:
        ax, sr = perms
        where = "System Settings → Privacy & Security"
        _line(OK if sr else WARN, "Screen Recording for AgentBridge",
              "" if sr else f"{where} → Screen Recording → add {service.BINARY}, then agent-bridge restart")
        _line(OK if ax else WARN, "Accessibility for AgentBridge",
              "" if ax else f"{where} → Accessibility → add {service.BINARY}")

    # --- passkey lock ---
    if vals.get("BRIDGE_ROLE", "").lower() != "node":
        hour = int(vals.get("LOCK_HOUR") or 5)
        on = bool(vals.get("PASSKEY_HASH"))
        _line(OK if on else WARN, f"Passkey lock {'on' if on else 'off'} (daily reset at {hour:02d}:00)",
              "" if on else "Recommended: agent-bridge passkey set")

    # --- several Mac accounts ---
    nodes = parse_nodes(vals.get("BRIDGE_NODES", ""))
    is_node = vals.get("BRIDGE_ROLE", "").lower() == "node"
    if nodes or is_node:
        from .cli import _ping

        relay = vals.get("RELAY_TOKEN", "")
        ok &= _line(OK if relay else BAD, "Relay token " + ("set" if relay else "missing"),
                    "" if relay else "Run `agent-bridge users add <name>` in the hub's account.")
        my_port = int(vals.get("WEB_PORT", "8765") or 8765)
        if is_node:
            _line(OK if my_port != 8765 else WARN, f"Node {vals.get('BRIDGE_NAME', '')!r} on port {my_port}",
                  "" if my_port != 8765 else "8765 is usually the hub's port: use the port `users add` printed.")
        for name, port in nodes:
            info = _ping(port, relay) if relay else None
            _line(OK if info else WARN, f"Account {name} (port {port}) " + (
                "on screen" if info and info.get("console") else "running" if info else "not reachable"),
                  "" if info else f"Log in to {name} on the Mac and run `agent-bridge status` there.")
            if port == my_port:
                ok &= _line(BAD, f"{name} uses this account's port {port}", "Pick another: agent-bridge users")

    # --- hooks ---
    hk = hooks_setup.installed()
    _line(OK if all(hk.values()) else WARN,
          "Local-session hooks: " + ", ".join(f"{k} {'on' if v else 'off'}" for k, v in hk.items()),
          "" if all(hk.values()) else "Optional: agent-bridge hooks install")

    print("\n" + ("All required checks passed." if ok else "Some required checks failed (❌ above)."))
    return 0 if ok else 1
