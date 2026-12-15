# Changelog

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
