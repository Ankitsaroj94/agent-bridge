**What this changes**

**How it was tested** (`uv run pytest`, manual steps on a Mac…)

- [ ] `uv run ruff check src tests` is clean
- [ ] Tests added/updated for behaviour changes
- [ ] No tokens, user ids, personal paths or real screenshots in the diff
- [ ] Anything that lets the phone reach the Mac stays gated (allowed user, Tailscale/loopback, expiring tokens)
