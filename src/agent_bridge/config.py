"""Settings, loaded from ~/.agent-bridge/.env (never committed)."""

from __future__ import annotations

import ipaddress
import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

CONFIG_DIR = Path.home() / ".agent-bridge"
ENV_FILE = CONFIG_DIR / ".env"


@dataclass(frozen=True)
class Settings:
    bot_token: str
    allowed_user_id: int | None
    projects_root: Path
    default_project: str | None
    claude_model: str | None
    cursor_model: str | None
    cursor_bin: str
    cursor_timeout_s: int
    approval_timeout_s: int
    web_port: int = 8765
    share_ttl_h: float = 24
    remote_ttl_min: float = 60
    remote_fps: int = 8
    public_host: str | None = None  # override for the host in links (else Tailscale is detected)
    web_allow_lan: bool = False  # also accept private-LAN clients, not only Tailscale peers


def load_settings() -> Settings:
    load_dotenv(ENV_FILE)
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise SystemExit(
            f"TELEGRAM_BOT_TOKEN missing. Put it in {ENV_FILE} (see .env.example)."
        )
    uid = os.environ.get("ALLOWED_USER_ID", "").strip()
    return Settings(
        bot_token=token,
        allowed_user_id=int(uid) if uid else None,
        projects_root=Path(
            os.environ.get("PROJECTS_ROOT", str(Path.home() / "Desktop" / "projects"))
        ).expanduser(),
        default_project=os.environ.get("DEFAULT_PROJECT") or None,
        claude_model=os.environ.get("CLAUDE_MODEL") or None,
        cursor_model=os.environ.get("CURSOR_MODEL") or None,
        cursor_bin=os.environ.get("CURSOR_BIN", "cursor-agent"),
        cursor_timeout_s=int(os.environ.get("CURSOR_TIMEOUT_S", "1500")),
        approval_timeout_s=int(os.environ.get("APPROVAL_TIMEOUT_S", "1800")),
        web_port=int(os.environ.get("WEB_PORT", "8765")),
        share_ttl_h=float(os.environ.get("SHARE_TTL_H", "24")),
        remote_ttl_min=float(os.environ.get("REMOTE_TTL_MIN", "60")),
        remote_fps=int(os.environ.get("REMOTE_FPS", "8")),
        public_host=os.environ.get("PUBLIC_HOST") or None,
        web_allow_lan=os.environ.get("WEB_ALLOW_LAN", "0").strip().lower() in {"1", "true", "yes", "on"},
    )


SKIP_DIRS = {"node_modules", "build", ".dart_tool", "Pods", ".venv", "venv", "dist", ".git"}


def discover_projects(root: Path, max_depth: int = 3) -> dict[str, Path]:
    """Every git repo under root (up to max_depth), keyed by its path relative to root."""
    found: dict[str, Path] = {}

    def walk(d: Path, depth: int) -> None:
        if (d / ".git").exists() and d != root:
            found[str(d.relative_to(root))] = d
            return
        if depth >= max_depth:
            return
        try:
            children = sorted(p for p in d.iterdir() if p.is_dir())
        except OSError:
            return
        for c in children:
            if c.name.startswith(".") or c.name in SKIP_DIRS:
                continue
            walk(c, depth + 1)

    if root.is_dir():
        walk(root, 0)
    return found


TAILSCALE_NET = ipaddress.ip_network("100.64.0.0/10")
TAILSCALE_APP_CLI = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"


def _tailscale_cli() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    return TAILSCALE_APP_CLI if Path(TAILSCALE_APP_CLI).exists() else None


def tailscale_ip() -> str | None:
    """The Mac's 100.x Tailscale address, read from the network interfaces (no CLI needed)."""
    import psutil

    for addrs in psutil.net_if_addrs().values():
        for a in addrs:
            try:
                if ipaddress.ip_address(a.address) in TAILSCALE_NET:
                    return a.address
            except ValueError:
                continue
    return None


def detect_host(settings: Settings) -> str | None:
    """Host name for links the phone opens: PUBLIC_HOST, else Tailscale MagicDNS name, else 100.x IP."""
    if settings.public_host:
        return settings.public_host
    ip = tailscale_ip()
    if not ip:
        return None
    cli = _tailscale_cli()
    if cli:
        try:
            out = subprocess.run([cli, "status", "--json"], capture_output=True, text=True, timeout=5, check=False).stdout
            dns = (json.loads(out).get("Self") or {}).get("DNSName", "").rstrip(".")
            if dns:
                return dns
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return ip
