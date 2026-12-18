# Architecture

One Python process (`agent_bridge.bot`) runs on the Mac under launchd. It owns three things:
the Telegram bot, the agent sessions, and a small web server.

```
                      ┌──────────────────────────── your Mac ─────────────────────────────┐
Phone ── Telegram ──► │ bot.py  (python-telegram-bot, long polling: no inbound port)       │
                      │  ├─ state.py       BridgeState: project, engine/model, approvals   │
                      │  ├─ session.py     one Claude Agent SDK session per project        │
                      │  │                  └─ MCP tools: update_checklist,                │
                      │  │                     delegate_to_cursor, send_file, share_link   │
                      │  ├─ cursor_runner  cursor-agent (delegated or 🟣 Cursor engine)    │
                      │  ├─ menus.py       tap-button menus, edited in place               │
                      │  └─ mac.py         osascript · pmset · psutil · screencapture      │
                      │                                                                    │
Phone browser ─────►  │ webserver.py (aiohttp :8765, same asyncio loop)                    │
 over Tailscale       │  ├─ /f /d   downloads (FileResponse: Range/resume; zip streamed)   │
                      │  ├─ /up     uploads (streamed multipart → ~/Downloads/Telegram)    │
                      │  ├─ /remote viewer · MJPEG stream (screen.py: ffmpeg avfoundation) │
                      │  │          · WebSocket input (input_events.py: Quartz CGEvent)    │
                      │  └─ /hook   loopback + token only ◄── hook_client.py               │
                      │                                         ▲                          │
                      │  local_sessions.py  ◄───────────────────┘                          │
                      │    cards, phone approvals, stop, reply-back                        │
                      └────────────────────────────────────────────────────────────────────┘
       Claude Code / Cursor sessions you start ── hooks (settings.json / hooks.json) ──┘
```

## Several Mac accounts

Telegram allows one reader per bot, so with more than one macOS account the **hub** (one account's bridge)
polls Telegram and the **nodes** (the other accounts' bridges, each on its own port) never do.

```
Telegram ──poll──► hub  (account A, :8765)
                    └─ relay.Router, before every handler:
                         /user, its buttons ............... hub
                         button tap / reply to a message .. the instance that sent that message
                         /screen /remote /vol /lock /mac .. the instance of the user on the screen
                         everything else .................. the active account (/user)
                    ── POST 127.0.0.1:8766/relay (X-Relay-Token) ──► node (account B, :8766)
                                                                      update_queue → same handlers
                                                                      replies with the same bot token
```

Each instance remembers the ids of the messages it sent (`relay.OwnedBot`, `~/.agent-bridge/sent_ids.json`),
so the hub can ask the nodes (`GET /relay/owns`) who sent a message that was tapped or replied to. The relay
endpoints accept only loopback with the shared `RELAY_TOKEN`, because all accounts share loopback.

## Modules

| Module | Role |
|---|---|
| `bot.py` | Telegram handlers, commands, startup/shutdown, wiring |
| `cli.py` | `agent-bridge` command (setup, install, hooks, doctor, …) |
| `state.py` | Bot-wide state; remembers engine/model in `~/.agent-bridge/prefs.json` |
| `session.py` | Claude Agent SDK client per project, queue, approvals (`can_use_tool`), checklist |
| `router.py` | Cheap classifier: chat (Haiku) or work (Opus) in Auto mode |
| `cursor_runner.py` | Runs `cursor-agent -p --output-format stream-json`; model catalog (family → model → variant) |
| `menus.py` | Menu screens and callbacks; Mac browser; share/upload/remote helpers |
| `mac.py` | Mac controls |
| `webserver.py` | aiohttp app: links, uploads, remote screen, hook endpoint; IP allow-list middleware |
| `shares.py` | Token registry (persisted for file/dir/upload, memory-only for remote) |
| `screen.py` | One shared ffmpeg MJPEG capture for all viewers; screencapture fallback; wake display |
| `input_events.py` | Mouse/keyboard/media keys via Quartz; permission checks |
| `lock.py` | Passkey hash/check, lock state (`lock.json`) and the daily reset time; the gate runs before every handler |
| `relay.py` | Several Mac accounts: message-id ownership, hub → node routing and forwarding |
| `local_sessions.py` | Hook events → per-session cards, phone approvals, stop, queued messages, reply-back |
| `hook_client.py` | Tiny stdlib script run by the hooks; fails open |
| `hooks_setup.py` | Merges/removes hook entries in `~/.claude/settings.json` and `~/.cursor/hooks.json` |
| `service.py` | launchd LaunchAgent + the signed `AgentBridge` binary |
| `setup_wizard.py` / `doctor.py` | First-run configuration and diagnostics |

## Design notes

- **Why a signed copy of Python?** macOS ties privacy permissions to a code identity. A launchd job's
  "responsible" process is its first program, so permissions granted to `python3` or `caffeinate` didn't
  apply, and mise/pyenv Pythons are linker-signed without an identifier, so Accessibility didn't stick.
  `.venv/bin/AgentBridge` is a deterministic, ad-hoc-signed copy with its own identifier (`SIGN_ID`).
- **Why Tailscale and not a tunnel?** Links and the live screen go straight from the Mac to your phone,
  encrypted, with no public URL. The middleware rejects any client that isn't a Tailscale peer or loopback.
- **Hooks never block you by accident.** `hook_client.py` exits 0 with no output (Cursor: `{}`) if anything
  fails, so Claude Code / Cursor run exactly as without the bridge. Only `PermissionRequest`, `Stop` and
  Cursor's `beforeShellExecution`/`stop` may be held, and only while you're away from the Mac.
- **No echo.** Sessions started by the bot set `AGENT_BRIDGE_SESSION=1`, which the hooks ignore.
