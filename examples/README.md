# Examples

| File | What it is |
|---|---|
| [walkthroughs.md](walkthroughs.md) | Real-life chats: fix a bug from your phone, grab a 90 MB build, upload a video, steer four sessions while away, pick a Cursor model, use the live screen |
| [env.minimal](env.minimal) | The smallest working `~/.agent-bridge/.env` |
| [../.env.example](../.env.example) | Every setting, documented |
| [scripted-install.sh](scripted-install.sh) | Install on a new Mac with no prompts (dotfiles friendly) |
| [claude-settings.hooks.json](claude-settings.hooks.json) | The hooks `agent-bridge hooks install` adds to `~/.claude/settings.json` |
| [cursor-hooks.json](cursor-hooks.json) | The hooks it adds to `~/.cursor/hooks.json` |
| [io.github.agent-bridge.plist](io.github.agent-bridge.plist) | The LaunchAgent `agent-bridge install` writes |

You never need to copy the JSON or plist by hand: the `agent-bridge` command writes them, merges them with
your existing hooks, and backs up the files first. They're here so you can see exactly what changes.
