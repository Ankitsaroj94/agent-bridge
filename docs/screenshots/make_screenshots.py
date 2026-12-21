"""Regenerates docs/images/*.png with headless Chrome.

    uv run python docs/screenshots/make_screenshots.py           # everything
    uv run python docs/screenshots/make_screenshots.py --hero    # only docs/images/hero.png

- Telegram screens: mockups rendered from the bot's real message text (docs/screenshots/chat.py).
- Web pages (folder share, upload, remote screen): the real pages served by the real web server,
  with demo data: a demo folder of placeholder files and a drawn "desktop" as the screen frame
  (never your real screen or files).
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "images"
sys.path.insert(0, str(HERE))
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
PORT = 18765


def shot(url: str, out: Path, w: int = 430, h: int = 932, scale: float = 2, wait_ms: int = 2500,
         real_time: bool = False) -> None:
    wait = f"--timeout={wait_ms}" if real_time else f"--virtual-time-budget={wait_ms}"
    with tempfile.TemporaryDirectory() as profile:
        subprocess.run(
            [CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
             f"--user-data-dir={profile}", f"--force-device-scale-factor={scale}", f"--window-size={w},{h}",
             wait, f"--screenshot={out}", url],
            capture_output=True, check=True, timeout=90,
        )
    print("  ", out.name)


def phone_shot(url: str, out: Path, tmp: Path) -> None:
    """Headless Chrome won't go below ~500px wide: render the page in a centred 430px iframe
    on the page's own background colour, so it looks like a phone-width page."""
    host = tmp / f"host-{out.stem}.html"
    host.write_text(f'<!doctype html><body style="margin:0;background:#0f1115"><iframe src="{url}" '
                    'style="border:0;width:430px;height:932px;display:block;margin:0 auto"></iframe></body>')
    shot(host.as_uri(), out, 500, 932, 2)


DESKTOP = """<!doctype html><html><head><meta charset="utf-8"><style>
*{margin:0;box-sizing:border-box}body{width:1728px;height:1117px;font:14px -apple-system,system-ui;overflow:hidden;
background:linear-gradient(135deg,#1e3a5f,#3b1d5e 55%,#7c2d4f)}
.bar{height:30px;background:rgba(20,20,30,.55);color:#eee;display:flex;gap:22px;align-items:center;padding:0 18px;font-weight:600}
.win{position:absolute;border-radius:12px;overflow:hidden;box-shadow:0 20px 60px rgba(0,0,0,.5);background:#1e1e1e}
.tb{height:34px;background:#2d2d2d;display:flex;align-items:center;gap:8px;padding:0 12px;color:#aaa}
.d{width:12px;height:12px;border-radius:50%}.code{padding:16px 20px;font:15px/1.6 Menlo,monospace;color:#d4d4d4;white-space:pre}
.k{color:#c586c0}.s{color:#ce9178}.f{color:#dcdcaa}.c{color:#6a9955}.n{color:#4fc1ff}
.term{background:#0c0c0c}.term .code{color:#9fef00}
.dock{position:absolute;bottom:10px;left:50%;transform:translateX(-50%);display:flex;gap:12px;padding:10px 16px;
background:rgba(255,255,255,.18);border-radius:20px}.dock i{width:56px;height:56px;border-radius:14px;display:block}
</style></head><body><div class="bar"><span></span><span>Code</span><span>File</span><span>Edit</span><span>View</span></div>
<div class="win" style="left:60px;top:70px;width:1050px;height:760px"><div class="tb"><i class="d" style="background:#ff5f57"></i>
<i class="d" style="background:#febc2e"></i><i class="d" style="background:#28c840"></i>&nbsp; settings_page.dart — shop-app</div>
<div class="code"><span class="k">class</span> <span class="f">SettingsPage</span> <span class="k">extends</span> StatelessWidget {
  <span class="k">@override</span>
  Widget <span class="f">build</span>(BuildContext context) {
    <span class="k">final</span> theme = context.<span class="f">watch</span>&lt;ThemeController&gt;();
    <span class="k">return</span> <span class="f">ListView</span>(children: [
      <span class="f">SwitchListTile</span>(
        title: <span class="k">const</span> <span class="f">Text</span>(<span class="s">'Dark mode'</span>),
        value: theme.isDark,
        onChanged: theme.<span class="f">setDark</span>,  <span class="c">// added from Telegram</span>
      ),
      <span class="f">ListTile</span>(title: <span class="f">Text</span>(<span class="s">'Version <span class="n">2.4.0</span>'</span>)),
    ]);
  }
}</div></div>
<div class="win term" style="left:820px;top:520px;width:850px;height:420px"><div class="tb"><i class="d" style="background:#ff5f57"></i>
<i class="d" style="background:#febc2e"></i><i class="d" style="background:#28c840"></i>&nbsp; zsh</div>
<div class="code">$ flutter test
00:04 +18: All tests passed!
$ flutter build apk --release
✓ Built build/app/outputs/flutter-apk/app-release.apk (87.4MB)
$ █</div></div>
<div class="dock"><i style="background:#3b82f6"></i><i style="background:#22c55e"></i><i style="background:#f97316"></i>
<i style="background:#a855f7"></i><i style="background:#64748b"></i></div></body></html>"""

HERO = """<!doctype html><html><head><meta charset="utf-8"><style>
*{margin:0;box-sizing:border-box}
body{width:1600px;height:900px;overflow:hidden;font-family:-apple-system,"SF Pro Display",system-ui,sans-serif;color:#f3f6fb;
  background:#080c16;position:relative}
.glow{position:absolute;border-radius:50%;filter:blur(90px);opacity:.55}
.g1{width:620px;height:620px;left:930px;top:90px;background:#c2410c;opacity:.28}
.g2{width:560px;height:560px;left:1130px;top:330px;background:#6d28d9;opacity:.32}
.g3{width:700px;height:500px;left:-200px;top:-180px;background:#1d4ed8;opacity:.22}
.grid{position:absolute;inset:0;background-image:linear-gradient(rgba(255,255,255,.035) 1px,transparent 1px),
  linear-gradient(90deg,rgba(255,255,255,.035) 1px,transparent 1px);background-size:48px 48px;
  mask-image:radial-gradient(ellipse at 30% 40%,#000 30%,transparent 75%)}
.left{position:absolute;left:96px;top:0;bottom:0;width:700px;display:flex;flex-direction:column;justify-content:center}
.badge{align-self:flex-start;font-size:15px;font-weight:600;color:#c7d2fe;background:rgba(99,102,241,.14);
  border:1px solid rgba(129,140,248,.35);border-radius:999px;padding:7px 15px;letter-spacing:.2px}
h1{font-size:92px;line-height:1;font-weight:800;letter-spacing:-3px;margin:26px 0 22px;
  background:linear-gradient(100deg,#fff 30%,#fdba74 70%,#c4b5fd);-webkit-background-clip:text;color:transparent}
.tag{font-size:29px;line-height:1.35;color:#c3cede;font-weight:500;max-width:640px}
.tag b{color:#fff;font-weight:700}
.feats{display:grid;grid-template-columns:1fr 1fr;gap:12px 14px;margin-top:40px;max-width:650px}
.f{display:flex;align-items:center;gap:12px;font-size:18px;font-weight:600;color:#e7edf6;background:rgba(255,255,255,.045);
  border:1px solid rgba(255,255,255,.08);border-radius:14px;padding:13px 16px}
.f span{font-size:21px;width:26px;text-align:center}
.foot{margin-top:34px;font-size:16px;color:#8391a7;display:flex;gap:18px}
.foot b{color:#aab6c8;font-weight:600}
.phone{position:absolute;width:330px;border-radius:56px;padding:11px;background:#05070b;
  box-shadow:0 0 0 2px #2b3140,0 0 0 9px #11151d,0 0 0 10px #343b4b,0 50px 120px rgba(0,0,0,.65)}
.phone img{display:block;width:100%;border-radius:45px}
.phone:after{content:"";position:absolute;top:17px;left:50%;width:92px;height:22px;margin-left:-46px;
  border-radius:14px;background:#000}
.back{left:925px;top:118px;transform:rotate(-7deg);filter:brightness(.82) saturate(.9)}
.front{left:1180px;top:62px;transform:rotate(3deg)}
</style></head><body>
<div class="glow g3"></div><div class="glow g1"></div><div class="glow g2"></div><div class="grid"></div>
<div class="left">
  <div class="badge">Open source · runs on your Mac · no cloud</div>
  <h1>Agent Bridge</h1>
  <div class="tag">Run <b>Claude Code</b> and <b>Cursor</b> on your Mac from <b>Telegram</b>. Approve, watch and steer them from your phone.</div>
  <div class="feats">
    <div class="f"><span>🔐</span>Approvals from your phone</div>
    <div class="f"><span>🖥</span>Your Mac sessions, live</div>
    <div class="f"><span>📂</span>Files of any size</div>
    <div class="f"><span>📺</span>Live remote screen</div>
    <div class="f"><span>🔑</span>Daily passkey lock</div>
    <div class="f"><span>👥</span>Every Mac account, one bot</div>
  </div>
  <div class="foot"><span><b>macOS 14+</b></span><span>·</span><span>Telegram ⇄ Mac over Tailscale</span><span>·</span><span>MIT</span></div>
</div>
<div class="phone back"><img src="BACK"></div>
<div class="phone front"><img src="FRONT"></div>
</body></html>"""


async def web_shots(tmp: Path) -> None:
    from agent_bridge.config import Settings
    from agent_bridge.screen import ScreenStreamer
    from agent_bridge.shares import ShareRegistry
    from agent_bridge.webserver import WebServer

    # demo "screen": a drawn desktop, published as the live frame
    desk_html = tmp / "desktop.html"
    desk_html.write_text(DESKTOP)
    desk_png = tmp / "desktop.png"
    shot(desk_html.as_uri(), desk_png, 1728, 1117, 1, 1000)
    desk_jpg = tmp / "desktop.jpg"
    subprocess.run(["sips", "-s", "format", "jpeg", "--resampleWidth", "1280", str(desk_png), "--out", str(desk_jpg)],  # noqa: ASYNC221
                   capture_output=True, check=True)
    frame = desk_jpg.read_bytes()

    class DemoStreamer(ScreenStreamer):
        async def _run(self) -> None:
            while True:
                await self._publish(frame)
                await asyncio.sleep(0.4)

        async def join(self) -> None:  # no display wake-up for the demo
            self.viewers += 1
            self._ensure_running()

    # demo folder (placeholder files with realistic sizes)
    demo = tmp / "release-2.4.0"
    (demo / "screenshots").mkdir(parents=True)
    for name, size in [("app-release.apk", 91_600_000), ("app-release.aab", 48_200_000), ("CHANGELOG.md", 4_100),
                       ("mapping.txt", 12_800_000), ("screenshots/home.png", 310_000)]:
        with (demo / name).open("wb") as fh:
            fh.truncate(size)

    async def no_events(*_a, **_k) -> None:
        return None

    s = Settings(bot_token="x", allowed_user_id=1, projects_root=tmp, default_project=None, claude_model=None,
                 cursor_model=None, cursor_bin="cursor-agent", cursor_timeout_s=1, approval_timeout_s=1,
                 web_port=PORT, public_host="127.0.0.1")
    shares = ShareRegistry(None)
    srv = WebServer(s, shares, DemoStreamer(8), no_events)
    await srv.start()
    try:
        base = f"http://127.0.0.1:{PORT}"
        d = shares.create("dir", demo, 86400)
        up = shares.create("upload", "/Users/you/Downloads/Telegram", 86400)  # display only, nothing uploaded
        rm = shares.create("remote", "screen", 3600)
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, phone_shot, f"{base}/d/{d.token}", OUT / "web-folder.png", tmp)
        await loop.run_in_executor(None, phone_shot, f"{base}/up/{up.token}", OUT / "web-upload.png", tmp)
        await loop.run_in_executor(None, lambda: shot(f"{base}/remote/{rm.token}", OUT / "web-remote.png",
                                                      1000, 760, 1.5, 5000, real_time=True))
    finally:
        await srv.stop()


def make_hero(tmp: Path) -> None:
    """Two phones (full-resolution mockups) beside the title, rendered at 2x and scaled to 1600x900."""
    from chat import SCREENS

    pngs = {}
    for name in ("chat-task", "chat-secure"):
        html_file = tmp / f"hero-{name}.html"
        html_file.write_text(SCREENS[name])
        pngs[name] = tmp / f"hero-{name}.png"
        shot(html_file.as_uri(), pngs[name])
    hero = tmp / "hero.html"
    hero.write_text(HERO.replace("FRONT", pngs["chat-task"].as_uri()).replace("BACK", pngs["chat-secure"].as_uri()))
    shot(hero.as_uri(), OUT / "hero.png", 1600, 900, 2, 1500)
    subprocess.run(["sips", "--resampleWidth", "2000", str(OUT / "hero.png")], capture_output=True, check=False)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    from chat import HERO_ONLY, SCREENS

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        if "--hero" not in sys.argv:
            print("Telegram mockups:")
            for name, html_text in SCREENS.items():
                if name in HERO_ONLY:
                    continue
                p = tmp / f"{name}.html"
                p.write_text(html_text)
                shot(p.as_uri(), OUT / f"{name}.png")
            print("Web pages (demo data):")
            os.environ.setdefault("AGENT_BRIDGE_SESSION", "1")
            asyncio.run(web_shots(tmp))
            # shrink: 2x captures are large
            for p in OUT.glob("*.png"):
                if p.name != "hero.png":
                    subprocess.run(["sips", "--resampleWidth", "645" if "remote" not in p.name else "1100", str(p)],
                                   capture_output=True, check=False)
        print("Hero:")
        make_hero(tmp)


if __name__ == "__main__":
    main()
