"""Telegram bot: receives tasks from your phone and runs them through Claude (+ Cursor),
and controls the Mac itself (menus, file links, live remote screen)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from . import input_events as ie
from . import mac, menus, telegram_ui
from .config import CONFIG_DIR, console_user, load_settings, on_console
from .files import INBOX, TG_DOWNLOAD_LIMIT, human_size, resolve_path, unique_path
from .lock import BotLock, next_reset
from .relay import OwnedBot, Router, make_bot
from .state import CLAUDE_MODELS, BridgeState
from .telegram_ui import Messenger, clip, esc
from .webserver import WebServer

log = logging.getLogger("agent_bridge")

HELP = """<b>Agent Bridge</b>: send a task as a normal message and Claude runs it in the current project.

<b>Tasks</b>
• plain message: a new task, or a follow-up in the same session
• /model: pick 🟠 Claude or 🟣 Cursor, then its model. With Cursor picked, tasks run in Cursor directly
• /cursor &lt;task&gt;: Claude plans, Cursor implements, Claude reviews and tests
• /claude &lt;task&gt;: Claude does everything itself (even when Cursor is picked)
• /plan &lt;task&gt;: plan only · /review: review changes · /test: run tests

<b>Projects &amp; folders</b>
• /projects · /use &lt;name or ~/folder&gt; · /new: fresh session
• /browse: tap through any folder; tap a file to send, share or give it to Claude

<b>Files (straight Mac ⇄ phone over Tailscale, no cloud)</b>
• /share &lt;path&gt;: download link for a file or folder (any size)
• /upload: link to send files of any size from the phone to the Mac
• /links: active links (revoke) · /file &lt;path&gt;: send via Telegram
• send a photo/file/voice: saved to ~/Downloads/Telegram and given to your next task

<b>Sessions you start on the Mac</b>
• Claude Code and Cursor sessions you run on the Mac report here automatically: a live card per task, per project
• /local: all of them by project, with 🛑 Stop and 💬 Message
• away from the Mac (3+ min idle): approve their permission requests here, and reply to a "Done" message to give that session its next instruction

<b>Mac control</b>
• /mac: menu for screen, media, system, power, clipboard, camera, apps
• /screen: screenshot · /remote: live screen you can tap and type on (/remote off ends it)
• /sys: battery, CPU, RAM, disk, network · /vol &lt;0-100&gt; · /clip [text] · /lock
• /perm: check Tailscale and macOS permissions

<b>Quick (no AI)</b>
• /git [args] · /sh &lt;command&gt;

<b>Mac accounts</b>
• /user: switch which macOS account gets your tasks (when the bridge runs in more than one)

<b>Passkey</b>
• /logout: lock the bot now (it also locks every day at the reset hour, 5 am by default)

<b>Control</b>
• /menu: tap-buttons for everything · /model [claude|cursor &lt;model id&gt;] · /mode · /status · /stop · /yolo on|off
"""

MODES = {
    "ask": "🔐 Ask before every action",
    "edits": "✏️ Auto-approve file edits, ask for the rest",
    "yolo": "⚡ Skip all permissions",
}
REVIEW_PROMPT = (
    "[FORCE CLAUDE] Review the uncommitted changes in this project (git diff, plus untracked files). "
    "Look for bugs, missed edge cases and style problems. Do not edit anything; report findings "
    "ranked by severity with file:line."
)
TEST_PROMPT = (
    "[FORCE CLAUDE] Run this project's static analysis/linter and its test suite (pick the right "
    "commands for the stack). Do not change code. Report pass/fail counts and each failure briefly, "
    "then ask me whether to fix them."
)

# Persistent buttons that replace the phone keyboard's top row.
KB_MENU, KB_SHOT, KB_REMOTE, KB_STATUS, KB_LOCAL = "🎛 Menu", "📸 Screen", "📺 Remote", "📊 Status", "🖥 Local"
KB_TEXTS = {KB_MENU, KB_SHOT, KB_REMOTE, KB_STATUS, KB_LOCAL}
REPLY_KB = ReplyKeyboardMarkup(
    [[KB_MENU, KB_LOCAL, KB_SHOT], [KB_REMOTE, KB_STATUS]], resize_keyboard=True, is_persistent=True,
    input_field_placeholder="Task for Claude, or tap a button",
)


def authorized(update: Update, state: BridgeState) -> bool:
    user = update.effective_user
    return bool(user and state.s.allowed_user_id and user.id == state.s.allowed_user_id)


async def guard(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> BridgeState | None:
    state: BridgeState = ctx.bot_data["state"]
    if state.s.allowed_user_id is None:
        uid = update.effective_user.id if update.effective_user else "?"
        if update.effective_message:
            await update.effective_message.reply_text(
                f"Setup step: your Telegram user id is {uid}.\n"
                f"Add ALLOWED_USER_ID={uid} to {CONFIG_DIR}/.env and restart the bridge."
            )
        return None
    if not authorized(update, state):
        log.warning("ignored message from unauthorized user %s", update.effective_user)
        return None
    if state.messenger is None or state.messenger.chat_id != update.effective_chat.id:
        state.messenger = Messenger(ctx.bot, update.effective_chat.id)
        for sess in state.sessions.values():
            sess.m = state.messenger
        state.monitor.m = state.messenger
    return state


def args_text(update: Update) -> str:
    """Everything after the command, spaces kept (paths can contain several spaces)."""
    msg = update.effective_message
    return (msg.text or "").partition(" ")[2].strip() if msg else ""


async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state:
        return
    cur = f"\nCurrent project: <b>{esc(state.project)}</b>" if state.project else "\nNo project selected: use /projects"
    await state.messenger.send(HELP + cur, markup=REPLY_KB)


async def cmd_projects(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state:
        return
    state.refresh_projects()
    if not state.project_list:
        await state.messenger.send(f"No git repos found under {esc(str(state.s.projects_root))}")
        return
    rows = [
        [InlineKeyboardButton(clip(n, 60), callback_data=f"u:{i}")]
        for i, n in enumerate(state.project_list[:90])
    ]
    await state.messenger.send("📁 Pick a project:", markup=InlineKeyboardMarkup(rows))


async def cmd_use(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state:
        return
    query = args_text(update)
    if not query:
        await cmd_projects(update, ctx)
        return
    if query.startswith(("/", "~")):
        p = Path(query).expanduser()
        if p.is_dir():
            await state.select_project(state.add_folder(p))
        elif p.exists():
            await state.messenger.send("That is a file. Send it with /file or share it with /share, or pick its folder.")
        else:
            await state.messenger.send(f"Folder not found: {esc(query)}")
        return
    state.refresh_projects()
    hits = state.match(query)
    if len(hits) == 1:
        await state.select_project(hits[0])
    elif not hits:
        await state.messenger.send(f"No project matches “{esc(query)}”. Try /projects.")
    else:
        rows = [[InlineKeyboardButton(clip(n, 60), callback_data=f"u:{state.project_list.index(n)}")] for n in hits[:20]]
        await state.messenger.send("Several matches:", markup=InlineKeyboardMarkup(rows))


async def cmd_browse(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state:
        return
    if arg := args_text(update):
        p = resolve_path(state.cwd, arg)
        state.browse_dir = p if p.is_dir() else p.parent
    elif state.project and state.project in state.projects:
        state.browse_dir = state.projects[state.project]
    await menus.show_browser(state)


async def cmd_file(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state:
        return
    if not (arg := args_text(update)):
        await state.messenger.send("Usage: /file &lt;path&gt; (relative to the current folder, or ~/…)")
        return
    await menus.send_file(state, resolve_path(state.cwd, arg))


async def cmd_share(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state:
        return
    if not (arg := args_text(update)):
        await state.messenger.send("Usage: /share &lt;file or folder&gt; (relative to the current project, or ~/…)\nOr tap a file in /browse.")
        return
    await menus.share_path(state, resolve_path(state.cwd, arg))


async def cmd_upload(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if state := await guard(update, ctx):
        await menus.send_upload_link(state)


async def cmd_links(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if state := await guard(update, ctx):
        await menus.show(state, "links")


async def cmd_mac(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if state := await guard(update, ctx):
        await menus.show(state, "mac")


async def cmd_screen(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if state := await guard(update, ctx):
        await menus.send_screenshot(state, full=args_text(update).lower() in {"full", "hd"})


async def cmd_remote(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state:
        return
    if args_text(update).lower() in {"off", "end", "stop"}:
        n = await state.web.end_remote() if state.web else 0
        await state.messenger.send(f"🛑 Ended {n} remote session(s).")
    else:
        await menus.open_remote(state)


async def cmd_sys(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if state := await guard(update, ctx):
        await menus.show(state, "sys")


async def cmd_vol(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state:
        return
    arg = args_text(update)
    if arg.lstrip("+-").isdigit():
        await state.messenger.send(await (mac.change_volume(int(arg)) if arg[0] in "+-" else mac.set_volume(int(arg))))
    elif arg in {"mute", "unmute"}:
        await state.messenger.send(await mac.toggle_mute())
    else:
        await menus.show(state, "media")


async def cmd_clip(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state:
        return
    text = args_text(update)
    await state.messenger.send(await (mac.clipboard_set(text) if text else mac.clipboard_get()))


async def cmd_lock(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if state := await guard(update, ctx):
        await state.messenger.send(await mac.lock())


async def cmd_perm(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if state := await guard(update, ctx):
        await state.messenger.send(await menus.perm_report(state))


async def cmd_local(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if state := await guard(update, ctx):
        await menus.show(state, "local")


async def local_action(state: BridgeState, q, data: str) -> None:
    """Buttons on local-session cards: lc:<s|m|r|f|list>:<n>"""
    _, kind, n = data.split(":")
    mon, m = state.monitor, state.messenger
    if kind == "list":
        await q.answer()
        await menus.show(state, "local", q.message.message_id if q.message else None)
        return
    s = mon.session_by_n(int(n))
    if not s:
        await q.answer("That session is gone")
        return
    if kind == "s":
        await q.answer(mon.stop(s.n))
    elif kind == "f":
        await q.answer("✔️ Finished" if mon.finish(s.n) else "Already finished")
    elif kind in ("m", "r"):
        await q.answer()
        verb = "reply" if kind == "r" else "message"
        text = await state.prompter.ask_text(
            m, f"💬 Your {verb} for {s.label} (on the Mac):\n<i>(or /cancel)</i>", timeout=300
        )
        if text and text.strip().lower() not in {"/cancel", "cancel"}:
            await m.send(mon.queue(s.n, text.strip()), silent=True)
        else:
            await m.send("Cancelled.", silent=True)


# ---------- passkey lock and the daily reset (lock.py) ----------
LOCKED_NOTE = "🔒 Locked: send your passkey to start."


async def gate(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Hub only, runs before everything else: while locked, the only thing it accepts is the passkey."""
    lock: BotLock | None = ctx.bot_data.get("lock")
    if not lock or not lock.locked or not authorized(update, ctx.bot_data["state"]):
        return
    q = update.callback_query
    if q:
        with contextlib.suppress(Exception):
            await ctx.bot.answer_callback_query(q.id, "🔒 Locked: send your passkey in the chat first.", show_alert=True)
        raise ApplicationHandlerStop
    msg = update.message
    chat = update.effective_chat
    if not msg or not chat:
        raise ApplicationHandlerStop
    text = (msg.text or "").strip()
    if text and not text.startswith("/") and text not in KB_TEXTS:
        result = lock.try_unlock(text)
        with contextlib.suppress(Exception):  # keep the passkey out of the chat history
            await ctx.bot.delete_message(chat.id, msg.message_id)
        if result == "ok":
            reply = f"🔓 Unlocked until {lock.until_text()}. Send /help to see what I can do."
        elif result == "cooldown" or lock.cooldown_until > time.time():
            reply = f"⏳ Too many wrong tries. Wait {lock.cooldown_left_min()} min, then send your passkey."
        else:
            reply = f"🔒 Wrong passkey. {lock.tries_left()} tries left."
    else:
        reply = LOCKED_NOTE
    await ctx.bot.send_message(chat.id, reply)
    raise ApplicationHandlerStop


async def cmd_logout(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state:
        return
    lock: BotLock | None = ctx.bot_data.get("lock")
    if not lock or not lock.enabled:
        await state.messenger.send("No passkey is set. Set one on the Mac: <code>agent-bridge passkey set</code>")
        return
    lock.lock_now()
    await state.messenger.send("🔒 Locked. Send your passkey to start again.")


async def reset_when_idle(sess) -> None:
    while sess.busy or not sess.queue.empty():
        await asyncio.sleep(60)
    await sess.reset(cancel_prompts=False)


async def new_day(app: Application) -> None:
    """The daily reset: lock (hub, with a passkey), fresh sessions everywhere, remote screen closed."""
    state: BridgeState = app.bot_data["state"]
    lock: BotLock | None = app.bot_data.get("lock")
    if lock and lock.enabled:
        lock.lock_now()
    closed = await state.web.end_remote() if state.web else 0
    state.attachments.clear()
    waiting = []
    for name, sess in list(state.sessions.items()):
        if sess.busy or not sess.queue.empty():
            waiting.append(name)
            app.bot_data.setdefault("pending_resets", set()).add(asyncio.create_task(reset_when_idle(sess)))
        else:
            await sess.reset(cancel_prompts=False)
    log.info("daily reset: %d sessions (%d after their task), %d remote links", len(state.sessions), len(waiting), closed)
    if not state.messenger:
        return
    text = "🌅 New day: fresh sessions in every project" + (", remote screen closed" if closed else "") + "."
    if waiting:
        text += "\n⏳ Still running, made fresh when done: " + ", ".join(f"<b>{esc(n)}</b>" for n in waiting)
    if lock and lock.enabled:
        text += "\n🔒 Send your passkey to start."
    await state.messenger.send(text, silent=True)


async def daily_reset(app: Application) -> None:
    """Runs new_day at LOCK_HOUR every day. Short sleeps, so a Mac that slept through it resets on waking."""
    state: BridgeState = app.bot_data["state"]
    while True:
        due = next_reset(hour=state.s.lock_hour)
        while time.time() < due:
            await asyncio.sleep(min(60.0, max(1.0, due - time.time())))
        try:
            await new_day(app)
        except Exception:  # never let the loop die
            log.exception("daily reset failed")


# ---------- several Mac accounts (relay.py) ----------
async def route(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """Hub only, runs before every other handler: sends the update to the account it belongs to."""
    router: Router | None = ctx.bot_data.get("router")
    if not router:
        return
    target = await router.target_for(update)
    if target == router.me:
        return
    if not await router.forward(target, update):
        note = (f"⚫ <b>{esc(target)}</b> isn't reachable: log in to that Mac account (fast user switching keeps "
                f"it running) and check its bridge with <code>agent-bridge status</code> there.")
        if router.active == target:
            note += f"\nStill set to {esc(target)}: /user {esc(router.me)} switches back."
        if update.callback_query:
            with contextlib.suppress(Exception):
                await update.callback_query.answer(f"{target} is offline")
        if update.effective_chat:
            await ctx.bot.send_message(update.effective_chat.id, note, parse_mode="HTML")
    raise ApplicationHandlerStop


async def user_menu(router: Router) -> tuple[str, InlineKeyboardMarkup]:
    infos = await router.ping_all()
    lines, rows = ["👤 <b>Mac accounts</b>: tap one to send it your tasks, projects, /sh, /git and files."], []
    for i, name in enumerate(router.names()):
        info = {"console": on_console()} if name == router.me else infos.get(name)
        status = "⚫ offline" if info is None else "🖥 on screen" if info.get("console") else "🟢 running"
        mark = "✅ " if name == router.active else ""
        lines.append(f"{mark}<b>{esc(name)}</b>: {status}")
        rows.append([InlineKeyboardButton(f"{mark}{name}", callback_data=f"usr:{i}")])
    lines.append("<i>Screenshots, the live screen, volume and lock always use the account on screen.</i>")
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def switch_user(state: BridgeState, router: Router, name: str) -> None:
    assert state.messenger
    router.set_active(name)
    online = name == router.me or await router.ping(name) is not None
    await state.messenger.send(
        f"👤 Now working as <b>{esc(name)}</b>: tasks, projects, /sh, /git and files go to that account."
        + ("" if online else f"\n⚫ Its bridge isn't reachable yet: log in to {esc(name)} on the Mac.")
    )


async def cmd_user(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state:
        return
    router: Router | None = ctx.bot_data.get("router")
    if not router:
        await state.messenger.send(
            f"👤 Only this Mac account (<b>{esc(state.s.name)}</b>) is set up. To add another one, run "
            "<code>agent-bridge users add &lt;name&gt;</code> here and follow what it prints."
        )
        return
    want = args_text(update)
    if want:
        hits = [n for n in router.names() if n.lower() == want.lower()] or [
            n for n in router.names() if want.lower() in n.lower()]
        if len(hits) != 1:
            await state.messenger.send(f"No single account matches {esc(want)}. Accounts: "
                                       + ", ".join(esc(n) for n in router.names()))
            return
        await switch_user(state, router, hits[0])
        return
    text, markup = await user_menu(router)
    await state.messenger.send(text, markup=markup)


async def cmd_cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if state and not state.prompter.resolve_text("/cancel"):
        await state.messenger.send("Nothing to cancel.", silent=True)


async def run_task(state: BridgeState, text: str, *, plan_only: bool = False, route: str = "auto") -> None:
    if not state.project:
        await state.messenger.send("Pick a project first: /projects")
        return
    if state.attachments:
        listed = "\n".join(f"- {p}" for p in state.attachments)
        text += f"\n\n[Files the user sent from their phone (saved on this Mac), read them as needed:\n{listed}]"
        state.attachments = []
        route = "work"  # files need real reading, so use the work model
    sess = state.session(state.project)
    pos = sess.submit(text, plan_only=plan_only, route=route)
    if pos > 1:
        await state.messenger.send(f"🕒 Queued for <b>{esc(state.project)}</b> (position {pos - 1}).", silent=True)
    else:
        who = "🟠 Claude" if route == "claude" else state.engine_label()
        await state.messenger.send(f"🚀 Working on it in <b>{esc(state.project)}</b> · {esc(who)}…", silent=True)


async def cmd_cursor(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if state and ctx.args:
        await run_task(state, "[FORCE CURSOR] " + args_text(update), route="work")


async def cmd_claude(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if state and ctx.args:
        await run_task(state, "[FORCE CLAUDE] " + args_text(update), route="claude")


async def cmd_new(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state or not state.project:
        return
    await state.session(state.project).reset()
    await state.messenger.send(f"🆕 Fresh session for <b>{esc(state.project)}</b>.")


async def cmd_stop(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state:
        return
    stopped = []
    for name, sess in state.sessions.items():
        if sess.busy or not sess.queue.empty():
            await sess.stop()
            stopped.append(name)
    await state.messenger.send("🛑 Stopped: " + (", ".join(map(esc, stopped)) or "nothing was running"))


async def cmd_status(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state:
        return
    lines = [
        f"Project: <b>{esc(state.project or '—')}</b>",
        f"Approvals: {MODES[state.mode]}",
        f"Engine: {esc(state.engine_label())}",
    ]
    if state.s.multi_user:
        lines.insert(0, f"👤 Mac account: <b>{esc(state.s.name)}</b>"
                     + ("" if on_console() else f" (on screen: {esc(console_user() or 'login window')})"))
    for name, sess in state.sessions.items():
        if sess.busy:
            secs = int(time.monotonic() - sess.started_at)
            lines.append(f"🔄 <b>{esc(name)}</b> ({secs // 60}m): {esc(clip(sess.current or '', 150))}")
        if not sess.queue.empty():
            lines.append(f"🕒 {esc(name)}: {sess.queue.qsize()} queued")
    if state.prompter.pending:
        lines.append(f"⏳ {len(state.prompter.pending)} prompt(s) waiting for you")
    links = state.shares.active()
    if links:
        lines.append(f"🔗 {len(links)} active link(s) · 📺 {state.streamer.viewers} watching the screen")
    if state.attachments:
        lines.append(f"📎 {len(state.attachments)} file(s) waiting for your next task")
    await state.messenger.send("\n".join(lines))


async def cmd_yolo(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state:
        return
    arg = (ctx.args[0].lower() if ctx.args else "")
    state.yolo = {"on": True, "off": False}.get(arg, not state.yolo)
    if not state.yolo:
        for sess in state.sessions.values():
            sess.allow_all = False
    await state.messenger.send(
        "⚡ YOLO <b>on</b>: everything is auto-approved." if state.yolo else "🔐 YOLO <b>off</b>: I'll ask before actions."
    )


# ---------- agent menus ----------
async def show_modes(state: BridgeState) -> None:
    rows = [
        [InlineKeyboardButton(("● " if k == state.mode else "") + v, callback_data=f"pm:{k}")]
        for k, v in MODES.items()
    ]
    await state.messenger.send("🔐 How should approvals work?", markup=InlineKeyboardMarkup(rows))


async def apply_mode(state: BridgeState, mode: str) -> None:
    state.mode = mode
    if mode != "yolo":
        for sess in state.sessions.values():
            sess.allow_all = False
    await state.messenger.send(f"Approvals: <b>{esc(MODES[mode])}</b>")


async def run_shell(state: BridgeState, argv: list[str] | None, shell_cmd: str | None = None) -> None:
    if not state.project:
        await state.messenger.send("Pick a project first: /projects")
        return
    cwd = state.projects[state.project]
    if shell_cmd is not None:
        proc = await asyncio.create_subprocess_shell(
            shell_cmd, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        title = shell_cmd
    else:
        proc = await asyncio.create_subprocess_exec(
            *argv, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
        )
        title = " ".join(argv)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 300)
        code = proc.returncode
    except TimeoutError:
        proc.kill()
        out, code = b"(timed out after 5 min)", -1
    text = out.decode(errors="replace").strip() or "(no output)"
    if len(text) > 3300:
        text = "…" + text[-3300:]
    icon = "✅" if code == 0 else "❌"
    await state.messenger.send(f"{icon} <code>{esc(clip(title, 200))}</code> (exit {code})\n<pre>{esc(text)}</pre>")


async def git_status(state: BridgeState) -> None:
    await run_shell(state, None, "git status -sb && echo && git diff --stat && echo && git log --oneline -5")


async def cmd_menu(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if state := await guard(update, ctx):
        await menus.show(state, "home")


async def cmd_model(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    """/model → picker. /model claude → Claude auto. /model cursor [id] → Cursor (default or given model)."""
    state = await guard(update, ctx)
    if not state:
        return
    engine, _, mid = args_text(update).partition(" ")
    engine, mid = engine.lower(), mid.strip()
    if engine == "claude" and not mid:
        await state.messenger.send(await menus.select_claude(state, 0))
    elif engine == "claude":
        hit = next((i for i, (lbl, m) in enumerate(CLAUDE_MODELS) if mid in (m, lbl.lower())), None)
        await state.messenger.send(await menus.select_claude(state, hit) if hit is not None else "Unknown Claude model. Try /model")
    elif engine == "cursor":
        mid = mid or state.cursor_model or "auto"
        label = next((lbl for _, _, bases in await menus._catalog(state) for _, vs in bases for m, lbl in vs if m == mid), mid)
        await state.messenger.send(menus.select_cursor(state, mid, label))
    else:
        await menus.show(state, "model")


async def cmd_mode(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state:
        return
    arg = ctx.args[0].lower() if ctx.args else ""
    if arg in MODES:
        await apply_mode(state, arg)
    else:
        await show_modes(state)


async def cmd_plan(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if state and ctx.args:
        await run_task(state, "[PLAN ONLY] " + args_text(update), plan_only=True, route="work")
    elif state:
        await state.messenger.send("Usage: /plan &lt;task&gt;")


async def cmd_review(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if state := await guard(update, ctx):
        extra = (" Focus: " + args_text(update)) if ctx.args else ""
        await run_task(state, REVIEW_PROMPT + extra, route="work")


async def cmd_test(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    if state := await guard(update, ctx):
        extra = (" Scope: " + args_text(update)) if ctx.args else ""
        await run_task(state, TEST_PROMPT + extra, route="work")


async def cmd_git(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state:
        return
    if ctx.args:
        await run_shell(state, ["git", *ctx.args])
    else:
        await git_status(state)


async def cmd_sh(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state or not update.message:
        return
    cmd = args_text(update)
    if not cmd:
        await state.messenger.send("Usage: /sh &lt;command&gt;")
        return
    await run_shell(state, None, cmd)


async def menu_action(state: BridgeState, action: str, update: Update, ctx) -> None:
    """Agent buttons (m:...) shared by the menus."""
    if action == "projects":
        await cmd_projects(update, ctx)
    elif action == "browse":
        if state.project and state.project in state.projects and state.browse_dir == Path.home():
            state.browse_dir = state.projects[state.project]
        await menus.show_browser(state)
    elif action == "status":
        await cmd_status(update, ctx)
    elif action == "model":
        await menus.show(state, "model")
    elif action == "mode":
        await show_modes(state)
    elif action == "review":
        await run_task(state, REVIEW_PROMPT, route="work")
    elif action == "test":
        await run_task(state, TEST_PROMPT, route="work")
    elif action == "git":
        await git_status(state)
    elif action == "new":
        await cmd_new(update, ctx)
    elif action == "stop":
        await cmd_stop(update, ctx)
    elif action == "help":
        await cmd_start(update, ctx)


async def on_file(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    msg = update.message
    if not state or not msg:
        return
    stamp = msg.date.strftime("%Y%m%d-%H%M%S")
    if msg.document:
        obj, name = msg.document, msg.document.file_name or f"file_{stamp}"
    elif msg.photo:
        obj, name = msg.photo[-1], f"photo_{stamp}.jpg"  # largest size
    elif msg.video:
        obj, name = msg.video, msg.video.file_name or f"video_{stamp}.mp4"
    elif msg.audio:
        obj, name = msg.audio, msg.audio.file_name or f"audio_{stamp}.mp3"
    elif msg.voice:
        obj, name = msg.voice, f"voice_{stamp}.ogg"
    else:
        return
    size = getattr(obj, "file_size", 0) or 0
    if size > TG_DOWNLOAD_LIMIT:
        await state.messenger.send(
            f"⚠️ {esc(name)} is {human_size(size)}. Telegram only lets bots download files up to 20 MB, "
            "so use this direct upload link instead (no size limit, nothing goes through the cloud):"
        )
        await menus.send_upload_link(state)
        return
    INBOX.mkdir(parents=True, exist_ok=True)
    dest = unique_path(INBOX / Path(name).name)
    try:
        tg_file = await obj.get_file()
        await tg_file.download_to_drive(custom_path=dest)
    except Exception as e:
        log.exception("download failed")
        await state.messenger.send(f"💥 Couldn't save {esc(name)}: {esc(clip(str(e), 300))}")
        return
    state.attachments.append(dest)
    caption = (msg.caption or "").strip()
    if caption:
        await state.messenger.send(f"📥 Saved <code>{esc(str(dest))}</code>", silent=True)
        await run_task(state, caption)
    else:
        await state.messenger.send(
            f"📥 Saved <code>{esc(str(dest))}</code> ({human_size(max(size, dest.stat().st_size))})\n"
            "Your next task message will include it, e.g. “fix the UI shown in this screenshot”. "
            "Or add a caption when sending to start a task right away."
        )


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    state = await guard(update, ctx)
    if not state or not update.message or not update.message.text:
        return
    text = update.message.text.strip()
    # Reply-keyboard buttons come first, so they never answer a pending question by accident.
    if text == KB_MENU:
        await menus.show(state, "home")
        return
    if text == KB_SHOT:
        await menus.send_screenshot(state)
        return
    if text == KB_REMOTE:
        await menus.show(state, "remote")
        return
    if text == KB_STATUS:
        await cmd_status(update, ctx)
        return
    if text == KB_LOCAL:
        await menus.show(state, "local")
        return
    reply_to = update.message.reply_to_message
    if reply_to and reply_to.message_id in state.monitor.reply_targets:
        key = state.monitor.reply_targets[reply_to.message_id]
        ok = state.monitor.deliver_reply(key, text)
        await state.messenger.send("➡️ Sent to that session." if ok else "That session isn't waiting any more.", silent=True)
        return
    if state.prompter.resolve_text(text):
        await state.messenger.send("👍 Got it.", silent=True)
        return
    await run_task(state, text)


async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    state = await guard(update, ctx)
    if not q:
        return
    if not state:
        await q.answer()
        return
    data = q.data or ""
    if data.startswith("usr:"):
        router: Router | None = ctx.bot_data.get("router")
        await q.answer()
        i = int(data[4:]) if data[4:].isdigit() else -1
        if router and 0 <= i < len(router.names()):
            await switch_user(state, router, router.names()[i])
            if q.message:
                text, markup = await user_menu(router)
                await state.messenger.edit(q.message.message_id, text, markup)
        return
    if data.startswith("c:"):
        _, rid, idx = data.split(":")
        ok = state.prompter.resolve_button(rid, int(idx))
        await q.answer("" if ok else "Already answered or expired")
    elif data.startswith("lc:"):
        await local_action(state, q, data)
    elif await menus.handle_callback(state, q, data):
        pass
    elif data.startswith("m:"):
        await q.answer()
        await menu_action(state, data[2:], update, ctx)
    elif data.startswith("md:"):  # model buttons from older menus
        await q.answer()
        i = int(data[3:])
        if 0 <= i < len(CLAUDE_MODELS):
            await state.messenger.send(await menus.select_claude(state, i))
    elif data.startswith("pm:"):
        await q.answer()
        if data[3:] in MODES:
            await apply_mode(state, data[3:])
    elif data.startswith("u:"):
        await q.answer()
        i = int(data[2:])
        if 0 <= i < len(state.project_list):
            await state.select_project(state.project_list[i])
    else:
        await q.answer()


# ---------- web server events (uploads, remote sessions) ----------
def make_web_event_handler(state: BridgeState):
    async def on_event(kind: str, **info) -> None:
        m = state.messenger
        if not m:
            return
        if kind == "upload":
            files: list[tuple[Path, int]] = info["files"]
            state.attachments.extend(p for p, _ in files)
            listed = "\n".join(f"• <code>{esc(p.name)}</code> ({human_size(n)})" for p, n in files)
            await m.send(
                f"📥 Received {len(files)} file(s) via upload link:\n{listed}\n"
                f"Saved in <code>{esc(str(INBOX))}</code>; your next task message will include them."
            )
        elif kind == "remote_open":
            ua = info.get("ua", "")
            device = next((d for d in ("iPhone", "iPad", "Android", "Mac", "Windows") if d in ua), "a browser")
            await m.send(
                f"📺 Remote screen opened from {device} ({esc(str(info.get('ip')))}).",
                markup=InlineKeyboardMarkup([[InlineKeyboardButton("🛑 End remote", callback_data="a:remoteend")]]),
            )
        elif kind == "remote_end":
            await m.send("🛑 Remote session ended from the viewer.", silent=True)

    return on_event


async def on_startup(app: Application) -> None:
    state: BridgeState = app.bot_data["state"]
    state.refresh_projects()
    if state.s.default_project:
        hits = state.match(state.s.default_project)
        if len(hits) == 1:
            state.project = hits[0]
    state.web = WebServer(state.s, state.shares, state.streamer, make_web_event_handler(state))
    state.web.monitor = state.monitor
    app.bot_data["daily"] = asyncio.create_task(daily_reset(app))
    if state.s.role == "node":
        async def relay_sink(data: dict) -> None:
            await app.update_queue.put(Update.de_json(data, app.bot))

        state.web.on_relay = relay_sink
    await state.web.start()
    blocked = []
    for name in ("Desktop", "Documents", "Downloads"):
        try:
            next(iter((Path.home() / name).iterdir()), None)
            log.info("folder access ok: ~/%s", name)
        except PermissionError:
            blocked.append(name)
            log.warning("folder access BLOCKED by macOS: ~/%s", name)
    missing = []
    if not ie.has_screen_recording():
        missing.append("Screen Recording")
        ie.request_screen_recording()  # macOS prompt; adds this binary to the list
    if not ie.has_accessibility():
        missing.append("Accessibility")
        ie.request_accessibility()
    if blocked:
        missing.append("Full Disk Access (" + ", ".join(blocked) + ")")
    if state.s.allowed_user_id:
        state.messenger = Messenger(app.bot, state.s.allowed_user_id)  # private chat id == user id
        state.monitor.m = state.messenger
        host = state.web.base_url()
        await state.messenger.send(
            f"🟢 Agent Bridge is online. {len(state.project_list)} projects found."
            + (f" Current: <b>{esc(state.project)}</b>" if state.project else " Pick one: /projects")
            + ("\n🛡 Tailscale ✅ links work" if host else "\n🛡 Tailscale is off: file links and the remote screen need it")
            + (f"\n⚠️ Web server: {esc(state.web.error)}" if state.web.error else "")
            + ("\n🔒 Locked: send your passkey to start." if (lk := app.bot_data.get("lock")) and lk.locked else "")
            + (
                f"\n⛔ Missing macOS permissions: {', '.join(missing)}. macOS has shown its prompts on the Mac; "
                f"switch on <code>{esc(Path(sys.executable).resolve().name)}</code> there. Details: /perm"
                if missing else ""
            ),
            silent=True,
            markup=REPLY_KB,
        )
    if state.s.role == "node":
        return  # the hub owns the bot's command list
    await app.bot.set_my_commands(
        [
            ("menu", "Tap-button menu"),
            ("mac", "Control the Mac"),
            ("screen", "Screenshot"),
            ("remote", "Live screen + control (off to end)"),
            ("share", "Download link for a file/folder"),
            ("upload", "Upload link: phone → Mac"),
            ("links", "Active links"),
            ("projects", "Pick a project"),
            ("use", "Switch project by name or folder path"),
            ("browse", "Browse any folder on the Mac"),
            ("file", "Send a file via Telegram"),
            ("cursor", "Force Cursor to implement a task"),
            ("claude", "Claude does the task alone"),
            ("plan", "Plan only, no edits"),
            ("review", "Review uncommitted changes"),
            ("test", "Run analyzer + tests"),
            ("git", "Git status / any git command"),
            ("sh", "Run a shell command"),
            ("sys", "Battery, CPU, RAM, disk, network"),
            ("vol", "Volume 0-100"),
            ("clip", "Get / set the clipboard"),
            ("lock", "Lock the Mac"),
            ("local", "Claude/Cursor sessions on the Mac"),
            ("user", "Switch Mac account"),
            ("logout", "Lock the bot (passkey to unlock)"),
            ("perm", "Check permissions + Tailscale"),
            ("model", "Claude or Cursor, and the model"),
            ("mode", "Approval mode"),
            ("status", "What is running"),
            ("stop", "Stop the current task"),
            ("yolo", "Skip all permissions on/off"),
            ("new", "Fresh session for this project"),
            ("cancel", "Cancel a pending question"),
            ("help", "Help"),
        ]
    )


async def on_shutdown(app: Application) -> None:
    state: BridgeState = app.bot_data["state"]
    if task := app.bot_data.get("daily"):
        task.cancel()
    if state.web:
        await state.web.stop()
    router: Router | None = app.bot_data.get("router")
    if router:
        await router.close()
    OwnedBot.sent.save()


async def run_node(app: Application) -> None:
    """A node never reads Telegram: the hub forwards its updates to /relay (webserver.py)."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    async with app:
        await on_startup(app)
        await app.start()
        try:
            await stop.wait()
        finally:
            await app.stop()
            await on_shutdown(app)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    settings = load_settings()
    # Keep the Mac awake (on power) for as long as the bridge runs; caffeinate exits with us (-w).
    subprocess.Popen(["/usr/bin/caffeinate", "-is", "-w", str(os.getpid())])
    node = settings.role == "node"
    if settings.multi_user:
        telegram_ui.set_tag(settings.name)
        if not settings.relay_token:
            log.error("RELAY_TOKEN is missing: the hub and the other Mac accounts can't talk (agent-bridge users add)")
    builder = (
        Application.builder()
        .bot(make_bot(settings.bot_token))
        .concurrent_updates(True)  # button taps must be handled while a task waits on them
    )
    if node:
        builder = builder.updater(None)
    else:
        builder = builder.post_init(on_startup).post_shutdown(on_shutdown)
    app = builder.build()
    app.bot_data["state"] = BridgeState(settings)
    app.bot_data["router"] = Router(settings, (KB_SHOT, KB_REMOTE)) if settings.nodes and not node else None
    if app.bot_data["router"]:
        app.add_handler(TypeHandler(Update, route), group=-1)
    app.bot_data["lock"] = BotLock(settings.passkey_hash, settings.lock_hour) if settings.passkey_hash and not node else None
    if app.bot_data["lock"]:
        app.add_handler(TypeHandler(Update, gate), group=-2)
    commands = {
        ("start", "help"): cmd_start, "projects": cmd_projects, "use": cmd_use, "cursor": cmd_cursor,
        "claude": cmd_claude, "new": cmd_new, "stop": cmd_stop, "status": cmd_status, "yolo": cmd_yolo,
        "menu": cmd_menu, "browse": cmd_browse, "file": cmd_file, "model": cmd_model, "mode": cmd_mode,
        "plan": cmd_plan, "review": cmd_review, "test": cmd_test, "git": cmd_git, "sh": cmd_sh,
        "share": cmd_share, "upload": cmd_upload, "links": cmd_links, "mac": cmd_mac, "screen": cmd_screen,
        "remote": cmd_remote, "sys": cmd_sys, "vol": cmd_vol, "clip": cmd_clip, "lock": cmd_lock,
        "perm": cmd_perm, "cancel": cmd_cancel, "local": cmd_local, "user": cmd_user, "logout": cmd_logout,
    }
    for names, fn in commands.items():
        app.add_handler(CommandHandler(list(names) if isinstance(names, tuple) else names, fn))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(
        MessageHandler(filters.Document.ALL | filters.PHOTO | filters.VIDEO | filters.AUDIO | filters.VOICE, on_file)
    )
    if node:
        log.info("Agent Bridge node %r starting (updates come from the hub; web on :%s)", settings.name, settings.web_port)
        asyncio.run(run_node(app))
        return
    log.info("Agent Bridge starting (Telegram long polling; web links on :%s for Tailscale peers only)", settings.web_port)
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=False)


if __name__ == "__main__":
    main()
