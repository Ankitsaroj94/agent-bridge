"""File helpers shared by the bot and the web server: secret detection, inbox, safe paths."""

from __future__ import annotations

from pathlib import Path
from urllib.parse import unquote

INBOX = Path.home() / "Downloads" / "Telegram"
TG_UPLOAD_LIMIT = 49 * 1024 * 1024  # Bot API: bots can send up to 50 MB
TG_DOWNLOAD_LIMIT = 20 * 1024 * 1024  # Bot API: bots can fetch up to 20 MB

SECRET_NAMES = {".env", "creds", "credentials", "credentials.json", ".netrc", ".pgpass", "keychain"}
SECRET_SUFFIXES = (".pem", ".key", ".p12", ".pfx", ".keystore", ".jks", ".mobileprovision")


def is_secret(path: Path) -> bool:
    """Files that must never leave the Mac (keys, tokens, anything under a hidden folder)."""
    p = path.expanduser().resolve()
    if any(part.startswith(".") for part in p.parts[1:]):
        return True  # ~/.ssh, ~/.config, ~/.agent-bridge, project .env files, ...
    n = p.name.lower()
    return n in SECRET_NAMES or n.startswith(("id_rsa", "id_ed25519", "id_ecdsa")) or n.endswith(SECRET_SUFFIXES)


def unique_path(path: Path) -> Path:
    """path, or 'name (1).ext', 'name (2).ext'... if it already exists."""
    if not path.exists():
        return path
    for i in range(1, 1000):
        cand = path.with_name(f"{path.stem} ({i}){path.suffix}")
        if not cand.exists():
            return cand
    return path


def safe_name(name: str, fallback: str = "file") -> str:
    """Strip any directory part and leading dots from a client-supplied file name."""
    n = Path(unquote(name).replace("\\", "/")).name.strip().lstrip(".")
    return n or fallback


def resolve_path(base: Path, arg: str) -> Path:
    p = Path(arg).expanduser()
    return p if p.is_absolute() else base / p


def inside(root: Path, sub: str) -> Path | None:
    """root/sub resolved, or None if it escapes root (path traversal) or is a secret."""
    root = root.resolve()
    target = (root / sub.lstrip("/")).resolve()
    if not target.is_relative_to(root) or (target != root and is_secret(target)):
        return None
    return target


def human_size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"
