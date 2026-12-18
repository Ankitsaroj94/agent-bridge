# Changelog

## Unreleased

- Passkey lock: after `agent-bridge passkey set`, the bot asks for the passkey every day before it does
  anything. Only a salted scrypt hash is stored, the passkey message is deleted from the chat, and 5 wrong tries
  start a 15-minute cooldown. `/logout` locks it earlier.
- Daily reset at `LOCK_HOUR` (5 am): lock, fresh sessions in every project (running tasks finish first), live
  screen closed.

- Several macOS accounts on one bot: `/user` switches which account gets tasks, projects, shell, git and
  files. One account's bridge (the hub) reads Telegram and forwards updates over loopback to the others
  (nodes). Button taps and replies go back to the account that sent the message; screen commands go to the
  account on the screen. Set up with `agent-bridge users add <name>`; checked by `agent-bridge doctor`.
- Hooks find their account's bridge through `~/.agent-bridge/port`, so each account can use its own port.

## 1.0.0 (2026-12-15)

First public release.

- Claude Code tasks from Telegram, one session per project, live checklist and activity, approvals with
  Allow / Deny / Allow all / Skip all / Deny + why, approval modes (`ask` / `edits` / `yolo`).
- Engine picker: 🟠 Claude (delegates small edits to Cursor and reviews them) or 🟣 Cursor directly with any
  `cursor-agent` model (family → model → effort); the choice is remembered.
- Sessions you start on the Mac (Claude Code and Cursor) report via hooks: live cards per project, `/local`,
  🛑 Stop, 💬 Message, and when you're away, phone approvals and reply-to-continue.
- File links over Tailscale: resumable downloads, folders as zip, an upload page; files over 50 MB become links.
- Live remote screen in the phone browser: tap, type, scroll, drag, shortcuts, media keys, quality switch.
- Mac controls: screenshot, volume, brightness, media keys, apps, system info, processes, power, clipboard,
  webcam, notifications.
- `agent-bridge` CLI: `setup` wizard, `install` (launchd + signed binary), `hooks`, `doctor`, `logs`, start/stop.
