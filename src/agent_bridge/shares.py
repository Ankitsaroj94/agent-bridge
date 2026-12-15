"""Token registry for share links, upload links and remote-screen sessions."""

from __future__ import annotations

import json
import logging
import os
import secrets
import time
from dataclasses import asdict, dataclass
from pathlib import Path

log = logging.getLogger(__name__)

KINDS = ("file", "dir", "upload", "remote")
PERSISTED = {"file", "dir", "upload"}  # remote tokens live in memory only, so a restart ends them


@dataclass
class Share:
    token: str
    kind: str
    path: str
    expires: float
    label: str = ""
    used: bool = False  # set on first visit (the bot announces first remote connections)

    @property
    def expired(self) -> bool:
        return time.time() >= self.expires

    def left(self) -> str:
        s = max(0, int(self.expires - time.time()))
        return f"{s // 3600}h {s % 3600 // 60}m" if s >= 3600 else f"{s // 60}m"


class ShareRegistry:
    def __init__(self, store: Path | None):
        self.store = store
        self.items: dict[str, Share] = {}
        self._load()

    def _load(self) -> None:
        if not self.store or not self.store.exists():
            return
        try:
            for d in json.loads(self.store.read_text()):
                sh = Share(**d)
                if sh.kind in PERSISTED and not sh.expired:
                    self.items[sh.token] = sh
        except (OSError, ValueError, TypeError) as e:
            log.warning("could not read %s: %s", self.store, e)

    def _save(self) -> None:
        if not self.store:
            return
        data = [asdict(s) for s in self.items.values() if s.kind in PERSISTED and not s.expired]
        self.store.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.store.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        os.chmod(tmp, 0o600)
        tmp.replace(self.store)

    def create(self, kind: str, path: Path | str, ttl_s: float, label: str = "") -> Share:
        assert kind in KINDS
        sh = Share(secrets.token_urlsafe(24), kind, str(path), time.time() + ttl_s, label)
        self.items[sh.token] = sh
        self._save()
        return sh

    def get(self, token: str, kind: str | None = None) -> Share | None:
        sh = self.items.get(token)
        if not sh:
            return None
        if sh.expired:
            self.revoke(token)
            return None
        return sh if kind is None or sh.kind == kind else None

    def revoke(self, token: str) -> bool:
        gone = self.items.pop(token, None)
        if gone:
            self._save()
        return gone is not None

    def revoke_kind(self, kind: str) -> int:
        toks = [t for t, s in self.items.items() if s.kind == kind]
        for t in toks:
            self.items.pop(t)
        if toks:
            self._save()
        return len(toks)

    def active(self, kind: str | None = None) -> list[Share]:
        for t in [t for t, s in self.items.items() if s.expired]:
            self.items.pop(t)
        return sorted(
            (s for s in self.items.values() if kind is None or s.kind == kind), key=lambda s: s.expires
        )
