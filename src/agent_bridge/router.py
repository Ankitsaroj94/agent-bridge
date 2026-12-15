"""Decides per message whether the cheap chat model is enough or the work model (Opus) is needed."""

from __future__ import annotations

import logging
import os

from claude_agent_sdk import AssistantMessage, ClaudeAgentOptions, TextBlock, query

log = logging.getLogger(__name__)

CHAT_MODEL = os.environ.get("CHAT_MODEL", "claude-haiku-5-5")
WORK_MODEL = os.environ.get("WORK_MODEL", "claude-opus-5-5")

_SYSTEM = (
    "Classify the user's message to a coding assistant. Reply with exactly one word: "
    "CHAT if it is a greeting, small talk, thanks, a status question or acknowledgement, or a simple "
    "general question answerable without looking at or changing the code; "
    "WORK if it asks to change/build/fix/refactor code, plan, debug, review, investigate the codebase, "
    "run builds/tests, continue or approve earlier work, or anything that needs careful thinking. "
    "When unsure, answer WORK."
)


async def classify(message: str) -> str:
    """Returns 'chat' or 'work'. Any failure falls back to 'work' (the safe choice)."""
    out = ""
    try:
        async for m in query(
            prompt=message[:2000],
            options=ClaudeAgentOptions(
                model=CHAT_MODEL,
                system_prompt=_SYSTEM,
                tools=[],
                max_turns=1,
                setting_sources=[],
                cwd=os.path.expanduser("~"),
            ),
        ):
            if isinstance(m, AssistantMessage):
                out += "".join(b.text for b in m.content if isinstance(b, TextBlock))
    except Exception as e:  # noqa: BLE001
        log.warning("classifier failed, using work model: %s", e)
        return "work"
    return "chat" if out.strip().upper().startswith("CHAT") else "work"
