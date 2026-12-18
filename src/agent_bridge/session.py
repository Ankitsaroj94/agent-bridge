"""One Claude Code session per project, driven from Telegram."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultMessage,
    TextBlock,
    ToolPermissionContext,
    ToolUseBlock,
    create_sdk_mcp_server,
    tool,
)

from .config import Settings
from .cursor_runner import run_cursor, run_cursor_raw
from .router import CHAT_MODEL, WORK_MODEL, classify
from .telegram_ui import LiveBlock, Messenger, Prompter, clip, esc

log = logging.getLogger(__name__)

ORCHESTRATOR_PROMPT = """
## You are being driven remotely from Telegram
The user is on their phone. Everything you write is sent to them as Telegram messages, so keep
progress text short (1-2 lines) and put detail only in the final report.

## Simple conversation
Greetings, thanks, quick questions and status checks: answer directly in 1-3 lines. Skip the checklist.

## How to work every real task
1. First call `mcp__bridge__update_checklist` with the full list of steps (plan, implement, verify,
   test, report). Update it every time a step starts or finishes. No step may be skipped silently:
   a step you cannot do gets status "skipped" plus a reason.
2. Decide who does each implementation step:
   - YOU do complex work: planning, architecture, multi-file or risky changes, debugging,
     anything that needs judgment.
   - CURSOR does small, well-defined edits (rename, add a field, small UI tweak, copy change,
     a simple function, boilerplate) via `mcp__bridge__delegate_to_cursor`. Give Cursor an exact,
     self-contained instruction: files, what to change, constraints. One small task per call.
   - If the user's message starts with "[FORCE CURSOR]" delegate the implementation to Cursor;
     if it starts with "[FORCE CLAUDE]" do not delegate at all.
3. After every Cursor run, review its diff yourself. Fix or re-delegate anything wrong.
4. Verify: run the project's analyzer/linter/tests/build as appropriate for the stack, and fix failures.
5. Finish with a short report: what changed (files), who did each step (Claude/Cursor), test results,
   anything left for the user.
You may also work with files anywhere in the user's home folder when they ask (use absolute paths).
When the user asks for a file (APK, PDF, screenshot, log...), send it with `mcp__bridge__send_file`
(max 50 MB). For anything bigger, or a whole folder, use `mcp__bridge__share_link` instead (no size
limit, direct download from this Mac over Tailscale): don't shrink or split builds just to fit Telegram.
If you need a decision from the user, use AskUserQuestion. Do not commit or push unless asked.
"""

EDIT_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
MAX_UPLOAD_BYTES = 50 * 1024 * 1024

def model_label(model: str | None) -> str:
    """claude-haiku-5-5 -> Haiku 5.5"""
    if not model:
        return "default"
    parts = model.removeprefix("claude-").split("-")
    name = [p for p in parts if not p.isdigit()]
    ver = [p for p in parts if p.isdigit()]
    return " ".join(w.title() for w in name) + (" " + ".".join(ver) if ver else "")


STATUS_ICON = {"pending": "⬜", "in_progress": "🔄", "completed": "✅", "done": "✅", "skipped": "⏭", "failed": "❌"}


def _short_input(name: str, inp: dict[str, Any], cwd: Path) -> str:
    def rel(p: str) -> str:
        return p[len(str(cwd)) :].lstrip("/") if p.startswith(str(cwd)) else p

    if name == "Bash":
        return clip(inp.get("command", ""), 300)
    if name in ("Edit", "Write", "Read", "NotebookEdit", "MultiEdit"):
        return rel(inp.get("file_path", inp.get("notebook_path", "")))
    if name in ("Grep", "Glob"):
        return clip(str(inp.get("pattern", "")), 100)
    if name.endswith("delegate_to_cursor"):
        return clip(inp.get("task", ""), 600)
    if name in ("WebFetch", "WebSearch"):
        return clip(str(inp.get("url") or inp.get("query", "")), 150)
    if name == "Agent" or name == "Task":
        return clip(str(inp.get("description", "")), 120)
    return clip(json.dumps(inp, ensure_ascii=False), 200)


def _details(name: str, inp: dict[str, Any], cwd: Path) -> str:
    """Longer preview for approval prompts."""
    if name == "Edit":
        return (
            f"{esc(_short_input(name, inp, cwd))}\n<pre>- {esc(clip(inp.get('old_string', ''), 500))}\n"
            f"+ {esc(clip(inp.get('new_string', ''), 500))}</pre>"
        )
    if name == "Write":
        return f"{esc(_short_input(name, inp, cwd))}\n<pre>{esc(clip(inp.get('content', ''), 700))}</pre>"
    if name == "ExitPlanMode":
        return "📝 <b>Plan</b> (Allow = start implementing it)\n" + esc(clip(str(inp.get("plan", "")), 3000))
    return f"<pre>{esc(_short_input(name, inp, cwd))}</pre>"


class ProjectSession:
    def __init__(self, name: str, path: Path, settings: Settings, m: Messenger, prompter: Prompter, state):
        self.name = name
        self.path = path
        self.s = settings
        self.m = m
        self.prompter = prompter
        self.state = state  # BridgeState (yolo flag lives there)
        self.client: ClaudeSDKClient | None = None
        self.model_in_use: str | None = None
        self.queue: asyncio.Queue[tuple[str, bool]] = asyncio.Queue()
        self.busy = False
        self.allow_all = False  # "Allow all" tapped for this session
        self.current: str | None = None
        self.started_at = 0.0
        self.log: LiveBlock | None = None
        self.checklist: LiveBlock | None = None
        self.cursor_chat: str | None = None  # Cursor chat id, so follow-ups continue the same conversation
        self._cursor_task: asyncio.Task | None = None
        self.worker = asyncio.create_task(self._worker())
        self._flusher: asyncio.Task | None = None

    # ---------- tools exposed to Claude ----------
    def _mcp_server(self):
        session = self

        @tool(
            "update_checklist",
            "Show the user the task's step checklist on their phone. Call at the start and whenever a "
            "step changes. status: pending | in_progress | completed | skipped | failed.",
            {
                "type": "object",
                "properties": {
                    "steps": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "step": {"type": "string"},
                                "status": {"type": "string"},
                                "owner": {"type": "string", "description": "Claude or Cursor"},
                                "note": {"type": "string"},
                            },
                            "required": ["step", "status"],
                        },
                    }
                },
                "required": ["steps"],
            },
        )
        async def update_checklist(args: dict[str, Any]) -> dict[str, Any]:
            session._render_checklist(
                [
                    (s.get("status", "pending"), s.get("step", ""), s.get("owner", ""), s.get("note", ""))
                    for s in args.get("steps", [])
                ]
            )
            return {"content": [{"type": "text", "text": "Checklist shown to the user."}]}

        @tool(
            "delegate_to_cursor",
            "Hand a small, well-defined coding task to the Cursor agent, which edits files in this "
            "project. Returns Cursor's summary and the resulting git diff for you to review. Give a "
            "precise, self-contained instruction (files, exact change, constraints).",
            {"task": str},
        )
        async def delegate_to_cursor(args: dict[str, Any]) -> dict[str, Any]:
            task = args.get("task", "").strip()
            if not task:
                return {"content": [{"type": "text", "text": "Empty task."}], "is_error": True}
            await session.m.send(f"🟣 <b>[{esc(session.name)}] Cursor started</b>\n{esc(clip(task, 500))}", silent=True)

            async def on_event(line: str) -> None:
                if session.log:
                    session.log.add(esc(line))

            report = await run_cursor(
                task,
                session.path,
                cursor_bin=session.s.cursor_bin,
                model=session.state.cursor_model,
                timeout_s=session.s.cursor_timeout_s,
                on_event=on_event,
            )
            await session.m.send(f"🟣 [{esc(session.name)}] Cursor finished, Claude is reviewing the diff.", silent=True)
            return {"content": [{"type": "text", "text": report}]}

        @tool(
            "send_file",
            "Send a local file (APK, IPA, PDF, image, zip, log...) to the user's Telegram chat as a "
            "document. Use an absolute path. Telegram bots can upload at most 50 MB; for bigger files "
            "use share_link instead.",
            {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Absolute path of the file to send"},
                    "caption": {"type": "string", "description": "Optional short caption"},
                },
                "required": ["path"],
            },
        )
        async def send_file(args: dict[str, Any]) -> dict[str, Any]:
            p = Path(os.path.expanduser(args.get("path", ""))).resolve()
            if not p.is_file():
                return {"content": [{"type": "text", "text": f"Not a file: {p}"}], "is_error": True}
            size = p.stat().st_size
            if size > MAX_UPLOAD_BYTES:
                return {
                    "content": [{"type": "text", "text": f"{p.name} is {size / 1e6:.1f} MB; Telegram bot uploads are capped at 50 MB. Use share_link."}],
                    "is_error": True,
                }
            try:
                await session.m.send_document(str(p), args.get("caption", ""))
            except Exception as e:  # noqa: BLE001 - report any upload failure back to Claude
                return {"content": [{"type": "text", "text": f"Upload failed: {e}"}], "is_error": True}
            return {"content": [{"type": "text", "text": f"Sent {p.name} ({size / 1e6:.1f} MB) to Telegram."}]}

        @tool(
            "share_link",
            "Give the user a direct download link (over their private Tailscale network, nothing is "
            "uploaded to any cloud) for a local file or folder of ANY size. Use it for files over 50 MB "
            "(release APKs/IPAs, videos, archives) or whole folders. The link is posted to their Telegram "
            "with a Download button and expires after a day.",
            {
                "type": "object",
                "properties": {"path": {"type": "string", "description": "Absolute path of the file or folder"}},
                "required": ["path"],
            },
        )
        async def share_link(args: dict[str, Any]) -> dict[str, Any]:
            from .menus import share_path  # local import: menus imports this module

            p = Path(os.path.expanduser(args.get("path", ""))).resolve()
            if not p.exists():
                return {"content": [{"type": "text", "text": f"Not found: {p}"}], "is_error": True}
            before = {sh.token for sh in session.state.shares.active()}
            await share_path(session.state, p)
            new = [sh for sh in session.state.shares.active() if sh.token not in before]
            if not new:
                return {
                    "content": [{"type": "text", "text": "No link was created (secret file, or Tailscale/web server is down); "
                                 "the user was told why."}],
                    "is_error": True,
                }
            url = session.state.web.link(new[0]) if session.state.web else None
            return {"content": [{"type": "text", "text": f"Posted a download link for {p.name} to Telegram: {url}"}]}

        return create_sdk_mcp_server("bridge", tools=[update_checklist, delegate_to_cursor, send_file, share_link])

    def _render_checklist(self, items: list[tuple[str, str, str, str]]) -> None:
        if not self.checklist:
            self.checklist = LiveBlock(self.m, f"📋 <b>[{esc(self.name)}] Checklist</b>", max_lines=40, min_interval=1.5)
        lines = []
        for status, step, owner, note in items:
            icon = STATUS_ICON.get(status.lower(), "•")
            who = f" <i>({esc(owner)})</i>" if owner else ""
            extra = f" — {esc(clip(note, 80))}" if note else ""
            lines.append(f"{icon} {esc(clip(step, 120))}{who}{extra}")
        self.checklist.set_lines(lines)

    # ---------- permissions ----------
    async def _can_use_tool(self, name: str, inp: dict[str, Any], ctx: ToolPermissionContext):
        if name == "AskUserQuestion":
            return await self._ask_user_question(inp)
        if self.state.yolo or self.allow_all:
            return PermissionResultAllow(updated_input=inp)
        if self.state.mode == "edits" and name in EDIT_TOOLS:
            return PermissionResultAllow(updated_input=inp)

        title = ctx.title or f"Claude wants to use {name}"
        reason = f"\n<i>{esc(ctx.decision_reason)}</i>" if ctx.decision_reason else ""
        prompt = f"🔐 <b>[{esc(self.name)}] {esc(title)}</b>{reason}\n{_details(name, inp, self.path)}"
        choice = await self.prompter.choose(
            self.m,
            prompt,
            ["✅ Allow", "❌ Deny", "✅ Allow all (this task)", "⚡ Skip all permissions", "✍️ Deny + tell why"],
            timeout=self.s.approval_timeout_s,
        )
        if choice in ("✅ Allow",):
            return PermissionResultAllow(updated_input=inp)
        if choice == "✅ Allow all (this task)":
            self.allow_all = True
            return PermissionResultAllow(updated_input=inp)
        if choice == "⚡ Skip all permissions":
            self.state.yolo = True
            await self.m.send("⚡ YOLO on: every tool call is now auto-approved. /yolo off to undo.")
            return PermissionResultAllow(updated_input=inp)
        if choice == "✍️ Deny + tell why":
            why = await self.prompter.ask_text(self.m, "✍️ Type what Claude should do instead:", timeout=self.s.approval_timeout_s)
            return PermissionResultDeny(message=f"User denied this. Their instruction: {why or '(no reply)'}")
        if choice is None:
            await self.m.send("⏱ Approval timed out, so I denied it.")
            return PermissionResultDeny(message="User did not respond to the approval request in time.")
        return PermissionResultDeny(message="User denied this tool call.")

    async def _ask_user_question(self, inp: dict[str, Any]):
        answers: dict[str, str] = {}
        for q in inp.get("questions", []):
            labels = [o.get("label", "") for o in q.get("options", [])]
            desc = "\n".join(
                f"• <b>{esc(o.get('label', ''))}</b>: {esc(o.get('description', ''))}" for o in q.get("options", [])
            )
            multi = " (several allowed: type them comma-separated)" if q.get("multiSelect") else ""
            prompt = f"❓ <b>[{esc(self.name)}] {esc(q.get('question', ''))}</b>{multi}\n{desc}"
            ans = await self.prompter.choose(
                self.m, prompt, labels, timeout=self.s.approval_timeout_s, columns=1, allow_text=True
            )
            answers[q.get("question", "")] = ans or "(no answer — use your best judgment)"
        return PermissionResultAllow(updated_input={**inp, "answers": answers})

    # ---------- lifecycle ----------
    async def _ensure_client(self, model: str) -> ClaudeSDKClient:
        if self.client:
            if model != self.model_in_use:
                await self.client.set_model(model)
                self.model_in_use = model
            return self.client
        opts = ClaudeAgentOptions(
            cwd=str(self.path),
            setting_sources=["user", "project", "local"],
            add_dirs=[str(Path.home())],  # Claude may read/work anywhere in your home folder (approvals still apply)
            system_prompt={"type": "preset", "preset": "claude_code", "append": ORCHESTRATOR_PROMPT},
            mcp_servers={"bridge": self._mcp_server()},
            allowed_tools=["mcp__bridge__update_checklist"],
            can_use_tool=self._can_use_tool,
            permission_mode="default",
            env={"AGENT_BRIDGE_SESSION": "1"},  # our own hooks ignore bot-driven sessions (no echo)
            model=model,
            stderr=lambda line: log.debug("[claude %s] %s", self.name, line),
        )
        self.client = ClaudeSDKClient(options=opts)
        await self.client.connect()
        self.model_in_use = model
        return self.client

    async def reset(self, cancel_prompts: bool = True) -> None:
        await self.stop(cancel_prompts)
        if self.client:
            try:
                await self.client.disconnect()
            except Exception as e:  # noqa: BLE001
                log.debug("disconnect failed: %s", e)
        self.client = None
        self.allow_all = False
        self.cursor_chat = None

    async def stop(self, cancel_prompts: bool = True) -> None:
        """cancel_prompts=False keeps other sessions' pending questions (the prompter is shared)."""
        while not self.queue.empty():
            self.queue.get_nowait()
        if self._cursor_task and not self._cursor_task.done():
            self._cursor_task.cancel()  # kills the cursor-agent process
        if self.busy and self.client:
            try:
                await self.client.interrupt()
            except Exception as e:  # noqa: BLE001
                log.warning("interrupt failed: %s", e)
        if cancel_prompts:
            self.prompter.cancel_all()

    def submit(self, prompt: str, *, plan_only: bool = False, route: str = "auto") -> int:
        """route: 'auto' (cheap model for chat, Opus for work), 'work' (always the work model), or
        'claude' (Claude even when the Cursor engine is selected, e.g. /claude)."""
        self.queue.put_nowait((prompt, plan_only, route))
        return self.queue.qsize() + (1 if self.busy else 0)

    async def _pick_model(self, prompt: str, route: str) -> str:
        if self.state.model:  # fixed model chosen with /model
            return self.state.model
        if route == "work":
            return WORK_MODEL
        return CHAT_MODEL if await classify(prompt) == "chat" else WORK_MODEL

    async def _flush_loop(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            for block in (self.checklist, self.log):
                if block:
                    await block.flush()

    async def _worker(self) -> None:
        while True:
            prompt, plan_only, route = await self.queue.get()
            self.busy = True
            self.current = prompt
            self.started_at = time.monotonic()
            self.allow_all = False
            self.checklist = None
            self._flusher = None
            try:
                if self.state.engine == "cursor" and route != "claude":
                    await self._run_cursor_task(prompt, plan_only)
                    continue
                model = await self._pick_model(prompt, route)
                label = model_label(model)
                self.log = LiveBlock(self.m, f"⚙️ <b>[{esc(self.name)}] Activity</b> · {esc(label)}")
                self._flusher = asyncio.create_task(self._flush_loop())
                client = await self._ensure_client(model)
                if plan_only:
                    await client.set_permission_mode("plan")
                try:
                    await client.query(prompt)
                    async for msg in client.receive_response():
                        await self._handle(msg)
                finally:
                    if plan_only and self.client:
                        await self.client.set_permission_mode("default")
            except Exception as e:
                log.exception("task failed")
                await self.m.send(f"💥 [{esc(self.name)}] Error: <pre>{esc(clip(str(e), 1500))}</pre>")
                self.client = None  # reconnect fresh next time
            finally:
                if self._flusher:
                    self._flusher.cancel()
                for block in (self.checklist, self.log):
                    if block:
                        await block.flush(force=True)
                self.busy = False
                self.current = None

    async def _run_cursor_task(self, prompt: str, plan_only: bool) -> None:
        """Cursor engine: the task goes straight to cursor-agent with the chosen model."""
        for tag in ("[FORCE CLAUDE] ", "[FORCE CURSOR] ", "[PLAN ONLY] "):
            prompt = prompt.replace(tag, "")
        label = self.state.cursor_label
        if self.state.mode == "ask" and not plan_only:
            choice = await self.prompter.choose(
                self.m,
                f"🟣 <b>[{esc(self.name)}] Run with Cursor · {esc(label)}?</b>\n"
                f"{esc(clip(prompt, 300))}\n\n<i>Cursor's CLI can't ask before each action: it edits files and "
                "runs commands on its own. (/mode edits or yolo skips this question.)</i>",
                ["✅ Run", "📋 Plan only", "❌ Cancel"],
                timeout=self.s.approval_timeout_s,
                columns=3,
            )
            if choice not in ("✅ Run", "📋 Plan only"):
                await self.m.send(f"❌ [{esc(self.name)}] Cancelled.", silent=True)
                return
            plan_only = choice == "📋 Plan only"
        mode = "plan" if plan_only else None
        cont = " · continuing chat" if self.cursor_chat else ""
        self.log = LiveBlock(self.m, f"🟣 <b>[{esc(self.name)}] Cursor</b> · {esc(label)}{' · plan' if mode else ''}{cont}")
        self._flusher = asyncio.create_task(self._flush_loop())

        async def on_event(line: str) -> None:
            if self.log:
                self.log.add(esc(line.removeprefix("🟣 Cursor · ").removeprefix("🟣 ")))

        self._cursor_task = asyncio.create_task(run_cursor_raw(
            prompt, self.path, cursor_bin=self.s.cursor_bin, model=self.state.cursor_model,
            timeout_s=self.s.cursor_timeout_s, on_event=on_event, resume=self.cursor_chat, mode=mode,
        ))
        try:
            res = await self._cursor_task
        except asyncio.CancelledError:
            await self.m.send(f"🛑 [{esc(self.name)}] Cursor stopped.")
            return
        finally:
            self._cursor_task = None
        if res.session_id:
            self.cursor_chat = res.session_id
        if res.summary:
            await self.m.send(f"💬 <b>[{esc(self.name)}] Cursor</b>\n{esc(clip(res.summary, 3500))}")
        secs = int(time.monotonic() - self.started_at)
        failed = bool(res.errors) or res.exit_code not in (0, None)
        head = "❌ Cursor finished with an error" if failed else "✅ Done"
        lines = [f"{head} <b>[{esc(self.name)}]</b> · Cursor · {esc(label)} · {secs // 60}m{secs % 60:02d}s"]
        if res.errors:
            lines.append(f"<pre>{esc(clip(chr(10).join(res.errors) + chr(10) + res.stderr, 1200))}</pre>")
        if res.stat.strip():
            lines.append(f"<pre>{esc(clip(res.stat.strip(), 1200))}</pre>")
        elif res.after == res.before:
            lines.append("No file changes.")
        lines.append("<i>Reply to continue this Cursor chat, /new for a fresh one.</i>")
        await self.m.send("\n".join(lines))

    async def _handle(self, msg) -> None:
        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                if isinstance(block, TextBlock) and block.text.strip():
                    await self.m.send(f"💬 <b>[{esc(self.name)}]</b> {esc(block.text.strip())}", silent=True)
                elif isinstance(block, ToolUseBlock):
                    if block.name == "TodoWrite":
                        todos = block.input.get("todos", [])
                        self._render_checklist([(t.get("status", ""), t.get("content", ""), "", "") for t in todos])
                    elif block.name.endswith("update_checklist"):
                        pass
                    elif self.log:
                        self.log.add(f"🔧 {esc(block.name)} · {esc(_short_input(block.name, block.input, self.path))}")
        elif isinstance(msg, ResultMessage):
            secs = int(time.monotonic() - self.started_at)
            label = model_label(self.model_in_use)
            # On a claude.ai subscription this is only an API-price estimate, not a charge: hidden unless asked for.
            show = os.environ.get("SHOW_COST", "").lower() in ("1", "true", "yes")
            cost = f" · ≈${msg.total_cost_usd:.2f} API-equivalent" if show and msg.total_cost_usd else ""
            ok = "❌ Finished with an error" if msg.is_error else "✅ Done"
            await self.m.send(
                f"{ok} <b>[{esc(self.name)}]</b> · {esc(label)} · {secs // 60}m{secs % 60:02d}s · {msg.num_turns} turns{cost}\n"
                f"<i>Reply to continue in this session, /new for a fresh one.</i>"
            )
