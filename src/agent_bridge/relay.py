"""Several macOS accounts on one Telegram bot.

Telegram lets only one process read a bot's updates (getUpdates). The **hub** (one account) reads them
and forwards each update over loopback to the **node** (another account's bridge) it is meant for.
Every instance sends its own replies with the same bot token, so a node never polls Telegram.

Where an update goes, in order:
  1. from someone other than the allowed user ...... the hub (its guard ignores it)
  2. /user and its buttons .......................... the hub
  3. a button tap, or a reply to a message ......... the instance that sent that message
  4. screen / remote / volume / lock / Mac menu .... the instance of the user on the screen
  5. everything else ............................... the active user, picked with /user
"""

from __future__ import annotations

import asyncio
import getpass
import json
import logging
import os
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

import aiohttp
from telegram import Message, Update
from telegram.ext import ExtBot
from telegram.request import HTTPXRequest

from .config import CONFIG_DIR, Settings, console_user

log = logging.getLogger(__name__)

SENT_FILE = CONFIG_DIR / "sent_ids.json"
ROUTE_FILE = CONFIG_DIR / "route.json"
MAX_IDS = 5000
HEADER = "X-Relay-Token"
DISPLAY_CMDS = {"screen", "remote", "vol", "lock", "mac"}
TIMEOUT = aiohttp.ClientTimeout(total=5)


class SentIds:
    """Ids of the last MAX_IDS messages this instance sent, kept across restarts."""

    def __init__(self, path: Path | None = None, cap: int = MAX_IDS):
        self.path = path
        self.cap = cap
        self._order: deque[int] = deque()
        self._set: set[int] = set()
        self._unsaved = 0
        if path:
            try:
                for mid in json.loads(path.read_text())[-cap:]:
                    self.add(int(mid), save=False)
            except (OSError, ValueError, TypeError):
                pass

    def add(self, mid: int, save: bool = True) -> None:
        if mid in self._set:
            return
        self._order.append(mid)
        self._set.add(mid)
        while len(self._order) > self.cap:
            self._set.discard(self._order.popleft())
        self._unsaved += 1
        if save and self._unsaved >= 25:
            self.save()

    def __contains__(self, mid: object) -> bool:
        return mid in self._set

    def __len__(self) -> int:
        return len(self._order)

    def save(self) -> None:
        if not self.path:
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(list(self._order)))
            os.chmod(tmp, 0o600)
            tmp.replace(self.path)
            self._unsaved = 0
        except OSError as e:
            log.warning("could not save %s: %s", self.path, e)


class OwnedBot(ExtBot):
    """ExtBot that remembers the id of every message it sends or edits, so taps on them come back here."""

    __slots__ = ()
    sent: ClassVar[SentIds] = SentIds()

    async def _send_message(self, endpoint, data, *args, **kwargs):
        res = await super()._send_message(endpoint, data, *args, **kwargs)
        if isinstance(res, Message):
            OwnedBot.sent.add(res.message_id)
        return res


def make_bot(token: str, sent_path: Path | None = SENT_FILE) -> OwnedBot:
    OwnedBot.sent = SentIds(sent_path)
    return OwnedBot(
        token,
        request=HTTPXRequest(connection_pool_size=256),
        get_updates_request=HTTPXRequest(connection_pool_size=1),
    )


def command_name(text: str) -> str | None:
    """`/vol@my_bot 30` -> `vol`."""
    if not text.startswith("/"):
        return None
    return text.split(maxsplit=1)[0][1:].split("@", 1)[0].lower() or None


@dataclass
class Peer:
    name: str
    port: int
    mac_user: str | None = None  # learned from /relay/ping


class Router:
    """Hub side: decides which instance handles an update and forwards it there."""

    def __init__(self, settings: Settings, display_texts: tuple[str, ...] = (), route_file: Path | None = ROUTE_FILE):
        self.s = settings
        self.me = settings.name
        self.peers = {n: Peer(n, p) for n, p in settings.nodes if n != settings.name}
        self.display_texts = set(display_texts)
        self.route_file = route_file
        self.active = self.me
        self._http: aiohttp.ClientSession | None = None
        try:
            saved = json.loads(route_file.read_text()).get("active") if route_file else None
        except (OSError, ValueError, AttributeError):
            saved = None
        if saved in self.names():
            self.active = saved

    def names(self) -> list[str]:
        return [self.me, *self.peers]

    def set_active(self, name: str) -> bool:
        if name not in self.names():
            return False
        self.active = name
        if self.route_file:
            try:
                self.route_file.parent.mkdir(parents=True, exist_ok=True)
                self.route_file.write_text(json.dumps({"active": name}))
            except OSError as e:
                log.warning("could not save %s: %s", self.route_file, e)
        return True

    # ---------- talking to nodes ----------
    def _session(self) -> aiohttp.ClientSession:
        if self._http is None or self._http.closed:
            self._http = aiohttp.ClientSession(timeout=TIMEOUT, headers={HEADER: self.s.relay_token})
        return self._http

    def _url(self, name: str, path: str) -> str:
        return f"http://127.0.0.1:{self.peers[name].port}{path}"

    async def forward(self, name: str, update: Update) -> bool:
        if name not in self.peers:
            return False
        try:
            async with self._session().post(self._url(name, "/relay"), json=update.to_dict()) as r:
                return r.status == 200
        except (aiohttp.ClientError, TimeoutError) as e:
            log.info("relay to %s failed: %s", name, e)
            return False

    async def ping(self, name: str) -> dict | None:
        """{name, user, console, role} from a node, or None when it isn't running."""
        if name not in self.peers:
            return None
        try:
            async with self._session().get(self._url(name, "/relay/ping")) as r:
                info = await r.json() if r.status == 200 else None
        except (aiohttp.ClientError, TimeoutError, ValueError):
            return None
        if info:
            self.peers[name].mac_user = info.get("user")
        return info

    async def ping_all(self) -> dict[str, dict | None]:
        names = list(self.peers)
        res = await asyncio.gather(*(self.ping(n) for n in names))
        return dict(zip(names, res, strict=True))

    async def _owns(self, name: str, mid: int) -> bool:
        try:
            async with self._session().get(self._url(name, "/relay/owns"), params={"mid": str(mid)}) as r:
                return r.status == 200 and bool((await r.json()).get("owns"))
        except (aiohttp.ClientError, TimeoutError, ValueError):
            return False

    async def owner_of(self, mid: int) -> str | None:
        if mid in OwnedBot.sent:
            return self.me
        names = list(self.peers)
        hits = await asyncio.gather(*(self._owns(n, mid) for n in names))
        return next((n for n, hit in zip(names, hits, strict=True) if hit), None)

    async def console_instance(self) -> str | None:
        """The instance running as the user on the screen, if any."""
        cu = console_user()
        if not cu or cu == getpass.getuser():
            return self.me
        for name, peer in self.peers.items():
            if peer.mac_user == cu:
                return name
        infos = await self.ping_all()
        return next((n for n, info in infos.items() if info and info.get("user") == cu), None)

    # ---------- the decision ----------
    async def target_for(self, update: Update) -> str:
        user = update.effective_user
        if not user or user.id != self.s.allowed_user_id:
            return self.me
        cq = update.callback_query
        if cq:
            if (cq.data or "").startswith("usr:"):
                return self.me
            mid = cq.message.message_id if cq.message else None
            return (await self.owner_of(mid) if mid else None) or self.active
        msg = update.effective_message
        if not msg:
            return self.active
        text = (msg.text or "").strip()
        cmd = command_name(text)
        if cmd in ("user", "logout"):
            return self.me
        if msg.reply_to_message:
            owner = await self.owner_of(msg.reply_to_message.message_id)
            if owner:
                return owner
        if cmd in DISPLAY_CMDS or text in self.display_texts:
            return await self.console_instance() or self.active
        return self.active

    async def close(self) -> None:
        if self._http and not self._http.closed:
            await self._http.close()
