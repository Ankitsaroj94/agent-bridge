"""Runs Cursor's headless agent (cursor-agent) and streams what it does."""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path

from .telegram_ui import clip

OnEvent = Callable[[str], Awaitable[None]]


def _describe_tool(tool_call: dict, cwd: Path) -> str:
    for key, val in tool_call.items():
        name = key.removesuffix("ToolCall")
        args = (val or {}).get("args", {}) if isinstance(val, dict) else {}
        target = args.get("path") or args.get("command") or args.get("pattern") or args.get("query") or ""
        target = str(target)
        if target.startswith(str(cwd)):
            target = target[len(str(cwd)) :].lstrip("/")
        return f"{name} {clip(target, 80)}".strip()
    return "tool"


async def _git(cwd: Path, *args: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        "git", *args, cwd=cwd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    out, _ = await proc.communicate()
    return out.decode(errors="replace")


@dataclass
class CursorResult:
    exit_code: int | None = None
    texts: list[str] = field(default_factory=list)
    result_text: str = ""
    errors: list[str] = field(default_factory=list)
    stderr: str = ""
    session_id: str | None = None
    before: str = ""
    after: str = ""
    stat: str = ""
    diff: str = ""

    @property
    def summary(self) -> str:
        return (self.result_text or "\n\n".join(self.texts)).strip()


async def run_cursor_raw(
    task: str,
    cwd: Path,
    *,
    cursor_bin: str,
    model: str | None,
    timeout_s: int,
    on_event: OnEvent,
    resume: str | None = None,
    mode: str | None = None,
) -> CursorResult:
    """Run one Cursor task in `cwd` (stream-json), collecting its text, session id and the git diff.

    resume: a Cursor chat id from an earlier run, to continue that conversation.
    mode: None (agent, may edit), "plan" or "ask" (read-only).
    """
    res = CursorResult(before=await _git(cwd, "status", "--porcelain"))
    cmd = [cursor_bin, "-p", "--force", "--trust", "--output-format", "stream-json", "--workspace", str(cwd)]
    if model:
        cmd += ["--model", model]
    if resume:
        cmd += ["--resume", resume]
    if mode:
        cmd += ["--mode", mode]
    cmd.append(task)

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        cwd=cwd,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env={**os.environ, "AGENT_BRIDGE_SESSION": "1"},  # skip the bridge's own local-session hooks
        limit=16 * 1024 * 1024,
    )
    texts, errors = res.texts, res.errors

    async def pump() -> None:
        assert proc.stdout
        async for raw in proc.stdout:
            line = raw.decode(errors="replace").strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            sid = ev.get("session_id") or ev.get("chatId") or ev.get("chat_id")
            if sid and isinstance(sid, str):
                res.session_id = sid
            t = ev.get("type")
            if t == "tool_call" and ev.get("subtype") == "started":
                await on_event("🟣 Cursor · " + _describe_tool(ev.get("tool_call", {}), cwd))
            elif t == "assistant":
                for block in ev.get("message", {}).get("content", []):
                    if block.get("type") == "text" and block.get("text", "").strip():
                        texts.append(block["text"])
                        await on_event("🟣 Cursor: " + clip(block["text"], 120))
            elif t == "result":
                res.result_text = ev.get("result") or ""
                if ev.get("is_error"):
                    errors.append(res.result_text)

    try:
        await asyncio.wait_for(pump(), timeout_s)
        await proc.wait()
    except TimeoutError:
        proc.kill()
        errors.append(f"Cursor timed out after {timeout_s}s and was stopped.")
    except asyncio.CancelledError:
        proc.kill()
        raise
    res.stderr = (await proc.stderr.read()).decode(errors="replace") if proc.stderr else ""
    res.exit_code = proc.returncode
    res.after = await _git(cwd, "status", "--porcelain")
    res.stat = await _git(cwd, "diff", "--stat")
    res.diff = await _git(cwd, "diff")
    return res


async def run_cursor(
    task: str,
    cwd: Path,
    *,
    cursor_bin: str,
    model: str | None,
    timeout_s: int,
    on_event: OnEvent,
) -> str:
    """Run one Cursor task in `cwd`. Returns a report (Cursor's summary + git diff) for Claude to review."""
    res = await run_cursor_raw(
        task, cwd, cursor_bin=cursor_bin, model=model, timeout_s=timeout_s, on_event=on_event
    )
    report = [
        f"Cursor exit code: {res.exit_code}",
        "Cursor summary:\n" + clip("\n".join(res.texts) or res.result_text or "(none)", 4000),
    ]
    if res.errors:
        report.append("Errors:\n" + clip("\n".join(res.errors) + "\n" + res.stderr, 3000))
    report += [
        "git status before Cursor ran:\n" + (res.before.strip() or "(clean)"),
        "git status after:\n" + (res.after.strip() or "(clean)"),
        "git diff --stat:\n" + (res.stat.strip() or "(no tracked changes)"),
        "git diff (may be truncated, and includes changes that existed before Cursor ran):\n"
        + clip(res.diff, 30000),
        "Review this diff yourself (read the changed files if needed) and verify before marking the step done.",
    ]
    return "\n\n".join(report)


# ---------------- model catalog ----------------
_ZW = re.compile(r"[\u200b-\u200f\u2060\ufeff]")
_SUFFIXES = {"low", "medium", "high", "xhigh", "max", "none", "fast", "thinking", "minimal"}
_LABEL_NOISE = re.compile(
    r"\s*\b(Low|Medium|High|Extra High|Max|Minimal|None|Fast|Thinking|\(NO ZDR\))\b", re.IGNORECASE
)
FAMILY_NAMES = {
    "auto": "⚡ Auto", "composer": "Composer", "claude": "Claude", "gpt": "GPT", "codex": "Codex",
    "grok": "Grok", "gemini": "Gemini", "deepseek": "DeepSeek", "kimi": "Kimi", "glm": "GLM",
}
FAMILY_ORDER = ["auto", "composer", "claude", "gpt", "codex", "grok", "gemini"]


def parse_models(text: str) -> list[tuple[str, str]]:
    """'id - Label' lines from `cursor-agent --list-models` -> [(id, label)]."""
    out = []
    for line in _ZW.sub("", text).splitlines():
        mid, sep, label = line.strip().partition(" - ")
        if sep and mid and " " not in mid:
            out.append((mid, label.replace("(current, default)", "").strip() or mid))
    return out


def _family(mid: str) -> str:
    m = re.sub(r"^cursor-", "", mid)
    if "codex" in m:
        return "codex"
    return re.split(r"[-.\d]", m, maxsplit=1)[0] or m


def _base(mid: str) -> str:
    parts = mid.split("-")
    while len(parts) > 1 and parts[-1] in _SUFFIXES:
        parts.pop()
    return "-".join(parts)


Variant = tuple[str, str]  # (model id, label)
Base = tuple[str, list[Variant]]  # (display name, variants)
Family = tuple[str, str, list[Base]]  # (key, display name, bases)


def build_catalog(models: list[tuple[str, str]]) -> list[Family]:
    """Groups Cursor's long model list into family -> base model -> variants (effort / fast)."""
    fams: dict[str, dict[str, list[Variant]]] = {}
    for mid, label in models:
        fams.setdefault(_family(mid), {}).setdefault(_base(mid), []).append((mid, label))
    order = {k: i for i, k in enumerate(FAMILY_ORDER)}
    keys = sorted(fams, key=lambda k: (order.get(k, 99), -sum(len(v) for v in fams[k].values()), k))
    catalog: list[Family] = []
    for k in keys:
        bases: list[Base] = []
        for variants in fams[k].values():
            name = _LABEL_NOISE.sub("", min((lbl for _, lbl in variants), key=len)).strip(" -") or variants[0][0]
            bases.append((name, variants))
        catalog.append((k, FAMILY_NAMES.get(k, k.title()), bases))
    return catalog


async def list_models(cursor_bin: str) -> list[tuple[str, str]]:
    proc = await asyncio.create_subprocess_exec(
        cursor_bin, "--list-models", stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), 60)
    except TimeoutError:
        proc.kill()
        return []
    return parse_models(out.decode(errors="replace"))
