"""Passkey lock: the bot asks for a passkey each day before it does anything.

Only a salted scrypt hash of the passkey is stored (PASSKEY_HASH in ~/.agent-bridge/.env). Unlocking lasts
until the next daily reset (LOCK_HOUR, 5 am by default); `/logout` locks earlier. Too many wrong tries start
a cooldown. The state lives in ~/.agent-bridge/lock.json, so a restart neither locks nor unlocks the bot.
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from pathlib import Path

from .config import CONFIG_DIR

log = logging.getLogger(__name__)

LOCK_FILE = CONFIG_DIR / "lock.json"
MAX_TRIES = 5
COOLDOWN_S = 15 * 60
_N, _R, _P = 2**14, 8, 1  # scrypt cost: ~16 MB, well under a second


def _scrypt(pk: str, salt: bytes) -> bytes:
    return hashlib.scrypt(pk.encode(), salt=salt, n=_N, r=_R, p=_P, dklen=32)


def hash_passkey(pk: str) -> str:
    pk = pk.strip()
    if not pk:
        raise ValueError("empty passkey")
    salt = secrets.token_bytes(16)
    b64 = base64.urlsafe_b64encode
    return f"scrypt:{b64(salt).decode()}:{b64(_scrypt(pk, salt)).decode()}"


def check_passkey(pk: str, stored: str) -> bool:
    try:
        kind, salt, want = stored.strip().split(":")
        if kind != "scrypt":
            return False
        got = _scrypt(pk.strip(), base64.urlsafe_b64decode(salt))
        return hmac.compare_digest(got, base64.urlsafe_b64decode(want))
    except (ValueError, TypeError):
        return False


def next_reset(now: float | None = None, hour: int = 5) -> float:
    """The next local `hour`:00 strictly after `now`, as a timestamp."""
    now = time.time() if now is None else now
    cur = dt.datetime.fromtimestamp(now)
    at = cur.replace(hour=hour, minute=0, second=0, microsecond=0)
    if at <= cur:
        at += dt.timedelta(days=1)
    return at.timestamp()


class BotLock:
    def __init__(self, passkey_hash: str, hour: int = 5, path: Path | None = LOCK_FILE):
        self.hash = passkey_hash
        self.hour = hour
        self.path = path
        self.unlocked_until = 0.0
        self.fails = 0
        self.cooldown_until = 0.0
        self._load()

    @property
    def enabled(self) -> bool:
        return bool(self.hash)

    @property
    def locked(self) -> bool:
        return self.enabled and time.time() >= self.unlocked_until

    def until_text(self) -> str:
        return dt.datetime.fromtimestamp(self.unlocked_until).strftime("%H:%M")

    def try_unlock(self, text: str) -> str:
        """'ok', 'wrong' or 'cooldown'."""
        now = time.time()
        if now < self.cooldown_until:
            return "cooldown"
        if check_passkey(text, self.hash):
            self.unlocked_until = next_reset(now, self.hour)
            self.fails = 0
            self._save()
            return "ok"
        self.fails += 1
        if self.fails >= MAX_TRIES:
            self.cooldown_until = now + COOLDOWN_S
            self.fails = 0
            log.warning("passkey: %d wrong tries, cooling down for %d min", MAX_TRIES, COOLDOWN_S // 60)
        self._save()
        return "wrong"

    def tries_left(self) -> int:
        return MAX_TRIES - self.fails

    def cooldown_left_min(self) -> int:
        return max(1, int((self.cooldown_until - time.time() + 59) // 60))

    def lock_now(self) -> None:
        self.unlocked_until = 0.0
        self._save()

    # ---------- persistence ----------
    def _load(self) -> None:
        if not self.path:
            return
        try:
            d = json.loads(self.path.read_text())
            self.unlocked_until = float(d.get("unlocked_until", 0))
            self.fails = int(d.get("fails", 0))
            self.cooldown_until = float(d.get("cooldown_until", 0))
        except (OSError, ValueError, TypeError, AttributeError):
            pass

    def _save(self) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"unlocked_until": self.unlocked_until, "fails": self.fails,
                                       "cooldown_until": self.cooldown_until}))
            os.chmod(tmp, 0o600)
            tmp.replace(self.path)
        except OSError as e:
            log.warning("could not save %s: %s", self.path, e)
