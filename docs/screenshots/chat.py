"""Renders Telegram-style chat mockups of the bot's real messages (for the README).

Each screen is a list of messages; bot messages use the same HTML and button labels the bot sends.
"""

from __future__ import annotations

import html

CSS = """
*{box-sizing:border-box;margin:0;padding:0}
body{width:430px;height:932px;font:15px/1.38 -apple-system,"SF Pro Text",system-ui,sans-serif;color:#fff;
  background:#0e1621;overflow:hidden;display:flex;flex-direction:column}
.top{height:96px;padding:46px 14px 0;background:#17212b;display:flex;gap:11px;align-items:center;flex:none}
.top .back{color:#6ab3f3;font-size:28px;width:18px}
.av{width:38px;height:38px;border-radius:50%;background:linear-gradient(135deg,#ff9a3c,#c2410c);display:flex;
  align-items:center;justify-content:center;font-size:19px}
.top b{display:block;font-size:16px}.top small{color:#7e8a96;font-size:13px}
.chat{flex:1;padding:10px 8px;display:flex;flex-direction:column;justify-content:flex-end;gap:6px;overflow:hidden;
  background:radial-gradient(circle at 30% 20%,#13202d,#0e1621 60%)}
.msg{max-width:86%;padding:7px 10px 6px;border-radius:14px;white-space:pre-wrap;word-wrap:break-word;position:relative}
.bot{align-self:flex-start;background:#182533;border-bottom-left-radius:4px}
.me{align-self:flex-end;background:#2b5278;border-bottom-right-radius:4px}
.msg .t{float:right;color:#7e8a96;font-size:11px;margin:6px 0 -3px 10px}
.me .t{color:#9bc1e6}
pre,code{font:12.5px/1.35 ui-monospace,Menlo,monospace}
pre{background:#0f1a24;border-radius:6px;padding:5px 7px;margin:3px 0;white-space:pre-wrap}
code{background:#0f1a24;border-radius:4px;padding:0 3px}
i{color:#b8c4cf}
.kb{align-self:flex-start;width:86%;display:flex;flex-direction:column;gap:3px;margin-top:-3px}
.kb .row{display:flex;gap:3px}
.kb .b{flex:1;background:#24364a;border-radius:8px;padding:7px 4px;text-align:center;font-size:13.5px;
  font-weight:500;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.kb .b.url:after{content:" ↗";color:#9bc1e6}
.quote{border-left:3px solid #6ab3f3;padding-left:6px;margin-bottom:3px;color:#9bc1e6;font-size:13px}
.reply{flex:none;background:#17212b;padding:6px 6px 22px;display:grid;grid-template-columns:repeat(3,1fr);gap:5px}
.reply .b{background:#24364a;border-radius:7px;padding:9px 2px;text-align:center;font-size:14px}
.reply .b.w{grid-column:span 1}
.input{flex:none;background:#17212b;padding:8px 12px 26px;color:#6d7883;border-top:1px solid #0e1621}
"""


def bot(text: str, buttons: list[list[str]] | None = None, t: str = "18:42") -> str:
    out = f'<div class="msg bot">{text}<span class="t">{t}</span></div>'
    if buttons:
        rows = "".join(
            '<div class="row">' + "".join(
                f'<div class="b{" url" if b.startswith("~") else ""}">{html.escape(b.lstrip("~"))}</div>' for b in row
            ) + "</div>" for row in buttons
        )
        out += f'<div class="kb">{rows}</div>'
    return out


def me(text: str, quote: str = "", t: str = "18:41") -> str:
    q = f'<div class="quote">{quote}</div>' if quote else ""
    return f'<div class="msg me">{q}{html.escape(text)}<span class="t">{t} ✓✓</span></div>'


def page(messages: list[str], reply_kb: bool = True, title: str = "Agent Bridge", sub: str = "bot") -> str:
    kb = ""
    if reply_kb:
        kb = ('<div class="reply"><div class="b">🎛 Menu</div><div class="b">🖥 Local</div><div class="b">📸 Screen</div>'
              '<div class="b">📺 Remote</div><div class="b">📊 Status</div><div class="b" style="opacity:.0"></div></div>')
    return (
        f'<!doctype html><html><head><meta charset="utf-8"><style>{CSS}</style></head><body>'
        f'<div class="top"><span class="back">‹</span><div class="av">🤖</div><div><b>{title}</b><small>{sub}</small></div></div>'
        f'<div class="chat">{"".join(messages)}</div>'
        f'<div class="input">Task for Claude, or tap a button</div>{kb}</body></html>'
    )


SCREENS: dict[str, str] = {}

SCREENS["chat-menu"] = page([
    me("/menu"),
    bot("🎛 <b>Agent Bridge</b>\n📁 Project: <b>shop-app</b> · 🔄 1 running\n🛡 Tailscale: ✅ 100.101.12.7", [
        ["🤖 Agent", "💻 Mac"], ["📂 Files", "📺 Remote screen"],
        ["🖥 Local sessions", "📸 Screenshot"], ["📊 Status", "❔ Help"]]),
    me("💻 Mac  →  🖥 Screen & media"),
    bot("🖥 <b>Screen &amp; media</b>\n🔊 Volume: <b>45%</b>", [
        ["🔇", "🔉 −10", "🔊 +10"], ["0%", "25%", "50%", "75%", "100%"],
        ["🔅 Dimmer", "🔆 Brighter"], ["⏮", "⏯", "⏭"],
        ["📸 Screenshot", "🖼 Full-res"], ["🌐 Open URL…", "🗣 Say text…"], ["⬅️ Back", "🏠 Home"]]),
])

SCREENS["chat-task"] = page([
    me("add a dark mode toggle to the settings screen"),
    bot("🚀 Working on it in <b>shop-app</b> · 🟠 Claude · Auto…"),
    bot("📋 <b>[shop-app] Checklist</b>\n✅ Plan the change <i>(Claude)</i>\n✅ Add ThemeController <i>(Claude)</i>\n"
        "🔄 Toggle widget in settings_page.dart <i>(Cursor)</i>\n⬜ Run flutter analyze + tests\n⬜ Report"),
    bot("🔐 <b>[shop-app] Claude wants to run a command</b>\n<pre>flutter test test/theme_test.dart</pre>", [
        ["✅ Allow", "❌ Deny"], ["✅ Allow all (this task)", "⚡ Skip all permissions"], ["✍️ Deny + tell why"]]),
    bot("✅ Done <b>[shop-app]</b> · Opus 5.5 · 4m12s · 23 turns\nDark mode toggle added (settings_page.dart, "
        "theme_controller.dart). 18 tests pass.\n<i>Reply to continue in this session, /new for a fresh one.</i>"),
])

SCREENS["chat-local"] = page([
    bot("🖥 🟠 Claude · <b>api-server</b> (on the Mac)\n📝 migrate the orders table to UUID keys\n"
        "🔧 Read · src/db/schema.ts\n🔧 Edit · src/db/migrations/0042_uuid.ts\n🔧 Bash · npm run db:migrate", [
        ["🛑 Stop", "💬 Message"]]),
    bot("🖥 🟣 Cursor · <b>landing-page</b> (on the Mac)\n📝 make the hero responsive\n✏️ components/Hero.tsx\n"
        "🔧 Shell · npm run build", [["🛑 Stop", "💬 Message"]]),
    bot("🔐 🟠 Claude · <b>api-server</b> (on the Mac) wants to use <b>Bash</b>\n<pre>npm run db:migrate -- --env staging</pre>"
        "<i>You're away from the Mac, so I'm asking here.</i>", [["✅ Allow", "❌ Deny", "🖥 Ask on the Mac"]]),
    bot("✅ Done · 🟠 Claude · <b>api-server</b> (on the Mac) · 6m40s\nMigration 0042 applied on staging; 3 queries "
        "updated.\n\n💬 <i>Reply to this message within 10 min to give this session its next instruction.</i>",
        [["💬 Reply", "✅ Finish"]]),
    me("great, now run the integration tests", quote="✅ Done · 🟠 Claude · api-server", t="18:43"),
    bot("➡️ Sent to that session.", t="18:43"),
], reply_kb=False)

SCREENS["chat-model"] = page([
    me("/model"),
    bot("🧠 <b>Who should do the work?</b>\nNow: <b>🟠 Claude · Auto</b>\n\n🟠 <b>Claude</b>: plans, does complex work "
        "itself, hands small edits to Cursor and reviews them.\n🟣 <b>Cursor</b>: every task goes straight to Cursor "
        "with the model you pick.", [["● 🟠 Claude models", "🟣 Cursor models"], ["⬅️ Back"]]),
    bot("🟣 <b>Cursor models</b> · pick a family", [
        ["🕘 Codex 5.3 High"], ["⚡ Auto", "Composer (1)", "Claude (14)"], ["GPT (18)", "Codex (1)", "Grok (3)"],
        ["Gemini (8)", "DeepSeek (1)", "Kimi (2)"], ["🔄 Refresh list", "⬅️ Back"]]),
    bot("✅ Tasks now go to <b>🟣 Cursor · Codex 5.3 High</b>.\nPlain messages run in Cursor; /claude &lt;task&gt; "
        "still uses Claude.", [["🧠 Change", "🏠 Home"]]),
])

SCREENS["chat-files"] = page([
    me("/share build/app/outputs/flutter-apk/app-release.apk"),
    bot("🔗 <b>app-release.apk</b> (87.4 MB) · expires in 23h 59m\nhttp://macbook.tailnet-1234.ts.net:8765/f/Xq7…/app-release.apk\n"
        "<i>Opens on your phone while Tailscale is on. Downloads resume if interrupted.</i>",
        [["~⬇️ Download"], ["❌ Revoke"]]),
    me("/upload"),
    bot("📤 <b>Upload to your Mac</b> · valid 23h 59m\nhttp://macbook.tailnet-1234.ts.net:8765/up/k2P…\n"
        "Files of any size land in <code>~/Downloads/Telegram</code> and are given to your next task.",
        [["~📤 Open upload page"], ["❌ Revoke"]]),
    bot("📥 Received 2 file(s) via upload link:\n• <code>bug-recording.mov</code> (312.6 MB)\n• <code>crash.log</code> (48 KB)\n"
        "Saved in <code>~/Downloads/Telegram</code>; your next task message will include them."),
    bot("📺 <b>Live screen</b> · link valid 1h 0m\nhttp://macbook.tailnet-1234.ts.net:8765/remote/9fZ…\n"
        "Tap = click · long-press = right-click · ✋ Drag and ↕️ Scroll modes in the toolbar · pinch to zoom.",
        [["~📺 Open live screen"], ["🛑 End remote"]]),
])

# Used by the hero image only: the daily passkey and switching Mac accounts.
SCREENS["chat-secure"] = page([
    bot("🌅 New day: fresh sessions in every project, remote screen closed.\n🔒 Send your passkey to start.",
        t="05:00"),
    bot("🔓 Unlocked until 05:00. Send /help to see what I can do.", t="09:12"),
    me("/user", t="09:12"),
    bot("👤 <b>Mac accounts</b>: tap one to send it your tasks, projects, /sh, /git and files.\n"
        "✅ <b>work</b>: 🖥 on screen\n<b>personal</b>: 🟢 running", [["✅ work"], ["personal"]], t="09:12"),
    bot("👤 Now working as <b>personal</b>: tasks, projects, /sh, /git and files go to that account.",
        t="09:13"),
    me("/sh whoami", t="09:13"),
    bot("👤 <b>personal</b> · ✅ <code>whoami</code> (exit 0)\n<pre>personal</pre>", t="09:13"),
])
HERO_ONLY = {"chat-secure"}  # rendered for the hero, not saved as their own README images
