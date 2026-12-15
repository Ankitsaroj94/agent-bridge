# Walk-throughs

Real-life ways to use Agent Bridge. `›` is you, `🤖` is the bot.

---

## 1. Fix a bug from the sofa

```
› /use shop-app
🤖 📁 Project: shop-app
   Send me a task.
› the login button does nothing on Android 15, find out why and fix it
🤖 🚀 Working on it in shop-app · 🟠 Claude · Auto…
🤖 📋 [shop-app] Checklist
   ✅ Reproduce: read login_page.dart + auth_service.dart (Claude)
   ✅ Root cause: onPressed captured a disposed controller (Claude)
   🔄 Fix and add a widget test (Cursor)
   ⬜ flutter analyze + flutter test
🤖 🔐 [shop-app] Claude wants to run a command
   flutter test test/login_test.dart
   [✅ Allow] [❌ Deny] [✅ Allow all (this task)] …
› (tap ✅ Allow all)
🤖 ✅ Done [shop-app] · Opus 5.5 · 6m02s
   Fixed: login_page.dart rebuilt the controller… 1 file changed, 1 test added, 42 tests pass.
› also bump the build number
🤖 (same session continues)
```

## 2. Grab a 90 MB release build

```
› build the release APK and send it to me
🤖 … ✅ Done
🤖 🔗 app-release.apk (87.4 MB) · expires in 23h 59m
   http://macbook.tailnet-1234.ts.net:8765/f/…/app-release.apk
   [⬇️ Download] [❌ Revoke]
```
Claude used `share_link` because Telegram bots can only send up to 50 MB. The download runs over Tailscale,
straight from the Mac, and resumes if your connection drops. `/share build/outputs` shares the whole folder
(browsable, or as a .zip).

## 3. Send a big screen recording to the Mac

```
› /upload
🤖 📤 Upload to your Mac · valid 23h 59m   [📤 Open upload page]
   (pick bug-recording.mov, 312 MB, in the phone browser)
🤖 📥 Received 1 file(s) via upload link: bug-recording.mov (312.6 MB)
› the checkout screen glitches in this video, fix it
🤖 🚀 Working on it… (the video's path is attached to the task)
```

## 4. Four sessions, four projects, you're at lunch

You started Claude Code in `api-server` and `mobile`, and Cursor in `landing-page` and `admin` before leaving.

```
🤖 🖥 🟠 Claude · api-server (on the Mac)        [🛑 Stop] [💬 Message]
   📝 migrate the orders table to UUID keys
   🔧 Edit · src/db/migrations/0042_uuid.ts
🤖 🔐 🟠 Claude · api-server (on the Mac) wants to use Bash
   npm run db:migrate -- --env staging
   You're away from the Mac, so I'm asking here.
   [✅ Allow] [❌ Deny] [🖥 Ask on the Mac]
› (tap ✅ Allow)
🤖 ✅ Done · 🟠 Claude · api-server (on the Mac) · 6m40s
   Migration 0042 applied on staging.
   💬 Reply to this message within 10 min to give this session its next instruction.
› (reply) great, now run the integration tests
🤖 ➡️ Sent to that session.
› /local
🤖 🖥 Local sessions on the Mac
   📁 api-server   🔄 🟠 Claude · running · just now
   📁 mobile       💤 🟠 Claude · idle · 12m ago
   📁 landing-page 🔄 🟣 Cursor · running · 1m ago
   📁 admin        ⏳ 🟣 Cursor · waiting · 3m ago
```

## 5. Use a specific Cursor model for quick edits

```
› /model
🤖 🧠 Who should do the work?  [🟠 Claude models] [🟣 Cursor models]
› (🟣 Cursor models → Codex (1) → High)
🤖 ✅ Tasks now go to 🟣 Cursor · Codex 5.3 High.
› rename UserDto to AccountDto everywhere
🤖 🟣 [api-server] Cursor · Codex 5.3 High
   Shell · rg -l UserDto
   ✏️ src/dto/account.ts …
🤖 ✅ Done [api-server] · Cursor · 0m48s
   src/dto/account.ts | 12 ++--  (7 files changed)
› /model claude        ← back to Claude for the hard stuff
```

## 6. A dialog is stuck on the Mac's screen

```
› 📺 Remote → 📺 Open live screen
   (the browser shows the Mac; tap "Allow" in the dialog, type a password with ⌨️, ⌘Q the app)
› /remote off
🤖 🛑 Ended 1 remote session(s).
```

## 7. Quick Mac chores

```
› /vol 30             🤖 🔊 Volume 30%
› /clip               🤖 📋 Clipboard (52 chars) …
› /clip ssh-ed25519 AAAA…   🤖 📋 Copied 98 chars to the Mac clipboard.
› /sys                🤖 📊 System: 🔋 81% charging · 🧠 CPU 12% · 💾 RAM 14.1 / 32 GB …
› /lock               🤖 🔒 Locked
```
