import asyncio
from pathlib import Path

import pytest

from agent_bridge import local_sessions as ls
from agent_bridge.local_sessions import LocalMonitor
from agent_bridge.telegram_ui import Prompter


class FakeM:
    chat_id = 1

    def __init__(self):
        self.sent, self.edits, self._id = [], [], 100

    async def send(self, text, silent=False, markup=None):
        self._id += 1
        self.sent.append((self._id, text, markup))
        return self._id

    async def edit(self, mid, text, markup=None):
        self.edits.append((mid, text))


@pytest.fixture
def mon(monkeypatch):
    monkeypatch.setattr(ls, "POLL_S", 0.01)
    idle = {"s": 0.0}
    monkeypatch.setattr(ls, "mac_idle_seconds", lambda: idle["s"])
    m = LocalMonitor(Path("/Users/me/projects"), Prompter())
    m.m = FakeM()
    m.idle = idle
    return m


def ev(name, **kw):
    return {"hook_event_name": name, "session_id": "s1", "cwd": "/Users/me/projects/shop-app/lib", **kw}


async def test_task_card_and_done_at_the_mac(mon):
    assert await mon.handle("claude", ev("UserPromptSubmit", prompt="fix the login bug")) == {}
    assert await mon.handle("claude", ev("PreToolUse", tool_name="Edit",
                                         tool_input={"file_path": "/Users/me/projects/shop-app/lib/auth.dart"})) == {}
    s = next(iter(mon.sessions.values()))
    assert s.project == "shop-app" and s.status == "running" and s.tools == 1
    assert s.last_tool == "Edit · auth.dart"  # relative to the session folder
    out = await mon.handle("claude", ev("Stop", last_assistant_message="Fixed: token refresh."))
    assert out == {}  # at the Mac: finishes normally, no waiting
    assert "Fixed: token refresh." in mon.m.sent[-1][1] and "shop-app" in mon.m.sent[-1][1]


async def test_stop_button_denies_next_tool(mon):
    await mon.handle("claude", ev("UserPromptSubmit", prompt="refactor"))
    s = next(iter(mon.sessions.values()))
    mon.stop(s.n)
    out = await mon.handle("claude", ev("PreToolUse", tool_name="Bash", tool_input={"command": "rm -rf build"}))
    assert out["hookSpecificOutput"]["permissionDecision"] == "deny"


async def test_permission_at_mac_is_left_to_the_dialog(mon):
    await mon.handle("claude", ev("UserPromptSubmit", prompt="x"))
    assert await mon.handle("claude", ev("PermissionRequest", tool_name="Bash", tool_input={"command": "ls"})) == {}


async def test_permission_when_away_goes_to_phone(mon):
    mon.idle["s"] = 600
    await mon.handle("claude", ev("UserPromptSubmit", prompt="deploy"))
    task = asyncio.create_task(mon.handle("claude", ev("PermissionRequest", tool_name="Bash",
                                                        tool_input={"command": "npm publish"})))
    for _ in range(100):
        await asyncio.sleep(0.01)
        if mon.prompter.pending:
            break
    rid = next(iter(mon.prompter.pending))
    assert "npm publish" in mon.m.sent[-1][1]
    mon.prompter.resolve_button(rid, 0)  # ✅ Allow
    out = await task
    assert out["hookSpecificOutput"]["decision"]["behavior"] == "allow"


async def test_permission_released_when_user_returns_to_mac(mon):
    mon.idle["s"] = 600
    await mon.handle("claude", ev("UserPromptSubmit", prompt="x"))
    task = asyncio.create_task(mon.handle("claude", ev("PermissionRequest", tool_name="Bash", tool_input={})))
    await asyncio.sleep(0.05)
    mon.idle["s"] = 1  # touched the keyboard
    assert await asyncio.wait_for(task, 2) == {}  # the Mac's own dialog takes over


async def test_reply_from_phone_continues_same_session(mon):
    mon.idle["s"] = 600
    await mon.handle("claude", ev("UserPromptSubmit", prompt="write tests"))
    task = asyncio.create_task(mon.handle("claude", ev("Stop", last_assistant_message="Added 12 tests.")))
    for _ in range(100):
        await asyncio.sleep(0.01)
        if mon.reply_targets:
            break
    _mid, key = next(iter(mon.reply_targets.items()))
    assert mon.deliver_reply(key, "now run them") is True
    out = await task
    assert out == {"decision": "block", "reason": "New instruction from the user (sent from their phone): now run them"}
    assert not mon.reply_targets


async def test_queued_message_is_delivered_at_next_stop(mon):
    await mon.handle("claude", ev("UserPromptSubmit", prompt="build"))
    s = next(iter(mon.sessions.values()))
    assert "Queued" in mon.queue(s.n, "also bump the version")
    out = await mon.handle("claude", ev("Stop", last_assistant_message="built"))
    assert out["decision"] == "block" and "bump the version" in out["reason"]


async def test_cursor_shell_approval_and_followup(mon):
    mon.idle["s"] = 600
    cev = {"conversation_id": "c9", "workspace_roots": ["/Users/me/projects/api"]}
    assert await mon.handle("cursor", {"hook_event_name": "beforeSubmitPrompt", "prompt": "add endpoint", **cev}) == {"continue": True}
    task = asyncio.create_task(mon.handle("cursor", {"hook_event_name": "beforeShellExecution", "command": "npm i", **cev}))
    for _ in range(100):
        await asyncio.sleep(0.01)
        if mon.prompter.pending:
            break
    mon.prompter.resolve_button(next(iter(mon.prompter.pending)), 1)  # ❌ Deny
    assert (await task)["permission"] == "deny"
    s = next(iter(mon.sessions.values()))
    assert s.project == "api" and s.source == "cursor"
    mon.queue(s.n, "use pnpm instead")
    out = await mon.handle("cursor", {"hook_event_name": "stop", "status": "completed", **cev})
    assert out == {"followup_message": "use pnpm instead"}


async def test_overview_groups_by_project(mon):
    await mon.handle("claude", ev("UserPromptSubmit", prompt="a"))
    await mon.handle("claude", {**ev("UserPromptSubmit", prompt="b"), "session_id": "s2",
                                "cwd": "/Users/me/projects/web"})
    await mon.handle("cursor", {"hook_event_name": "beforeSubmitPrompt", "prompt": "c", "conversation_id": "x",
                                "workspace_roots": ["/Users/me/projects/web"]})
    text, markup = mon.overview()
    assert text.count("📁") == 2 and "shop-app" in text and "web" in text
    assert all(len(b.callback_data) <= 64 for row in markup.inline_keyboard for b in row)


async def test_second_stop_updates_instead_of_repeating(mon):
    await mon.handle("claude", ev("UserPromptSubmit", prompt="x"))
    await mon.handle("claude", ev("Stop", last_assistant_message="first"))
    n_sent = len(mon.m.sent)
    await mon.handle("claude", ev("Stop", last_assistant_message="second", stop_hook_active=True))
    assert len(mon.m.sent) == n_sent and "second" in mon.m.edits[-1][1]
