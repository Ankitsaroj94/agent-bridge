# Security policy

Agent Bridge lets a phone control a Mac, so security reports are taken seriously.

## Reporting a vulnerability

Please **don't open a public issue**. Email **ankitsaroj@ankitsaroj.in** with:
- what an attacker can do, and from where (Telegram, Tailscale peer, LAN, local user),
- steps to reproduce, and the affected version (`agent-bridge --version`).

You'll get an answer within a few days. A fix and a release follow as soon as possible, with credit to you if you want it.

## Security model (what's in scope)

- The bot only acts on messages from `ALLOWED_USER_ID`.
- With a passkey set (`PASSKEY_HASH`, a salted scrypt hash), the bot accepts nothing but the passkey after each
  daily reset (`LOCK_HOUR`) and after `/logout`. Passkey messages are deleted from the chat; 5 wrong tries start a
  15-minute cooldown. Notifications still arrive while locked, but every tap and reply needs the passkey first.
- The web server (`WEB_PORT`) only answers loopback and Tailscale peers (`100.64.0.0/10`, `fd7a:115c:a1e0::/48`),
  unless you set `WEB_ALLOW_LAN=1`. Every link needs a random token and expires.
- The hook endpoint (`/hook/*`) only answers loopback with the token in `~/.agent-bridge/hook_token`.
- Files that look like secrets (keys, `.env`, anything under a hidden folder) are never sent or shared, and
  shared folders can't be escaped (path traversal).
- `~/.agent-bridge/` (token, links, prefs) is chmod 600/700.

Out of scope: someone who already controls your Telegram account, your Tailscale tailnet or your Mac user
account. Anyone with that access can do what you can.
