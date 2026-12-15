# Contributing

Thanks for helping! Bug reports, ideas and pull requests are all welcome.

## Dev setup

```bash
git clone https://github.com/Ankitsaroj94/agent-bridge.git && cd agent-bridge
uv sync                      # Python 3.13 + dependencies (incl. dev: pytest, ruff)
uv run pytest                # tests (macOS: they import Quartz)
uv run ruff check src tests  # lint
uv run agent-bridge run      # run the bot in the foreground with your ~/.agent-bridge/.env
```

Stop the background service first (`agent-bridge stop`): Telegram allows only one reader per bot token.

## Guidelines

- **Keep it safe by default.** Anything that lets the phone reach the Mac must be gated: allowed user only,
  Tailscale/loopback only, tokens that expire, `is_secret()` for files. Hooks must fail open.
- **Small PRs** with a clear description and, for behaviour changes, a test (`tests/`). Network, Telegram
  and macOS calls are faked in tests. See `tests/test_local_sessions.py` for the pattern.
- **Telegram limits:** callback data ≤ 64 bytes, messages ≤ 4096 chars, HTML parse mode (escape with `esc()`).
- **User-facing text:** short, plain, with the emoji style the bot already uses.
- Screenshots: `uv run python docs/screenshots/make_screenshots.py` (needs Google Chrome). Never commit real
  screens, paths or tokens.

## Reporting bugs

Open an issue with the output of `agent-bridge doctor`, the relevant part of `agent-bridge logs`
(**remove tokens, ids and paths**), your macOS version, and what you expected.

By contributing you agree that your contribution is licensed under the project's [MIT License](LICENSE).
