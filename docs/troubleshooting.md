# Troubleshooting

Always start with:

```bash
uv run agent-bridge doctor      # checks tools, config, Telegram, Tailscale, service, permissions, hooks
uv run agent-bridge logs -f     # live log
```

### The bot doesn't answer
- `agent-bridge status`. If it isn't running: `agent-bridge restart`, then read `agent-bridge logs`.
- Only `ALLOWED_USER_ID` gets answers. If it's empty, the bot replies with your id: add it with `agent-bridge setup`.
- `Conflict: terminated by other getUpdates request`: the same token is running twice (another Mac, or
  `agent-bridge run` plus the service). Stop one of them.

### macOS permissions don't stick / `/perm` shows ❌
- Grant them to **`.venv/bin/AgentBridge`**, not to Python or Terminal. In the file picker press ⌘⇧G and paste
  the path that `/perm` shows.
- **Screen Recording** only applies to processes started after you grant it: `agent-bridge restart`.
- After upgrading Python (e.g. via mise), `agent-bridge install` rebuilds the binary and says so. Grant the
  permissions again.
- Remove stale entries (old `python3.x`, `AgentBridge`) from the lists and add them again if a switch is on but doesn't work.

### The live screen is black or slow
- Screen Recording missing → see above.
- The display was asleep: it's woken automatically when you connect. If the Mac is locked you'll see the lock screen.
- Without `ffmpeg` the viewer falls back to about 2 fps screenshots: `brew install ffmpeg`.
- Pick **Low** quality on slow mobile data.

### Links don't open on the phone
- Tailscale must be **on** on the phone and signed in to the same account as the Mac. Run `agent-bridge doctor`.
- The bot uses the Mac's MagicDNS name. If MagicDNS is off in your tailnet, set `PUBLIC_HOST` to the Mac's `100.x` IP.
- `403 Forbidden` means you're not coming through Tailscale. `410 Gone` means the link expired or was revoked.
- Telegram's in-app browser can be awkward for downloads: open the link in Safari or Chrome.

### Taps or typing in the live screen do nothing
- Accessibility missing for `AgentBridge` (the viewer shows a warning banner).
- The lock screen password field ignores synthetic typing (a macOS restriction).

### Local sessions don't show up in `/local`
- `agent-bridge hooks status` → `agent-bridge hooks install`.
- Restart sessions that were already open: Claude Code reads hooks at startup.
- The bot must be running: hooks fail open silently when it isn't.
- `cursor-agent -p` only reports tool and shell activity (no prompt or answer). This is a Cursor CLI limitation.

### The Mac sleeps and the bot goes offline
- On power, the service keeps the Mac awake (`caffeinate -is`). On battery, or with the lid closed, macOS may
  still sleep. The bot comes back when the Mac wakes.
- ⚡ Power → ☕ Keep awake keeps the display on too.

### Claude says it's not logged in
Run `claude` once in a terminal and log in. The bot uses your normal Claude Code login, settings and MCP servers.
