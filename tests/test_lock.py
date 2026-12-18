import asyncio
import datetime as dt
from types import SimpleNamespace

import pytest
from telegram import Update
from telegram.ext import ApplicationHandlerStop

from agent_bridge import bot, lock
from agent_bridge.lock import BotLock, check_passkey, hash_passkey, next_reset

ME = 42


def ts(y, mo, d, h, mi=0):
    return dt.datetime(y, mo, d, h, mi).timestamp()


# ---------------- hashing ----------------
def test_hash_round_trip_case_sensitive_and_salted():
    h = hash_passkey("Secret1")
    assert h.startswith("scrypt:") and "Secret1" not in h
    assert check_passkey("Secret1", h) and check_passkey("  Secret1 \n", h)
    assert not check_passkey("secret1", h) and not check_passkey("", h)
    assert hash_passkey("Secret1") != h  # new salt each time
    assert not check_passkey("Secret1", "garbage") and not check_passkey("Secret1", "md5:a:b")
    with pytest.raises(ValueError):
        hash_passkey("   ")


# ---------------- schedule ----------------
@pytest.mark.parametrize(
    ("now", "want"),
    [
        (ts(2026, 12, 18, 4, 59), ts(2026, 12, 18, 5)),
        (ts(2026, 12, 18, 5, 0), ts(2026, 12, 19, 5)),
        (ts(2026, 12, 18, 23, 30), ts(2026, 12, 19, 5)),
        (ts(2026, 12, 31, 9), ts(2027, 1, 1, 5)),
    ],
)
def test_next_reset(now, want):
    assert next_reset(now, 5) == want


# ---------------- lock state ----------------
@pytest.fixture
def lk(tmp_path):
    return BotLock(hash_passkey("Secret1"), 5, tmp_path / "lock.json")


def test_unlock_lasts_until_reset_and_survives_restart(lk, tmp_path):
    assert lk.locked
    assert lk.try_unlock("Secret1") == "ok" and not lk.locked
    assert lk.unlocked_until == next_reset(hour=5)
    again = BotLock(lk.hash, 5, tmp_path / "lock.json")
    assert not again.locked  # a restart keeps it unlocked
    again.lock_now()
    assert BotLock(lk.hash, 5, tmp_path / "lock.json").locked
    assert (tmp_path / "lock.json").stat().st_mode & 0o777 == 0o600


def test_wrong_tries_start_a_cooldown(lk, tmp_path, monkeypatch):
    for i in range(lock.MAX_TRIES - 1):
        assert lk.try_unlock("nope") == "wrong"
        assert lk.tries_left() == lock.MAX_TRIES - 1 - i
    assert lk.try_unlock("nope") == "wrong"  # the 5th starts the cooldown
    assert lk.try_unlock("Secret1") == "cooldown"  # even the right one waits
    assert BotLock(lk.hash, 5, tmp_path / "lock.json").try_unlock("Secret1") == "cooldown"  # saved
    later = lk.cooldown_until + 1
    monkeypatch.setattr(lock.time, "time", lambda: later)
    assert lk.try_unlock("Secret1") == "ok"


def test_no_hash_means_never_locked(tmp_path):
    assert not BotLock("", 5, tmp_path / "l.json").locked


# ---------------- gate (bot.py) ----------------
class FakeBot:
    def __init__(self):
        self.sent, self.deleted, self.alerts = [], [], []

    async def send_message(self, chat_id, text, **kw):
        self.sent.append(text)

    async def delete_message(self, chat_id, message_id):
        self.deleted.append(message_id)

    async def answer_callback_query(self, qid, text=None, show_alert=False):
        self.alerts.append(text)


def ctx_for(lk):
    state = SimpleNamespace(s=SimpleNamespace(allowed_user_id=ME))
    return SimpleNamespace(bot=FakeBot(), bot_data={"lock": lk, "state": state})


def msg(text, user=ME, mid=7):
    return Update.de_json({"update_id": 1, "message": {
        "message_id": mid, "date": 0, "chat": {"id": user, "type": "private"},
        "from": {"id": user, "is_bot": False, "first_name": "A"}, "text": text}}, None)


def tap(user=ME):
    return Update.de_json({"update_id": 2, "callback_query": {
        "id": "q", "chat_instance": "c", "data": "c:1:0", "from": {"id": user, "is_bot": False, "first_name": "A"},
        "message": {"message_id": 5, "date": 0, "chat": {"id": user, "type": "private"}}}}, None)


async def test_gate_unlocks_with_passkey_and_deletes_it(lk):
    ctx = ctx_for(lk)
    with pytest.raises(ApplicationHandlerStop):
        await bot.gate(msg("wrong one", mid=8), ctx)
    with pytest.raises(ApplicationHandlerStop):
        await bot.gate(msg("Secret1", mid=9), ctx)
    assert ctx.bot.deleted == [8, 9]  # neither attempt stays in the chat
    assert "Wrong passkey" in ctx.bot.sent[0] and "Unlocked until" in ctx.bot.sent[1]
    assert not lk.locked
    await bot.gate(msg("/status"), ctx)  # unlocked: passes through (no exception)


async def test_gate_blocks_commands_taps_and_buttons_while_locked(lk):
    ctx = ctx_for(lk)
    for text in ("/status", bot.KB_MENU):
        with pytest.raises(ApplicationHandlerStop):
            await bot.gate(msg(text), ctx)
    assert ctx.bot.sent == [bot.LOCKED_NOTE, bot.LOCKED_NOTE] and ctx.bot.deleted == []
    assert lk.tries_left() == lock.MAX_TRIES  # commands and buttons aren't counted as tries
    with pytest.raises(ApplicationHandlerStop):
        await bot.gate(tap(), ctx)
    assert ctx.bot.alerts and "passkey" in ctx.bot.alerts[0]


async def test_gate_ignores_other_users_and_unlocked_or_disabled_lock(lk, tmp_path):
    await bot.gate(msg("hi", user=999), ctx_for(lk))  # guard() handles strangers
    await bot.gate(msg("hi"), ctx_for(None))
    await bot.gate(msg("hi"), ctx_for(BotLock("", 5, tmp_path / "x.json")))


# ---------------- daily reset ----------------
class FakeSession:
    def __init__(self, busy=False):
        self.busy = busy
        self.queue = asyncio.Queue()
        self.resets = []

    async def reset(self, cancel_prompts=True):
        self.resets.append(cancel_prompts)


class FakeMessenger:
    def __init__(self):
        self.sent = []

    async def send(self, text, silent=False, markup=None):
        self.sent.append(text)


async def test_new_day_locks_resets_idle_sessions_and_waits_for_busy(lk, monkeypatch):
    lk.try_unlock("Secret1")

    class Web:
        async def end_remote(self):
            return 1

    idle, busy = FakeSession(), FakeSession(busy=True)
    state = SimpleNamespace(web=Web(), attachments=["x"], sessions={"a": idle, "b": busy}, messenger=FakeMessenger())
    app = SimpleNamespace(bot_data={"state": state, "lock": lk})
    real_sleep = asyncio.sleep
    monkeypatch.setattr(bot.asyncio, "sleep", lambda s: real_sleep(0.01))
    await bot.new_day(app)
    assert lk.locked and state.attachments == []
    assert idle.resets == [False]  # other sessions' pending questions are kept
    assert busy.resets == []  # the running task finishes first
    text = state.messenger.sent[0]
    assert "New day" in text and "remote screen closed" in text and "<b>b</b>" in text and "passkey" in text
    busy.busy = False
    await real_sleep(0.05)
    assert busy.resets == [False]
