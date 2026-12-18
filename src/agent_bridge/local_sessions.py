"""Claude Code / Cursor sessions started on the Mac itself, reported to Telegram through hooks.

hook_client.py (run by each tool's hooks) POSTs every hook event to /hook/<source>. This module
keeps one entry per session, shows a live card per task (project, tool, prompt, activity), and
lets the phone take part:
  - permission requests go to the phone when the Mac has been idle for IDLE_S (else the Mac's
    own dialog appears and the phone only gets a notice)
  - when a task finishes and the Mac is idle, the session waits up to REPLY_WAIT_S for a reply from
    the phone, which becomes the next instruction in that same session
  - 🛑 Stop: the next tool call is denied with "stop now", and the session finishes
  - 💬 Message: queued, and delivered as the next instruction when the current step finishes
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from .config import on_console
from .telegram_ui import LiveBlock, Messenger, Prompter, clip, esc

log = logging.getLogger(__name__)

IDLE_S = 180  # Mac counts as "away" after 3 minutes without keyboard/mouse input
REPLY_WAIT_S = 600  # how long a finished session waits for a phone reply
APPROVAL_WAIT_S = 600
STALE_S = 6 * 3600
POLL_S = 1.5  # how often a held hook re-checks for an answer / the user coming back
B = InlineKeyboardButton
ICON = {"claude": "🟠 Claude", "cursor": "🟣 Cursor"}


def mac_idle_seconds() -> float:
    try:
        import Quartz as Q

        return float(Q.CGEventSourceSecondsSinceLastEventType(
            Q.kCGEventSourceStateHIDSystemState, Q.kCGAnyInputEventType
        ))
    except Exception:  # noqa: BLE001
        return 0.0


@dataclass
class LocalSession:
    n: int  # short id for buttons
    source: str  # claude | cursor
    sid: str
    cwd: str
    project: str
    started: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)
    status: str = "idle"  # running | waiting | idle | ended
    prompt: str = ""
    task_started: float = 0.0
    tools: int = 0
    last_tool: str = ""
    last_text: str = ""
    card: LiveBlock | None = None
    stop_requested: bool = False
    queued: list[str] = field(default_factory=list)
    reply: asyncio.Future | None = None  # set while a finished session waits for a phone reply
    reply_msg: int | None = None
    done_msg: int | None = None  # last "Done" message, updated (not re-sent) if another Stop follows quickly
    done_at: float = 0.0

    @property
    def label(self) -> str:
        return f"{ICON.get(self.source, self.source)} · <b>{esc(self.project)}</b>"


def _short_tool(name: str, inp: Any, cwd: str) -> str:
    if not isinstance(inp, dict):
        return name
    target = (inp.get("command") or inp.get("file_path") or inp.get("path") or inp.get("pattern")
              or inp.get("url") or inp.get("query") or inp.get("description") or "")
    target = str(target).replace(cwd + "/", "")
    return f"{name} · {clip(target.splitlines()[0] if target else '', 70)}".rstrip(" ·")


class LocalMonitor:
    def __init__(self, projects_root: Path, prompter: Prompter):
        self.root = projects_root
        self.prompter = prompter
        self.m: Messenger | None = None
        self.sessions: dict[str, LocalSession] = {}
        self.by_n: dict[int, str] = {}
        self.reply_targets: dict[int, str] = {}  # Telegram message id -> session key
        self._ids = itertools.count(1)
        self._flusher: asyncio.Task | None = None

    # ---------- helpers ----------
    def _project(self, cwd: str) -> str:
        p = Path(cwd or "~").expanduser()
        try:
            rel = p.relative_to(self.root)
            return rel.parts[0] if rel.parts else p.name
        except ValueError:
            home = Path.home()
            return ("~/" + str(p.relative_to(home))) if p.is_relative_to(home) and p != home else p.name or str(p)

    def _get(self, source: str, sid: str, cwd: str) -> LocalSession:
        key = f"{source}:{sid}"
        s = self.sessions.get(key)
        if not s:
            n = next(self._ids)
            s = LocalSession(n, source, sid, cwd, self._project(cwd))
            self.sessions[key] = s
            self.by_n[n] = key
        if cwd and cwd != s.cwd and not s.prompt:
            s.cwd, s.project = cwd, self._project(cwd)
        s.last_seen = time.time()
        self._gc()
        return s

    def _gc(self) -> None:
        cutoff = time.time() - STALE_S
        for key in [k for k, s in self.sessions.items() if s.last_seen < cutoff and not s.reply]:
            self.by_n.pop(self.sessions.pop(key).n, None)

    def _buttons(self, s: LocalSession) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup([[
            B("🛑 Stop", callback_data=f"lc:s:{s.n}"),
            B("💬 Message", callback_data=f"lc:m:{s.n}"),
        ]])

    def _ensure_flusher(self) -> None:
        if not self._flusher or self._flusher.done():
            self._flusher = asyncio.create_task(self._flush_loop())

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(2)
            for s in list(self.sessions.values()):
                if s.card:
                    with contextlib.suppress(Exception):
                        await s.card.flush()

    @staticmethod
    def away() -> bool:
        """Nobody at the Mac: idle, or this account isn't the one on the screen (fast user switching)."""
        return mac_idle_seconds() >= IDLE_S or not on_console()

    # ---------- entry point ----------
    async def handle(self, source: str, ev: dict) -> dict:
        """Process one hook event; the returned dict is printed back to the tool as the hook's output."""
        if not self.m:
            return {}
        name = ev.get("hook_event_name", "")
        if source == "cursor":
            roots = ev.get("workspace_roots") or []
            cwd = ev.get("cwd") or (roots[0] if roots else "")
            sid = ev.get("conversation_id") or ev.get("session_id") or "?"
        else:
            cwd, sid = ev.get("cwd", ""), ev.get("session_id", "?")
        s = self._get(source, sid, cwd)
        log.info("local %s %s · %s · %s", source, name, s.project, sid[:8])
        self._ensure_flusher()
        try:
            return await self._dispatch(s, source, name, ev)
        except Exception:
            log.exception("local hook %s/%s failed", source, name)
            return {}

    async def _dispatch(self, s: LocalSession, source: str, name: str, ev: dict) -> dict:
        # --- a new task (prompt) ---
        if name in ("UserPromptSubmit", "beforeSubmitPrompt"):
            await self._start_task(s, str(ev.get("prompt", "")))
            return {"continue": True} if source == "cursor" else {}
        # --- tool activity (and the 🛑 Stop gate) ---
        if name in ("PreToolUse", "preToolUse", "beforeMCPExecution"):
            if not s.card:
                await self._start_task(s, "")
            if s.stop_requested:
                return self._deny(source, name, "The user pressed Stop on their phone. Stop working now and "
                                                "give a one-line summary of where you stopped.")
            s.tools += 1
            s.last_tool = _short_tool(str(ev.get("tool_name", "tool")), ev.get("tool_input"), s.cwd)
            s.card.add("🔧 " + esc(s.last_tool))  # type: ignore[union-attr]
            return {}
        if name == "beforeShellExecution":
            if not s.card:
                await self._start_task(s, "")
            if s.stop_requested:
                return {"permission": "deny", "user_message": "Stopped from the phone.",
                        "agent_message": "The user pressed Stop on their phone. Stop now."}
            if self.away():
                ok = await self._ask_permission(s, "Shell", str(ev.get("command", "")))
                if ok is not None:
                    return {"permission": "allow" if ok else "deny",
                            **({} if ok else {"agent_message": "The user denied this command from their phone."})}
            return {}
        if name in ("afterFileEdit",):
            if s.card:
                s.card.add("✏️ " + esc(str(ev.get("file_path", "")).replace(s.cwd + "/", "")))
            return {}
        if name == "afterAgentResponse":
            s.last_text = str(ev.get("text", ""))
            return {}
        # --- permission dialog (Claude Code) ---
        if name == "PermissionRequest":
            if not self.away():
                return {}  # at the Mac: the normal dialog shows; Notification tells the phone if it waits
            what = _short_tool(str(ev.get("tool_name", "tool")), ev.get("tool_input"), s.cwd)
            ok = await self._ask_permission(s, str(ev.get("tool_name", "tool")), what)
            if ok is None:
                return {}
            decision: dict[str, Any] = {"behavior": "allow" if ok else "deny"}
            if not ok:
                decision["message"] = "The user denied this from their phone."
            return {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}
        if name == "Notification":
            kind = ev.get("notification_type", "")
            if kind in ("permission_prompt", "idle_prompt", "agent_needs_input", "elicitation_dialog"):
                s.status = "waiting"
                await self.m.send(  # type: ignore[union-attr]
                    f"⏳ {s.label} is waiting for you at the Mac\n{esc(clip(str(ev.get('message', '')), 300))}"
                )
            return {}
        # --- finished ---
        if name in ("Stop", "stop"):
            return await self._finished(s, source, ev)
        if name in ("SessionEnd", "sessionEnd"):
            s.status = "ended"
            return {}
        if name in ("SessionStart", "sessionStart"):
            return {}
        return {}

    @staticmethod
    def _deny(source: str, name: str, reason: str) -> dict:
        if source == "cursor":
            return {"permission": "deny", "user_message": "Stopped from the phone.", "agent_message": reason}
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": reason}}

    async def _start_task(self, s: LocalSession, prompt: str) -> None:
        assert self.m
        if s.card:
            with contextlib.suppress(Exception):
                s.card.markup = None
                await s.card.flush(force=True)
        s.status, s.prompt, s.task_started, s.tools, s.stop_requested = "running", prompt, time.time(), 0, False
        s.last_text = ""
        s.card = LiveBlock(self.m, f"🖥 {s.label} (on the Mac)", max_lines=12, min_interval=3)
        s.card.markup = self._buttons(s)
        s.card.add("📝 " + esc(clip(prompt, 300)) if prompt else "📝 (task in progress)")
        await s.card.flush(force=True)

    async def _ask_permission(self, s: LocalSession, tool: str, what: str) -> bool | None:
        """Ask on the phone. None = no answer (or the user came back to the Mac): let the Mac decide."""
        assert self.m
        s.status = "waiting"
        task = asyncio.create_task(self.prompter.choose(
            self.m,
            f"🔐 {s.label} (on the Mac) wants to use <b>{esc(tool)}</b>\n<pre>{esc(clip(what, 600))}</pre>\n"
            "<i>You're away from the Mac, so I'm asking here.</i>",
            ["✅ Allow", "❌ Deny", "🖥 Ask on the Mac"],
            timeout=APPROVAL_WAIT_S,
            columns=3,
        ))
        while not task.done():
            await asyncio.sleep(POLL_S)
            if not task.done() and mac_idle_seconds() < 5:  # user is back at the Mac
                task.cancel()
        try:
            choice = task.result() if not task.cancelled() else None
        except (asyncio.CancelledError, Exception):  # noqa: BLE001
            choice = None
        s.status = "running"
        if choice == "✅ Allow":
            return True
        if choice == "❌ Deny":
            return False
        return None

    async def _finished(self, s: LocalSession, source: str, ev: dict) -> dict:
        assert self.m
        text = str(ev.get("last_assistant_message") or s.last_text or "").strip()
        status = str(ev.get("status", "completed"))
        secs = int(time.time() - (s.task_started or s.started))
        if s.card and not ev.get("stop_hook_active"):
            s.card.markup = None
            s.card.add(("✅ finished" if status == "completed" else f"⚠️ {esc(status)}") + f" · {s.tools} tool calls")
            with contextlib.suppress(Exception):
                await s.card.flush(force=True)
        s.status = "idle"
        # A message queued from the phone (💬) is delivered right away as the next instruction.
        if s.queued and not s.stop_requested:
            msg = "\n\n".join(s.queued)
            s.queued.clear()
            await self._start_task(s, msg)
            return self._continue(source, msg)
        head = f"{'✅ Done' if status == 'completed' else '⚠️ Ended (' + esc(status) + ')'} · {s.label} (on the Mac) · {secs // 60}m{secs % 60:02d}s"
        body = f"{head}\n{esc(clip(text, 2500))}" if text else head
        if s.stop_requested or not self.away():
            s.stop_requested = False
            # Another Stop hook (e.g. a tracker) can make Claude go round once more: update, don't repeat.
            if ev.get("stop_hook_active") and s.done_msg and time.time() - s.done_at < 600:
                await self.m.edit(s.done_msg, body)
            else:
                s.done_msg = await self.m.send(body)
            s.done_at = time.time()
            s.card = None
            return {}
        # Away from the Mac: keep the session open for a reply from the phone.
        loop = asyncio.get_running_loop()
        s.reply = loop.create_future()
        mid = await self.m.send(
            body + f"\n\n💬 <i>Reply to this message within {REPLY_WAIT_S // 60} min to give this session its next "
                   "instruction.</i>",
            markup=InlineKeyboardMarkup([[B("💬 Reply", callback_data=f"lc:r:{s.n}"),
                                          B("✅ Finish", callback_data=f"lc:f:{s.n}")]]),
        )
        s.reply_msg = mid
        if mid:
            self.reply_targets[mid] = f"{s.source}:{s.sid}"
        try:
            deadline = time.monotonic() + REPLY_WAIT_S
            while not s.reply.done() and time.monotonic() < deadline:
                await asyncio.sleep(POLL_S)
                if mac_idle_seconds() < 5:  # back at the Mac: let it finish normally
                    break
            answer = s.reply.result() if s.reply.done() else None
        finally:
            s.reply = None
            if mid:
                self.reply_targets.pop(mid, None)
        if mid:
            note = ("➡️ <b>Sent to the session</b>: " + esc(clip(answer, 300))) if answer else "✔️ Finished."
            await self.m.edit(mid, body + "\n\n" + note)
        s.card = None
        if not answer:
            return {}
        s.done_msg, s.done_at = None, 0.0
        await self._start_task(s, answer)
        return self._continue(source, answer)

    @staticmethod
    def _continue(source: str, msg: str) -> dict:
        if source == "cursor":
            return {"followup_message": msg}
        return {"decision": "block", "reason": f"New instruction from the user (sent from their phone): {msg}"}

    # ---------- phone actions ----------
    def session_by_n(self, n: int) -> LocalSession | None:
        key = self.by_n.get(n)
        return self.sessions.get(key) if key else None

    def deliver_reply(self, key: str, text: str) -> bool:
        s = self.sessions.get(key)
        if s and s.reply and not s.reply.done():
            s.reply.set_result(text)
            return True
        return False

    def finish(self, n: int) -> bool:
        s = self.session_by_n(n)
        if s and s.reply and not s.reply.done():
            s.reply.set_result(None)
            return True
        return False

    def stop(self, n: int) -> str:
        s = self.session_by_n(n)
        if not s:
            return "Session is gone."
        if s.reply and not s.reply.done():
            s.reply.set_result(None)
            return "✔️ Finished."
        s.stop_requested = True
        s.queued.clear()
        return "🛑 Stopping at its next step."

    def queue(self, n: int, text: str) -> str:
        s = self.session_by_n(n)
        if not s:
            return "Session is gone."
        if s.reply and not s.reply.done():
            s.reply.set_result(text)
            return "➡️ Sent."
        s.queued.append(text)
        return "🕒 Queued: it's sent as the next instruction when the current step finishes."

    def overview(self) -> tuple[str, InlineKeyboardMarkup | None]:
        live = [s for s in self.sessions.values() if s.status != "ended"]
        if not live:
            return ("🖥 <b>Local sessions</b>\nNo Claude Code or Cursor sessions seen on the Mac yet.\n"
                    "<i>They appear here as soon as you send them a prompt.</i>"), None
        lines = ["🖥 <b>Local sessions on the Mac</b>", ""]
        rows = []
        by_project: dict[str, list[LocalSession]] = {}
        for s in sorted(live, key=lambda x: -x.last_seen):
            by_project.setdefault(s.project, []).append(s)
        icon = {"running": "🔄", "waiting": "⏳", "idle": "💤"}
        for project, items in by_project.items():
            lines.append(f"📁 <b>{esc(project)}</b>")
            for s in items:
                ago = int(time.time() - s.last_seen)
                age = f"{ago // 60}m ago" if ago >= 60 else "just now"
                lines.append(f"  {icon.get(s.status, '•')} {ICON.get(s.source)} · {s.status} · {age}")
                if s.prompt:
                    lines.append(f"     📝 {esc(clip(s.prompt, 80))}")
                if s.last_tool and s.status == "running":
                    lines.append(f"     🔧 {esc(clip(s.last_tool, 80))}")
                if s.queued:
                    lines.append(f"     🕒 {len(s.queued)} message(s) queued")
                rows.append([B(f"🛑 {clip(project, 14)} {s.source}", callback_data=f"lc:s:{s.n}"),
                             B(f"💬 {clip(project, 14)} {s.source}", callback_data=f"lc:m:{s.n}")])
            lines.append("")
        lines.append(f"<i>Mac idle {int(mac_idle_seconds())}s. Phone approvals and reply-back kick in after {IDLE_S // 60} min.</i>")
        rows.append([B("🔄 Refresh", callback_data="lc:list:0")])
        return "\n".join(lines), InlineKeyboardMarkup(rows)
