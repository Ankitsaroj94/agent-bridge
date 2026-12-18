# Using Agent Bridge

Everything here works from the Telegram chat with your bot. Commands are listed in the
[README](../README.md#bot-commands); this page explains how the pieces behave.

## Tasks

- **Pick a project** with `/projects` (git repos under `PROJECTS_ROOT`), `/use shop` (fuzzy), `/use ~/any/folder`,
  or `/browse` → *✅ Work in this folder*.
- **Send a task** as a normal message. The bot answers 🚀 *Working on it…*, then shows:
  - 📋 a **checklist** (Claude keeps it current: plan → implement → verify → report),
  - ⚙️ an **activity** card (each tool call),
  - 🔐 **approval prompts** when needed,
  - ✅ a **final report** with model, time and turns.
- **Follow-ups** go to the same session. `/new` starts fresh. `/stop` interrupts the task and clears the queue.
- **Several projects at once:** each project has its own session and queue, so you can switch with `/use` and keep going.
- **Attach files:** send a photo, screenshot, PDF or voice note. It's saved to `~/Downloads/Telegram` and
  attached to your next task ("fix the layout in this screenshot"). Add a caption to start a task right away.

### Claude or Cursor (`/model`)
| Engine | What happens to a task |
|---|---|
| 🟠 **Claude** (default) | Claude Code plans, does complex work itself, hands small, well-defined edits to Cursor (`delegate_to_cursor`), reviews Cursor's diff and runs the tests. |
| 🟣 **Cursor** | The task goes straight to `cursor-agent` with the model you picked (family → model → effort/speed, from your account's live model list). Follow-ups continue the same Cursor chat. |

`/claude <task>` always uses Claude. `/cursor <task>` asks Claude to have Cursor implement it.
Shortcuts: `/model claude`, `/model cursor`, `/model cursor gpt-5.3-codex`. Your choice survives restarts.

### Approvals (`/mode`)
| Mode | Behaviour |
|---|---|
| `ask` 🔐 | Every tool call asks: ✅ Allow · ❌ Deny · ✅ Allow all (this task) · ⚡ Skip all · ✍️ Deny + tell why |
| `edits` ✏️ | File edits are auto-approved; commands and the rest still ask |
| `yolo` ⚡ | Nothing asks (`/yolo off` to undo) |

Cursor's CLI can't ask before each action, so with the 🟣 Cursor engine in `ask` mode you confirm each
task once (✅ Run · 📋 Plan only · ❌ Cancel).

## Sessions you start on the Mac (`/local`)
After `agent-bridge hooks install`, every Claude Code and Cursor session on the Mac reports here:

- a **live card per task**, labelled with tool and project (`🖥 🟠 Claude · api-server`): prompt, tools, file edits;
- **✅ Done** with the final answer, and **⏳ waiting for you** when it needs input;
- `/local` lists all of them by project, with buttons:
  - **🛑 Stop**: the session's next tool call is refused with "stop now", so it wraps up;
  - **💬 Message**: queued, then handed to the session as its next instruction when the current step finishes.

**When you're away** (no keyboard or mouse input for 3 minutes):
- permission requests come to Telegram: ✅ Allow · ❌ Deny · 🖥 Ask on the Mac. Touch the Mac and the normal
  dialog takes over;
- a finished task waits up to 10 minutes: **reply to its Done message** (or tap 💬 Reply) and your text becomes
  its next instruction, in the same session.

Limits: already-open sessions report after you restart them. The `cursor-agent` CLI in `-p` mode only fires
tool/shell hooks, so you see activity but no final answer. The Cursor app reports everything.
Remove the hooks with `agent-bridge hooks remove`.

## Files
| | |
|---|---|
| `/share <path>` | Link for a file (any size, resumable) or a folder (browsable, "download as .zip"). Paths are relative to the project, or absolute or `~/…`. |
| `/browse` → tap a file | 📲 Send via Telegram (≤ 50 MB) · 🔗 Share link · 🤖 Give to Claude |
| `/upload` | Upload page for files of any size, phone → `~/Downloads/Telegram`. The bot tells you when they arrive and attaches them to your next task. |
| `/links` | Every active link with ❌ Revoke |

Links need Tailscale on the phone. They expire after `SHARE_TTL_H` hours (default 24).
Claude can create links too: ask "send me the release APK" and it uses `share_link` for anything over 50 MB.

## Live screen (`/remote`)
Opens in the phone's browser.

| Gesture / button | Action |
|---|---|
| tap · double-tap · long-press | click · double-click · right-click |
| pinch | zoom (taps stay accurate) |
| ✋ Drag / ↕️ Scroll modes | one-finger drag becomes mouse drag / scrolling |
| ⌨️ | type text (Send, or Send ⏎) |
| ⌘ ⌥ ⌃ ⇧ then a key | shortcuts, e.g. ⌘ then type `w` |
| ⌘⇥ ⌘␣ ⌘C ⌘V ⌘Z, arrows, esc, ⏎, ⌫ | one-tap keys |
| ⏯ 🔉 🔊 | media keys |
| Low / Medium / High | stream quality |
| End | ends every remote session |

The display is woken when you connect and kept awake while you watch. On the lock screen, macOS ignores
synthetic typing in the password field, so unlock it yourself first.

## Mac control (`/mac`)
- 🖥 **Screen & media**: volume (−/+, presets, mute), brightness, ⏮ ⏯ ⏭, screenshot (photo or full-res), open URL, say text aloud
- 📊 **System**: battery, CPU, RAM, disk, Wi-Fi, LAN and Tailscale IPs, uptime, front app; top processes by CPU or RAM (tap to end one)
- ⚡ **Power**: lock, display off/wake, keep-awake, sleep / restart / shut down (each asks to confirm)
- 📋 **Clipboard & camera**: read or set the clipboard, webcam photo, notification on the Mac
- 🧩 **Apps**: running apps → bring to front or quit; open any app by name

## Two (or more) Mac accounts (`/user`)
If the Mac has several macOS accounts, one Telegram bot can work in any of them. Send **`/user`** and tap an
account: from then on tasks, `/projects`, `/use`, `/sh`, `/git`, `/local`, `/status` and the files you send go
to that account. Replies from each account start with `👤 name ·`, so you always see which one answered.

- **Buttons and replies go back to their sender.** An approval or a "Done" card from one account still works
  after you switch to the other.
- **The screen belongs to whoever is on it.** `/screen`, `/remote`, `/vol`, `/lock` and `/mac` always use the
  account that is on the Mac's screen. macOS needs that account's password to switch the screen, so the bot
  doesn't do it.
- **Both accounts must be logged in.** Use fast user switching (the menu-bar user menu or the login window):
  an account that is logged in keeps running in the background. After a restart, log in to each account once.
- An account that isn't on the screen counts as "away", so its own Claude Code / Cursor sessions send their
  permission requests to your phone.

### Setting it up
One account is the **hub** (it reads Telegram); each other account runs a **node** on its own port.

1. In the hub's account (the one already set up):
   ```bash
   uv run agent-bridge users add as-personal      # picks the next free port, e.g. 8766
   ```
   It prints the commands for the other account. The setup line holds your bot token, so don't share it.
2. Log in to the other account, clone Agent Bridge there, `uv sync`, run the printed
   `agent-bridge setup --node …` line, then `uv run agent-bridge install`. Log in to Claude Code there once
   (`claude`), and run `agent-bridge hooks install` if you want its local sessions reported too.
   Grant the macOS permissions to that account's own `.venv/bin/AgentBridge`.
3. Switch back. In Telegram: `/user` → tap the account.

`agent-bridge users` lists the accounts and whether each one is running; `agent-bridge users remove <name>`
removes one; `agent-bridge doctor` checks the ports and the shared token.

## Passkey and the daily reset
Set a passkey on the Mac (it's never sent anywhere and only its hash is saved):
```bash
uv run agent-bridge passkey set            # asks twice, case-sensitive; restarts the bridge
uv run agent-bridge passkey set --hour 6   # also move the daily reset to 6 am
uv run agent-bridge passkey off            # remove the lock
```

- **Every day at 5 am** (`LOCK_HOUR`) the bot locks, every project gets a fresh Claude/Cursor session (like
  `/new` everywhere), the live screen closes and waiting attachments are dropped. A task still running then
  finishes first and gets its fresh session when it's done. If the Mac was asleep at 5 am, this happens when it wakes.
- **Locked**, the bot answers everything with "🔒 Locked: send your passkey to start." Send the passkey as a
  plain message: the bot deletes it from the chat and unlocks until the next reset. `/logout` locks it earlier.
- Notifications still arrive while locked (a task finished, a session on the Mac needs approval), but tapping
  a button or replying asks for the passkey first.
- After 5 wrong tries, unlocking pauses for 15 minutes. Restarting the bridge doesn't lock or unlock it.
- With several Mac accounts, set the passkey in the hub's account: it checks every message before passing it on.
  Each account still makes its sessions fresh at the reset hour.
