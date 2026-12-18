"""Tap-button menus (edited in place), the Mac file browser, share links and the remote screen."""

from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import re
import sys
import time
from pathlib import Path

import psutil
from telegram import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from . import input_events as ie
from . import mac
from .config import tailscale_ip
from .cursor_runner import build_catalog, list_models
from .files import INBOX, TG_UPLOAD_LIMIT, human_size, is_secret
from .state import CLAUDE_MODELS, BridgeState
from .telegram_ui import clip, esc

log = logging.getLogger(__name__)

B = InlineKeyboardButton
HOME = B("🏠 Home", callback_data="n:home")
PAGE = 30
NO_TAILSCALE = (
    "🛡 Tailscale isn't connected on the Mac, so links can't reach your phone.\n"
    "Open the Tailscale app on the Mac (and the phone, same account), then try again."
)


def kb(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([r for r in rows if r])


def back(to: str, label: str = "⬅️ Back") -> InlineKeyboardButton:
    return B(label, callback_data=f"n:{to}")


def plain(text: str, n: int = 190) -> str:
    """HTML message -> plain text short enough for a callback toast."""
    return clip(html.unescape(re.sub(r"<[^>]+>", "", text)), n)


# ======================= menu screens: (state) -> (html text, markup) =======================
async def m_home(state: BridgeState):
    busy = sum(1 for s in state.sessions.values() if s.busy)
    text = (
        "🎛 <b>Agent Bridge</b>\n"
        f"📁 Project: <b>{esc(state.project or 'none')}</b>"
        + (f" · 🔄 {busy} running" if busy else "")
        + f"\n🛡 Tailscale: {'✅ ' + (tailscale_ip() or '') if tailscale_ip() else '❌ off'}"
    )
    return text, kb([
        [B("🤖 Agent", callback_data="n:agent"), B("💻 Mac", callback_data="n:mac")],
        [B("📂 Files", callback_data="n:files"), B("📺 Remote screen", callback_data="n:remote")],
        [B("🖥 Local sessions", callback_data="n:local"), B("📸 Screenshot", callback_data="a:shot")],
        [B("📊 Status", callback_data="m:status"), B("❔ Help", callback_data="m:help")],
    ])


async def m_agent(state: BridgeState):
    return (f"🤖 <b>Agent</b> · project <b>{esc(state.project or 'none')}</b>\n"
            f"Working with: <b>{esc(state.engine_label())}</b>"), kb([
        [B("📁 Projects", callback_data="m:projects"), B("🗂 Browse Mac", callback_data="m:browse")],
        [B("🧠 Engine & model", callback_data="n:model"), B("🔐 Approvals", callback_data="m:mode")],
        [B("🔍 Review changes", callback_data="m:review"), B("🧪 Run tests", callback_data="m:test")],
        [B("📝 Git status", callback_data="m:git"), B("🆕 New session", callback_data="m:new")],
        [B("🛑 Stop task", callback_data="m:stop"), B("📊 Status", callback_data="m:status")],
        [HOME],
    ])


async def m_local(state: BridgeState):
    text, markup = state.monitor.overview()
    rows = list(markup.inline_keyboard) if markup else []
    rows.append([HOME])
    return text, InlineKeyboardMarkup(rows)


async def m_mac(state: BridgeState):
    return "💻 <b>Mac control</b>", kb([
        [B("🖥 Screen & media", callback_data="n:media"), B("📊 System", callback_data="n:sys")],
        [B("⚡ Power", callback_data="n:power"), B("📋 Clipboard & camera", callback_data="n:clip")],
        [B("🧩 Apps", callback_data="n:apps"), B("📺 Remote screen", callback_data="n:remote")],
        [HOME],
    ])


async def m_media(state: BridgeState):
    vol = await mac.volume_info()
    return f"🖥 <b>Screen &amp; media</b>\n🔊 Volume: <b>{vol}</b>", kb([
        [B("🔇", callback_data="a:mute"), B("🔉 −10", callback_data="a:vol:-10"), B("🔊 +10", callback_data="a:vol:+10")],
        [B(f"{v}%", callback_data=f"a:vol:{v}") for v in (0, 25, 50, 75, 100)],
        [B("🔅 Dimmer", callback_data="a:media:bright_down"), B("🔆 Brighter", callback_data="a:media:bright_up")],
        [B("⏮", callback_data="a:media:prev"), B("⏯", callback_data="a:media:play"), B("⏭", callback_data="a:media:next")],
        [B("📸 Screenshot", callback_data="a:shot"), B("🖼 Full-res", callback_data="a:shotfull")],
        [B("🌐 Open URL…", callback_data="a:url"), B("🗣 Say text…", callback_data="a:say")],
        [back("mac"), HOME],
    ])


async def m_sys(state: BridgeState):
    return await mac.sysinfo(), kb([
        [B("🔄 Refresh", callback_data="n:sys")],
        [B("🔥 Top CPU", callback_data="n:top:cpu"), B("🧠 Top memory", callback_data="n:top:mem")],
        [back("mac"), HOME],
    ])


async def m_top(state: BridgeState, by: str):
    rows = await asyncio.to_thread(mac.top_processes, by, 10)
    lines = [f"{'🔥' if by == 'cpu' else '🧠'} <b>Top processes by {'CPU' if by == 'cpu' else 'memory'}</b>",
             "Tap one to end it.", ""]
    btns = []
    for pid, name, cpu, rss in rows:
        lines.append(f"<code>{pid:>6}</code> {esc(clip(name, 28))} · {cpu:.0f}% · {human_size(rss)}")
        btns.append(B(f"☠️ {clip(name, 18)} {cpu:.0f}%" if by == "cpu" else f"☠️ {clip(name, 18)} {human_size(rss)}",
                      callback_data=f"n:confirm:kill:{pid}"))
    rows_kb = [btns[i : i + 2] for i in range(0, len(btns), 2)]
    rows_kb.append([B("🔄 Refresh", callback_data=f"n:top:{by}"), back("sys")])
    return "\n".join(lines), kb(rows_kb)


async def m_power(state: BridgeState):
    awake = mac.keep_awake_on()
    return (f"⚡ <b>Power</b>\n🖥 Display: {mac.display_state()}\n☕ Keep-awake: <b>{'on' if awake else 'off'}</b>"), kb([
        [B("🔒 Lock", callback_data="a:lock"), B("🌑 Display off", callback_data="a:dsleep"), B("☀️ Wake", callback_data="a:wake")],
        [B(f"☕ Keep awake: {'turn off' if awake else 'turn on'}", callback_data="a:awake")],
        [B("😴 Sleep", callback_data="n:confirm:sleep"), B("🔄 Restart", callback_data="n:confirm:restart"),
         B("⏻ Shut down", callback_data="n:confirm:shutdown")],
        [back("mac"), HOME],
    ])


async def m_clip(state: BridgeState):
    return "📋 <b>Clipboard, camera &amp; notifications</b>", kb([
        [B("📋 Get clipboard", callback_data="a:clipget"), B("✍️ Set clipboard…", callback_data="a:clipset")],
        [B("📷 Webcam photo", callback_data="a:webcam"), B("🔔 Notify Mac…", callback_data="a:notify")],
        [back("mac"), HOME],
    ])


async def m_apps(state: BridgeState):
    apps = await asyncio.to_thread(mac.running_apps)
    state.app_list = apps
    btns = [B(clip(a, 22), callback_data=f"n:app:{i}") for i, a in enumerate(apps[:40])]
    rows = [btns[i : i + 2] for i in range(0, len(btns), 2)]
    rows.append([B("🚀 Open app…", callback_data="a:openapp"), B("🔄 Refresh", callback_data="n:apps")])
    rows.append([back("mac"), HOME])
    front = await asyncio.to_thread(mac.frontmost_app)
    return f"🧩 <b>Running apps</b> ({len(apps)}) · front: <b>{esc(front)}</b>", kb(rows)


async def m_app(state: BridgeState, idx: str):
    name = _pick(state.app_list, idx)
    if not name:
        return await m_apps(state)
    return f"🧩 <b>{esc(name)}</b>", kb([
        [B("🎯 Bring to front", callback_data=f"a:focus:{idx}"), B("✖️ Quit", callback_data=f"n:confirm:quit:{idx}")],
        [back("apps")],
    ])


async def m_files(state: BridgeState):
    n = len(state.shares.active())
    return "📂 <b>Files</b>\nLinks download straight from the Mac over Tailscale, nothing is uploaded anywhere.", kb([
        [B("🗂 Browse Mac", callback_data="m:browse"), B("📤 Upload link (phone → Mac)", callback_data="a:upload")],
        [B(f"🔗 Active links ({n})", callback_data="n:links"), B("📥 Inbox", callback_data="n:inbox")],
        [HOME],
    ])


async def m_links(state: BridgeState):
    items = state.shares.active()
    icon = {"file": "📄", "dir": "📁", "upload": "📤", "remote": "📺"}
    lines = ["🔗 <b>Active links</b>", ""]
    btns = []
    for sh in items:
        url = state.web.link(sh) if state.web else None
        label = sh.label or Path(sh.path).name or sh.kind
        lines.append(f"{icon[sh.kind]} <b>{esc(clip(label, 40))}</b> · {sh.left()} left" + (f"\n{esc(url)}" if url else ""))
        btns.append([B(f"❌ Revoke {clip(label, 26)}", callback_data=f"a:revoke:{sh.token}")])
    if not items:
        lines.append("No active links.")
    else:
        btns.append([B("🧹 Revoke all", callback_data="a:revokeall")])
    btns.append([back("files"), HOME])
    return "\n".join(lines), kb(btns)


async def m_inbox(state: BridgeState):
    try:
        files = sorted((p for p in INBOX.iterdir() if p.is_file() and not p.name.startswith(".")),
                       key=lambda p: p.stat().st_mtime, reverse=True)[:16]
    except OSError:
        files = []
    state.inbox_list = [str(p) for p in files]
    btns = [[B(f"📄 {clip(p.name, 34)} · {human_size(p.stat().st_size)}", callback_data=f"a:inbox:{i}")]
            for i, p in enumerate(files)]
    btns.append([B("🗂 Open folder in browser", callback_data="a:inboxbrowse")])
    btns.append([back("files"), HOME])
    return f"📥 <b>Inbox</b> · <code>{esc(str(INBOX))}</code>\n" + ("" if files else "Empty."), kb(btns)


async def m_remote(state: BridgeState):
    live = state.shares.active("remote")
    viewers = state.streamer.viewers
    perms = []
    if not ie.has_screen_recording():
        perms.append("⛔ Screen Recording permission missing")
    if not ie.has_accessibility():
        perms.append("⛔ Accessibility permission missing (view only)")
    text = (
        "📺 <b>Remote screen</b>\nSee and control the Mac from your phone's browser.\n"
        f"Active sessions: {len(live)} · watching now: {viewers}\n🖥 Display: {mac.display_state()}"
        + ("\n" + "\n".join(perms) if perms else "")
    )
    return text, kb([
        [B("📺 Open live screen", callback_data="a:remote")],
        [B("📸 Screenshot", callback_data="a:shot"), B("🛑 End all sessions", callback_data="a:remoteend")],
        [HOME],
    ])


async def m_file(state: BridgeState):
    p = state.file_target
    backbtn = B("⬅️ Back", callback_data="b:back" if state.file_back == "browse" else "n:inbox")
    if not p or not p.is_file():
        return "That file is gone.", kb([[backbtn]])
    st = p.stat()
    secret = is_secret(p)
    text = (
        f"📄 <b>{esc(p.name)}</b>\n{human_size(st.st_size)} · modified "
        f"{time.strftime('%d %b %Y %H:%M', time.localtime(st.st_mtime))}\n<code>{esc(str(p))}</code>"
        + ("\n🔒 Looks like a key/secret file: it can't leave the Mac." if secret else "")
    )
    rows = []
    if not secret:
        row = [B("🔗 Share link", callback_data="a:fshare")]
        if st.st_size <= TG_UPLOAD_LIMIT:
            row.insert(0, B("📲 Send via Telegram", callback_data="a:fsend"))
        rows.append(row)
        rows.append([B("🤖 Give to Claude", callback_data="a:fgive")])
    rows.append([backbtn])
    return text, kb(rows)


async def m_confirm(state: BridgeState, what: str):
    kind, _, arg = what.partition(":")
    if kind == "kill":
        name = mac.proc_name(int(arg)) or "?"
        return f"☠️ End <b>{esc(name)}</b> (pid {arg})?", kb([
            [B("✅ End (SIGTERM)", callback_data=f"a:kill:{arg}:term"), B("💀 Force (SIGKILL)", callback_data=f"a:kill:{arg}:kill")],
            [B("✖️ Cancel", callback_data="n:top:cpu")],
        ])
    if kind == "quit":
        name = _pick(state.app_list, arg) or "?"
        return f"✖️ Quit <b>{esc(name)}</b>? (It may ask to save open work.)", kb([
            [B("✅ Quit", callback_data=f"a:quit:{arg}"), B("✖️ Cancel", callback_data="n:apps")],
        ])
    label = {"sleep": "😴 Put the Mac to sleep? The bot goes offline until it wakes.",
             "restart": "🔄 Restart the Mac? Unsaved work may be lost.",
             "shutdown": "⏻ Shut down the Mac? The bot stays offline until you turn it on."}.get(kind)
    if not label:
        return await m_home(state)
    return label, kb([[B("✅ Yes", callback_data=f"a:do:{kind}"), B("✖️ Cancel", callback_data="n:power")]])

# ---------- engine & model ----------
CATALOG_TTL = 1800
VARIANT_NOISE = re.compile(r"\s*\(NO ZDR\)", re.IGNORECASE)


async def m_model(state: BridgeState):
    tick_c = "● " if state.engine == "claude" else ""
    tick_x = "● " if state.engine == "cursor" else ""
    text = (
        "🧠 <b>Who should do the work?</b>\n"
        f"Now: <b>{esc(state.engine_label())}</b>\n\n"
        "🟠 <b>Claude</b>: plans, does complex work itself, hands small edits to Cursor and reviews them.\n"
        "🟣 <b>Cursor</b>: every task goes straight to Cursor with the model you pick."
    )
    return text, kb([
        [B(f"{tick_c}🟠 Claude models", callback_data="n:cm"), B(f"{tick_x}🟣 Cursor models", callback_data="n:xf")],
        [back("agent")],
    ])


async def m_claude_models(state: BridgeState):
    rows = [
        [B(("● " if state.engine == "claude" and mid == state.model else "") + label, callback_data=f"a:cm:{i}")]
        for i, (label, mid) in enumerate(CLAUDE_MODELS)
    ]
    rows.append([back("model")])
    return "🟠 <b>Claude models</b>\nPick one: tasks then run with Claude.", kb(rows)


async def _catalog(state: BridgeState, refresh: bool = False):
    if refresh or not state.cursor_catalog or time.monotonic() - state.cursor_catalog_at > CATALOG_TTL:
        models = await list_models(state.s.cursor_bin)
        if models:
            state.cursor_catalog = build_catalog(models)
            state.cursor_catalog_at = time.monotonic()
    return state.cursor_catalog


async def m_cursor_families(state: BridgeState, arg: str = ""):
    cat = await _catalog(state, refresh=arg == "r")
    if not cat:
        return ("🟣 Couldn't get Cursor's model list. Is <code>cursor-agent</code> installed and logged in?",
                kb([[B("🔄 Retry", callback_data="n:xf:r"), back("model")]]))
    rows = []
    for i, (mid, lbl) in enumerate(state.cursor_recent):
        tick = "● " if state.engine == "cursor" and mid == state.cursor_model else ""
        rows.append([B(f"{tick}🕘 {clip(lbl, 40)}", callback_data=f"a:xr:{i}")])
    btns = []
    for fi, (_key, name, bases) in enumerate(cat):
        if sum(len(v) for _, v in bases) == 1:  # e.g. Auto: pick directly
            btns.append(B(name, callback_data=f"a:xm:{fi}:0:0"))
        else:
            btns.append(B(f"{name} ({len(bases)})", callback_data=f"n:xb:{fi}"))
    rows += [btns[i : i + 3] for i in range(0, len(btns), 3)]
    rows.append([B("🔄 Refresh list", callback_data="n:xf:r"), back("model")])
    return f"🟣 <b>Cursor models</b> · pick a family\nNow: <b>{esc(state.engine_label())}</b>", kb(rows)


async def m_cursor_bases(state: BridgeState, arg: str):
    cat = await _catalog(state)
    try:
        _, name, bases = cat[int(arg)]
    except (ValueError, IndexError):
        return await m_cursor_families(state)
    btns = []
    for bi, (bname, variants) in enumerate(bases):
        cur = state.engine == "cursor" and any(mid == state.cursor_model for mid, _ in variants)
        label = ("● " if cur else "") + clip(bname, 30) + (f" ({len(variants)})" if len(variants) > 1 else "")
        data = f"a:xm:{arg}:{bi}:0" if len(variants) == 1 else f"n:xv:{arg}:{bi}"
        btns.append(B(label, callback_data=data))
    rows = [btns[i : i + 2] for i in range(0, len(btns), 2)]
    rows.append([back("xf"), HOME])
    return f"🟣 <b>{esc(name)}</b> models in Cursor", kb(rows)


async def m_cursor_variants(state: BridgeState, arg: str):
    cat = await _catalog(state)
    try:
        fi, bi = (int(x) for x in arg.split(":"))
        bname, variants = cat[fi][2][bi]
    except (ValueError, IndexError):
        return await m_cursor_families(state)
    base_clean = VARIANT_NOISE.sub("", bname)
    btns = []
    for vi, (mid, label) in enumerate(variants):
        short = VARIANT_NOISE.sub("", label).replace(base_clean, "").strip(" -") or "Default"
        tick = "● " if state.engine == "cursor" and mid == state.cursor_model else ""
        btns.append(B(tick + clip(short, 28), callback_data=f"a:xm:{fi}:{bi}:{vi}"))
    rows = [btns[i : i + 2] for i in range(0, len(btns), 2)]
    rows.append([back(f"xb:{fi}"), HOME])
    return f"🟣 <b>{esc(bname)}</b>\nPick the effort / speed:", kb(rows)


async def _engine_set(state: BridgeState, q: CallbackQuery, edit_id: int | None, text: str) -> None:
    assert state.messenger
    await _answer(q, text)
    markup = kb([[B("🧠 Change", callback_data="n:model"), HOME]])
    if edit_id:
        await state.messenger.edit(edit_id, text, markup)
    else:
        await state.messenger.send(text, markup=markup)


async def select_claude(state: BridgeState, idx: int) -> str:
    label, mid = CLAUDE_MODELS[idx]
    state.engine, state.model = "claude", mid
    state.save_prefs()
    return f"✅ Tasks now go to <b>🟠 Claude · {esc(label)}</b>."


def select_cursor(state: BridgeState, mid: str, label: str) -> str:
    state.engine, state.cursor_model, state.cursor_label = "cursor", mid, label
    state.cursor_recent = [(mid, label)] + [r for r in state.cursor_recent if r[0] != mid][:3]
    state.save_prefs()
    note = (
        "\n🔐 Approvals are on: I'll ask before each task, since Cursor's CLI can't ask before each action."
        if state.mode == "ask" else "\n⚡ Cursor will edit files and run commands without asking."
    )
    return (
        f"✅ Tasks now go to <b>🟣 Cursor · {esc(label)}</b>.\n"
        f"Plain messages run in Cursor; /claude &lt;task&gt; still uses Claude.{note}"
    )


MENUS = {
    "home": m_home, "agent": m_agent, "mac": m_mac, "media": m_media, "sys": m_sys, "power": m_power,
    "clip": m_clip, "apps": m_apps, "files": m_files, "links": m_links, "inbox": m_inbox,
    "remote": m_remote, "file": m_file, "model": m_model, "cm": m_claude_models,
    "local": m_local,
}
ARG_MENUS = {
    "top": m_top, "app": m_app, "confirm": m_confirm,
    "xf": m_cursor_families, "xb": m_cursor_bases, "xv": m_cursor_variants,
}


def _pick(items: list[str], idx: str) -> str | None:
    try:
        i = int(idx)
    except ValueError:
        return None
    return items[i] if 0 <= i < len(items) else None


async def show(state: BridgeState, name: str, edit_id: int | None = None, arg: str = "") -> None:
    assert state.messenger
    if name in ARG_MENUS:
        text, markup = await ARG_MENUS[name](state, arg)
    else:
        text, markup = await MENUS.get(name, m_home)(state)
    if edit_id:
        await state.messenger.edit(edit_id, text, markup)
    else:
        await state.messenger.send(text, markup=markup)


# ======================= features used by menus and commands =======================
async def send_screenshot(state: BridgeState, full: bool = False) -> None:
    assert state.messenger
    res = await mac.screenshot()
    if isinstance(res, str):
        await state.messenger.send(res)
        return
    try:
        caption = f"📸 {time.strftime('%H:%M:%S')} · front: {esc(mac.frontmost_app())}"
        markup = kb([[B("🔄 Again", callback_data="a:shot"), B("📺 Go live", callback_data="a:remote")]])
        if full:
            await state.messenger.send_document(str(res), caption)
        else:
            await state.messenger.send_photo(str(res), caption, markup)
    finally:
        with contextlib.suppress(OSError):
            res.unlink()


async def send_webcam(state: BridgeState) -> None:
    assert state.messenger
    res = await mac.webcam_photo()
    if isinstance(res, str):
        await state.messenger.send(res)
        return
    try:
        await state.messenger.send_photo(str(res), f"📷 Webcam · {time.strftime('%H:%M:%S')}")
    finally:
        with contextlib.suppress(OSError):
            res.unlink()


async def _send_link(state: BridgeState, text: str, url: str, open_label: str, extra: list) -> None:
    assert state.messenger
    mid = await state.messenger.send(text, markup=kb([[B(open_label, url=url)], extra]))
    if mid is None:  # Telegram refused the URL button: send the plain link instead
        await state.messenger.send(text, markup=kb([extra]))


def _web_ready(state: BridgeState) -> str | None:
    """None if links can be made, else the reason why not."""
    if not state.web:
        return "The web server isn't running."
    if state.web.error:
        return f"The web server failed to start: {esc(state.web.error)}"
    if not state.web.base_url():
        return NO_TAILSCALE
    return None


async def share_path(state: BridgeState, path: Path) -> None:
    assert state.messenger
    path = path.expanduser()
    if is_secret(path):
        await state.messenger.send(f"🔒 Not sharing {esc(path.name)}: it looks like a key, token or private config file.")
        return
    if not path.exists():
        await state.messenger.send(f"Not found: {esc(str(path))}")
        return
    if why := _web_ready(state):
        await state.messenger.send(why)
        return
    assert state.web
    kind = "dir" if path.is_dir() else "file"
    sh = state.shares.create(kind, path.resolve(), state.s.share_ttl_h * 3600, label=path.name)
    url = state.web.link(sh) or ""
    size = "folder" if kind == "dir" else human_size(path.stat().st_size)
    text = (
        f"🔗 <b>{esc(path.name)}</b> ({size}) · expires in {sh.left()}\n{esc(url)}\n"
        "<i>Opens on your phone while Tailscale is on. Downloads resume if interrupted.</i>"
    )
    await _send_link(state, text, url, "⬇️ Download" if kind == "file" else "📂 Open folder",
                     [B("❌ Revoke", callback_data=f"a:revoke1:{sh.token}")])


async def send_upload_link(state: BridgeState) -> None:
    assert state.messenger
    if why := _web_ready(state):
        await state.messenger.send(why)
        return
    assert state.web
    INBOX.mkdir(parents=True, exist_ok=True)
    sh = state.shares.create("upload", INBOX, state.s.share_ttl_h * 3600, label="Upload to Mac")
    url = state.web.link(sh) or ""
    text = (
        f"📤 <b>Upload to your Mac</b> · valid {sh.left()}\n{esc(url)}\n"
        f"Files of any size land in <code>{esc(str(INBOX))}</code> and are given to your next task."
    )
    await _send_link(state, text, url, "📤 Open upload page", [B("❌ Revoke", callback_data=f"a:revoke1:{sh.token}")])


async def open_remote(state: BridgeState) -> None:
    assert state.messenger
    if why := _web_ready(state) or mac.off_screen_note():
        await state.messenger.send(why)
        return
    assert state.web
    if not ie.has_screen_recording():
        ie.request_screen_recording()
    sh = state.shares.create("remote", "screen", state.s.remote_ttl_min * 60, label="Remote screen")
    url = state.web.link(sh) or ""
    warn = ""
    if not ie.has_screen_recording():
        warn += "\n⛔ Screen Recording permission is missing: the screen may stay black (/perm)."
    if not ie.has_accessibility():
        warn += "\n⛔ Accessibility permission is missing: you can watch but not click or type (/perm)."
    text = (
        f"📺 <b>Live screen</b> · link valid {sh.left()}\n{esc(url)}\n"
        "Tap = click · long-press = right-click · ✋ Drag and ↕️ Scroll modes in the toolbar · pinch to zoom."
        + warn
    )
    await _send_link(state, text, url, "📺 Open live screen", [B("🛑 End remote", callback_data="a:remoteend")])


async def send_file(state: BridgeState, path: Path) -> None:
    """Send via Telegram if it fits, otherwise fall back to a share link."""
    assert state.messenger
    if is_secret(path):
        await state.messenger.send(f"🔒 Not sending {esc(path.name)}: it looks like a key, token or private config file.")
        return
    if not path.is_file():
        await state.messenger.send(f"Not a file: {esc(str(path))}")
        return
    size = path.stat().st_size
    if size > TG_UPLOAD_LIMIT:
        await state.messenger.send(f"{esc(path.name)} is {human_size(size)}, over Telegram's 50 MB limit, so here's a direct link instead.", silent=True)
        await share_path(state, path)
        return
    await state.messenger.send_document(str(path))


async def perm_report(state: BridgeState) -> str:
    def ok(b: bool) -> str:
        return "✅" if b else "❌"

    folders = []
    for name in ("Desktop", "Documents", "Downloads"):
        try:
            next(iter((Path.home() / name).iterdir()), None)
            folders.append(True)
        except PermissionError:
            folders.append(False)
    host = state.web.base_url() if state.web else None
    chain = []
    with contextlib.suppress(psutil.Error):
        for p in [psutil.Process(), *psutil.Process().parents()][:4]:
            with contextlib.suppress(psutil.Error):
                chain.append(p.exe())
    lines = [
        "🩺 <b>Permissions &amp; connectivity</b>",
        f"{ok(bool(tailscale_ip()))} Tailscale: {esc(host or 'not connected')}",
        f"{ok(bool(state.web and not state.web.error))} Web server :{state.s.web_port}"
        + (f" ({esc(state.web.error)})" if state.web and state.web.error else ""),
        f"{ok(ie.has_screen_recording())} Screen Recording (screenshots, live screen)",
        f"{ok(ie.has_accessibility())} Accessibility (clicks, keys, media keys, lock)",
        f"{ok(all(folders))} Files &amp; folders / Full Disk Access (Desktop, Documents, Downloads)",
        "❔ Camera: macOS asks on the first webcam photo",
        "",
        ("Grant them in System Settings → Privacy &amp; Security, for this binary "
         "(in the file picker press ⌘⇧G and paste the path):"),
        f"<code>{esc(str(Path(sys.executable).resolve()))}</code>",
    ]
    if chain:
        lines.append("Process chain (if a permission doesn't stick, add the top one too):")
        lines += [f"<code>{esc(c)}</code>" for c in reversed(chain)]
    return "\n".join(lines)


# ======================= Mac file browser (edited in place) =======================
async def show_browser(state: BridgeState, page: int = 0, edit_id: int | None = None) -> None:
    assert state.messenger
    d = state.browse_dir
    try:
        entries = sorted(
            (c for c in d.iterdir() if not c.name.startswith(".")),
            key=lambda c: (not c.is_dir(), c.name.lower()),
        )
    except PermissionError:
        await state.messenger.send(
            f"⛔ macOS blocked access to {esc(str(d))}.\nGive the bridge Full Disk Access (/perm)."
        )
        return
    except OSError as e:
        await state.messenger.send(f"Can't open {esc(str(d))}: {esc(str(e))}")
        return
    state.browse_entries = [c.name for c in entries]
    state.browse_page = page
    chunk = list(enumerate(entries))[page * PAGE : (page + 1) * PAGE]
    btns = [B(("📁 " if c.is_dir() else "📄 ") + clip(c.name, 28), callback_data=f"b:o:{i}") for i, c in chunk]
    rows = [btns[i : i + 2] for i in range(0, len(btns), 2)]
    nav = [B("⬆️ Up", callback_data="b:up")]
    if page > 0:
        nav.append(B("◀️", callback_data=f"b:p:{page - 1}"))
    if (page + 1) * PAGE < len(entries):
        nav.append(B("▶️", callback_data=f"b:p:{page + 1}"))
    nav.append(B("🏠 ~", callback_data="b:home"))
    rows.append(nav)
    rows.append([B("✅ Work in this folder", callback_data="b:sel"), B("🔗 Share folder", callback_data="b:share")])
    rows.append([B("🎛 Menu", callback_data="n:home")])
    total = f" ({len(entries)} items, page {page + 1})" if len(entries) > PAGE else f" ({len(entries)} items)"
    text = f"🗂 <b>{esc(str(d))}</b>{total}\nTap a file for send/share options."
    if edit_id:
        await state.messenger.edit(edit_id, text, kb(rows))
    else:
        await state.messenger.send(text, markup=kb(rows))


async def browse_action(state: BridgeState, data: str, edit_id: int | None) -> None:
    _, kind, *rest = data.split(":")
    if kind == "up":
        state.browse_dir = state.browse_dir.parent
    elif kind == "home":
        state.browse_dir = Path.home()
    elif kind == "p":
        await show_browser(state, int(rest[0]), edit_id)
        return
    elif kind == "back":
        await show_browser(state, state.browse_page, edit_id)
        return
    elif kind == "sel":
        await state.select_project(state.add_folder(state.browse_dir))
        return
    elif kind == "share":
        await share_path(state, state.browse_dir)
        return
    elif kind == "o":
        i = int(rest[0])
        if not 0 <= i < len(state.browse_entries):
            return
        target = state.browse_dir / state.browse_entries[i]
        if target.is_dir():
            state.browse_dir = target
        else:
            state.file_target, state.file_back = target, "browse"
            await show(state, "file", edit_id)
            return
    await show_browser(state, 0, edit_id)


# ======================= callback dispatch =======================
async def _ask(state: BridgeState, prompt: str) -> str | None:
    assert state.messenger
    ans = await state.prompter.ask_text(state.messenger, prompt + "\n<i>(or send /cancel)</i>", timeout=300)
    if not ans or ans.strip().lower() in {"/cancel", "cancel"}:
        await state.messenger.send("Cancelled.", silent=True)
        return None
    return ans.strip()


async def _answer(q: CallbackQuery, text: str = "") -> None:
    with contextlib.suppress(Exception):  # query may be too old; the action still ran
        await q.answer(plain(text) if text else None)


async def handle_callback(state: BridgeState, q: CallbackQuery, data: str) -> bool:
    """Handles n:/a:/b: buttons. Returns False for data it doesn't own."""
    edit_id = q.message.message_id if q.message else None
    if data.startswith("n:"):
        name, _, arg = data[2:].partition(":")
        await _answer(q)
        await show(state, name, edit_id, arg)
        return True
    if data.startswith("b:"):
        await _answer(q)
        await browse_action(state, data, edit_id)
        return True
    if not data.startswith("a:"):
        return False
    action, _, arg = data[2:].partition(":")
    try:
        await _action(state, q, action, arg, edit_id)
    except Exception as e:
        log.exception("menu action %s failed", action)
        await _answer(q, "Failed")
        assert state.messenger
        await state.messenger.send(f"💥 {esc(action)} failed: {esc(clip(str(e), 300))}")
    return True


async def _action(state: BridgeState, q: CallbackQuery, action: str, arg: str, edit_id: int | None) -> None:
    m = state.messenger
    assert m
    # --- engine & model ---
    if action == "cm":
        i = int(arg)
        if 0 <= i < len(CLAUDE_MODELS):
            await _engine_set(state, q, edit_id, await select_claude(state, i))
    elif action == "xm":
        cat = await _catalog(state)
        try:
            fi, bi, vi = (int(x) for x in arg.split(":"))
            mid, label = cat[fi][2][bi][1][vi]
        except (ValueError, IndexError):
            await _answer(q, "Model list changed, pick again")
            await show(state, "xf", edit_id)
            return
        await _engine_set(state, q, edit_id, select_cursor(state, mid, label))
    elif action == "xr":
        i = int(arg)
        if 0 <= i < len(state.cursor_recent):
            await _engine_set(state, q, edit_id, select_cursor(state, *state.cursor_recent[i]))
    # --- screen & media (re-render the media menu in place, result as a toast) ---
    elif action == "vol":
        res = await (mac.change_volume(int(arg)) if arg[:1] in "+-" else mac.set_volume(int(arg)))
        await _answer(q, res)
        await show(state, "media", edit_id)
    elif action == "mute":
        await _answer(q, await mac.toggle_mute())
        await show(state, "media", edit_id)
    elif action == "media":
        await _answer(q, await mac.media(arg))
    elif action in ("shot", "shotfull"):
        await _answer(q, "📸 Taking screenshot…")
        await send_screenshot(state, full=action == "shotfull")
    elif action == "url":
        await _answer(q)
        if url := await _ask(state, "🌐 Send the URL to open on the Mac:"):
            await m.send(await mac.open_url(url))
    elif action == "say":
        await _answer(q)
        if text := await _ask(state, "🗣 What should the Mac say out loud?"):
            await m.send(await mac.say(text))
    # --- system ---
    elif action == "kill":
        pid, _, how = arg.partition(":")
        res = await asyncio.to_thread(mac.kill, int(pid), how == "kill")
        await _answer(q, res)
        if edit_id:
            await m.edit(edit_id, res, kb([[B("🔥 Top CPU", callback_data="n:top:cpu"), back("sys")]]))
    # --- power ---
    elif action == "lock":
        await _answer(q, await mac.lock())
    elif action == "dsleep":
        await _answer(q, await mac.display_sleep())
        await show(state, "power", edit_id)
    elif action == "wake":
        await _answer(q, await mac.wake())
        await show(state, "power", edit_id)
    elif action == "awake":
        await _answer(q, await mac.toggle_keep_awake())
        await show(state, "power", edit_id)
    elif action == "do":
        fn = {"sleep": mac.sleep, "restart": mac.restart, "shutdown": mac.shutdown}.get(arg)
        if fn:
            await _answer(q, "OK")
            res = await fn()
            if edit_id:
                await m.edit(edit_id, res)
    # --- clipboard / camera / notify ---
    elif action == "clipget":
        await _answer(q)
        await m.send(await mac.clipboard_get())
    elif action == "clipset":
        await _answer(q)
        if text := await _ask(state, "✍️ Send the text to put on the Mac clipboard:"):
            await m.send(await mac.clipboard_set(text))
    elif action == "webcam":
        await _answer(q, "📷 Taking a photo…")
        await send_webcam(state)
    elif action == "notify":
        await _answer(q)
        if text := await _ask(state, "🔔 Send the notification text:"):
            await m.send(await mac.notify(text))
    # --- apps ---
    elif action == "focus":
        name = _pick(state.app_list, arg)
        await _answer(q, await mac.open_app(name) if name else "App list changed, refresh")
    elif action == "quit":
        name = _pick(state.app_list, arg)
        res = await mac.quit_app(name) if name else "App list changed, refresh"
        await _answer(q, res)
        await asyncio.sleep(1)
        await show(state, "apps", edit_id)
    elif action == "openapp":
        await _answer(q)
        if name := await _ask(state, "🚀 Which app? (e.g. Safari, Visual Studio Code, Spotify)"):
            await m.send(await mac.open_app(name))
    # --- files ---
    elif action == "upload":
        await _answer(q)
        await send_upload_link(state)
    elif action in ("revoke", "revoke1"):
        ok = state.shares.revoke(arg)
        await _answer(q, "❌ Link revoked" if ok else "Already gone")
        if action == "revoke":
            await show(state, "links", edit_id)
        elif edit_id and q.message:
            await m.edit(edit_id, (q.message.text_html or "") + "\n\n❌ <b>Revoked</b>")
    elif action == "revokeall":
        n = sum(state.shares.revoke(s.token) for s in state.shares.active())
        await state.streamer.stop()
        await _answer(q, f"❌ Revoked {n} link(s)")
        await show(state, "links", edit_id)
    elif action == "inbox":
        p = _pick(state.inbox_list, arg)
        await _answer(q)
        if p:
            state.file_target, state.file_back = Path(p), "inbox"
            await show(state, "file", edit_id)
    elif action == "inboxbrowse":
        await _answer(q)
        INBOX.mkdir(parents=True, exist_ok=True)
        state.browse_dir = INBOX
        await show_browser(state, 0, edit_id)
    elif action in ("fsend", "fshare", "fgive"):
        p = state.file_target
        if not p or not p.is_file():
            await _answer(q, "That file is gone")
            return
        if action == "fsend":
            await _answer(q, "📲 Sending…")
            await send_file(state, p)
        elif action == "fshare":
            await _answer(q)
            await share_path(state, p)
        else:
            if is_secret(p):
                await _answer(q, "🔒 Secret-looking file, not attached")
                return
            state.attachments.append(p)
            await _answer(q, "🤖 Attached to your next task")
            await m.send(f"🤖 <code>{esc(str(p))}</code> will be given to Claude with your next task message.")
    # --- remote ---
    elif action == "remote":
        await _answer(q)
        await open_remote(state)
    elif action == "remoteend":
        n = await state.web.end_remote() if state.web else 0
        await _answer(q, f"🛑 Ended {n} remote session(s)")
        if q.message and q.message.text and "Remote screen" in q.message.text:
            await show(state, "remote", edit_id)
    else:
        await _answer(q, "Unknown action")
