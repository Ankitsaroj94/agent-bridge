"""Regenerates docs/images/*.png with headless Chrome.

    uv run python docs/screenshots/make_screenshots.py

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
*{margin:0;box-sizing:border-box}body{width:1600px;height:900px;overflow:hidden;font-family:-apple-system,system-ui;
background:radial-gradient(circle at 20% 10%,#1f3b63,#0b1220 60%);color:#fff;display:flex;flex-direction:column;align-items:center}
h1{font-size:54px;margin-top:46px;letter-spacing:-1px}p{color:#a9b6c8;font-size:22px;margin:10px 0 34px}
.row{display:flex;gap:44px;align-items:flex-start}.row img{width:300px;border-radius:34px;
box-shadow:0 30px 80px rgba(0,0,0,.55);border:8px solid #1c1f26}.row img:nth-child(2){margin-top:-18px}
</style></head><body><h1>🤖 Agent Bridge</h1><p>Claude Code, Cursor and your Mac, from Telegram.</p>
<div class="row">IMGS</div></body></html>"""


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


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    from chat import SCREENS

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        print("Telegram mockups:")
        for name, html_text in SCREENS.items():
            p = tmp / f"{name}.html"
            p.write_text(html_text)
            shot(p.as_uri(), OUT / f"{name}.png")
        print("Web pages (demo data):")
        os.environ.setdefault("AGENT_BRIDGE_SESSION", "1")
        asyncio.run(web_shots(tmp))
        print("Hero:")
        imgs = "".join(f'<img src="{(OUT / n).as_uri()}">' for n in ("chat-task.png", "chat-local.png", "chat-files.png"))
        hero = tmp / "hero.html"
        hero.write_text(HERO.replace("IMGS", imgs))
        shot(hero.as_uri(), OUT / "hero.png", 1600, 900, 1, 1500)
    # shrink: 2x captures are large
    for p in OUT.glob("*.png"):
        if p.name != "hero.png":
            subprocess.run(["sips", "--resampleWidth", "645" if "remote" not in p.name else "1100", str(p)],
                           capture_output=True, check=False)


if __name__ == "__main__":
    main()
