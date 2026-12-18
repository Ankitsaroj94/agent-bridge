"""Telegram helpers: safe sending, live-edited status messages, and approval prompts."""

from __future__ import annotations

import asyncio
import html
import itertools
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest, RetryAfter, TelegramError

log = logging.getLogger(__name__)
MAX_LEN = 3900
TAG = ""  # "👤 <b>name</b> · " when several Mac accounts share the bot (set_tag), so replies show their account


def set_tag(name: str | None) -> None:
    global TAG
    TAG = f"👤 <b>{html.escape(name, quote=False)}</b> · " if name else ""


def esc(s: str) -> str:
    return html.escape(s, quote=False)


def clip(s: str, n: int) -> str:
    s = s.strip()
    return s if len(s) <= n else s[: n - 1] + "…"


class Messenger:
    def __init__(self, bot: Bot, chat_id: int):
        self.bot = bot
        self.chat_id = chat_id

    async def send(self, text: str, *, silent: bool = False, markup=None) -> int | None:
        """Send HTML text, split into chunks if needed. Returns the last message id."""
        text = TAG + text
        chunks = [text[i : i + MAX_LEN] for i in range(0, len(text), MAX_LEN)] or [""]
        mid = None
        for i, chunk in enumerate(chunks):
            mid = await self._call(
                self.bot.send_message,
                chat_id=self.chat_id,
                text=chunk,
                parse_mode="HTML",
                disable_notification=silent,
                disable_web_page_preview=True,
                reply_markup=markup if i == len(chunks) - 1 else None,
            )
        return mid

    async def send_document(self, path: str, caption: str = "") -> int | None:
        """Upload a local file to the chat (Bot API limit: 50 MB)."""
        data = await asyncio.to_thread(Path(path).read_bytes)
        res = await self.bot.send_document(
            chat_id=self.chat_id,
            document=data,
            filename=Path(path).name,
            caption=clip(caption, 1000) or None,
            read_timeout=600,
            write_timeout=600,
            connect_timeout=60,
        )
        return getattr(res, "message_id", None)

    async def send_photo(self, path: str, caption: str = "", markup=None) -> int | None:
        """Send an image as a (compressed) photo, with an optional HTML caption and buttons."""
        data = await asyncio.to_thread(Path(path).read_bytes)
        return await self._call(
            self.bot.send_photo,
            chat_id=self.chat_id,
            photo=data,
            caption=clip(caption, 1000) or None,
            parse_mode="HTML",
            reply_markup=markup,
            read_timeout=120,
            write_timeout=120,
        )

    async def edit(self, message_id: int, text: str, markup=None) -> None:
        await self._call(
            self.bot.edit_message_text,
            chat_id=self.chat_id,
            message_id=message_id,
            text=clip(TAG + text, MAX_LEN),
            parse_mode="HTML",
            disable_web_page_preview=True,
            reply_markup=markup,
        )

    async def _call(self, fn, **kw):
        for attempt in range(4):
            try:
                res = await fn(**kw)
                return getattr(res, "message_id", None)
            except RetryAfter as e:
                await asyncio.sleep(float(e.retry_after) + 0.5)
            except BadRequest as e:
                if "not modified" in str(e).lower():
                    return None
                if "parse" in str(e).lower() and kw.get("parse_mode"):
                    # Fall back to plain text if HTML was malformed.
                    kw["parse_mode"] = None
                    continue
                log.warning("telegram bad request: %s", e)
                return None
            except TelegramError as e:
                log.warning("telegram error (%s), retry %d", e, attempt)
                await asyncio.sleep(1 + attempt)
        return None


class LiveBlock:
    """One Telegram message that is edited in place (activity log / checklist)."""

    def __init__(self, m: Messenger, header: str, max_lines: int = 18, min_interval: float = 2.5):
        self.m = m
        self.header = header
        self.lines: list[str] = []
        self.max_lines = max_lines
        self.min_interval = min_interval
        self.message_id: int | None = None
        self.markup = None  # optional inline buttons kept on every edit
        self._dirty = False
        self._last = 0.0
        self._lock = asyncio.Lock()

    def set_lines(self, lines: list[str]) -> None:
        self.lines = lines
        self._dirty = True

    def add(self, line: str) -> None:
        self.lines.append(line)
        self.lines = self.lines[-self.max_lines :]
        self._dirty = True

    def render(self) -> str:
        return self.header + "\n" + "\n".join(self.lines)

    async def flush(self, force: bool = False) -> None:
        async with self._lock:
            if not self._dirty:
                return
            if not force and time.monotonic() - self._last < self.min_interval:
                return
            text = self.render()
            if self.message_id is None:
                self.message_id = await self.m.send(text, silent=True, markup=self.markup)
            else:
                await self.m.edit(self.message_id, text, self.markup)
            self._dirty = False
            self._last = time.monotonic()


@dataclass
class Pending:
    future: asyncio.Future
    options: list[str]
    message_id: int | None = None
    prompt: str = ""
    extra: dict = field(default_factory=dict)


class Prompter:
    """Sends button prompts and waits for the tap (or a typed reply)."""

    _ids = itertools.count(1)

    def __init__(self) -> None:
        self.pending: dict[str, Pending] = {}
        # A future waiting for the next free-text message from the user.
        self.text_waiter: asyncio.Future | None = None

    async def choose(
        self,
        m: Messenger,
        prompt: str,
        options: list[str],
        *,
        timeout: float,
        columns: int = 2,
        allow_text: bool = False,
    ) -> str | None:
        rid = str(next(self._ids))
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        buttons = [
            InlineKeyboardButton(clip(opt, 40), callback_data=f"c:{rid}:{i}")
            for i, opt in enumerate(options)
        ]
        rows = [buttons[i : i + columns] for i in range(0, len(buttons), columns)]
        if allow_text:
            prompt += "\n\n<i>…or just type your answer.</i>"
        p = Pending(future=fut, options=options, prompt=prompt)
        self.pending[rid] = p
        if allow_text:
            self.text_waiter = fut
        p.message_id = await m.send(prompt, markup=InlineKeyboardMarkup(rows))
        try:
            return await asyncio.wait_for(fut, timeout)
        except TimeoutError:
            return None
        finally:
            self.pending.pop(rid, None)
            if self.text_waiter is fut:
                self.text_waiter = None
            if p.message_id:
                chosen = fut.result() if fut.done() and not fut.cancelled() else None
                chosen = chosen if chosen is not None else "⏱ timed out / cancelled"
                await m.edit(p.message_id, f"{prompt}\n\n➡️ <b>{esc(str(chosen))}</b>")

    async def ask_text(self, m: Messenger, prompt: str, *, timeout: float) -> str | None:
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self.text_waiter = fut
        await m.send(prompt)
        try:
            return await asyncio.wait_for(fut, timeout)
        except TimeoutError:
            return None
        finally:
            if self.text_waiter is fut:
                self.text_waiter = None

    def resolve_button(self, rid: str, idx: int) -> bool:
        p = self.pending.get(rid)
        if not p or p.future.done() or not (0 <= idx < len(p.options)):
            return False
        p.future.set_result(p.options[idx])
        return True

    def resolve_text(self, text: str) -> bool:
        fut = self.text_waiter
        if fut and not fut.done():
            fut.set_result(text)
            return True
        return False

    def cancel_all(self) -> None:
        # Resolve with None (treated as "denied") instead of cancelling, so callers never see CancelledError.
        for p in list(self.pending.values()):
            if not p.future.done():
                p.future.set_result(None)
        if self.text_waiter and not self.text_waiter.done():
            self.text_waiter.set_result(None)
        self.text_waiter = None
