"""Local web server for share links, upload links and the remote screen.

Only Tailscale peers (100.64.0.0/10, fd7a:115c:a1e0::/48) and this Mac itself may connect;
every URL also carries an unguessable token that expires.
"""

from __future__ import annotations

import asyncio
import contextlib
import getpass
import html
import io
import ipaddress
import json
import logging
import mimetypes
import os
import secrets
import time
import zipfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from urllib.parse import quote

from aiohttp import WSMsgType, web

from . import input_events as ie
from .config import TAILSCALE_NET, Settings, detect_host, on_console
from .files import human_size, inside, is_secret, safe_name, unique_path
from .screen import PRESETS, ScreenStreamer
from .shares import Share, ShareRegistry

log = logging.getLogger(__name__)

WEB_DIR = Path(__file__).parent / "web"
TAILSCALE_NET6 = ipaddress.ip_network("fd7a:115c:a1e0::/48")
EventCb = Callable[..., Awaitable[None]]


HOOK_TOKEN_FILE = Path.home() / ".agent-bridge" / "hook_token"
PORT_FILE = HOOK_TOKEN_FILE.with_name("port")  # read by hook_client.py, so hooks find this account's port
RelayCb = Callable[[dict], Awaitable[None]]


def is_loopback(request: web.Request) -> bool:
    try:
        return ipaddress.ip_address((request.remote or "").split("%")[0]).is_loopback
    except ValueError:
        return False


def ensure_hook_token(path: Path | None = None) -> str:
    """Shared secret between the bot and hook_client.py (chmod 600)."""
    path = path or HOOK_TOKEN_FILE
    try:
        tok = path.read_text().strip()
        if len(tok) >= 32:
            return tok
    except OSError:
        pass
    tok = secrets.token_urlsafe(32)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(tok)
    os.chmod(path, 0o600)
    return tok


def client_allowed(remote: str | None, allow_lan: bool = False) -> bool:
    if not remote:
        return False
    try:
        ip = ipaddress.ip_address(remote.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip in TAILSCALE_NET or ip in TAILSCALE_NET6:
        return True
    return allow_lan and ip.is_private and not ip.is_link_local


def _page(title: str, body: str) -> str:
    return (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(title)}</title><style>{_CSS}</style></head>"
        f"<body><main>{body}</main></body></html>"
    )


_CSS = """
:root{color-scheme:light dark;--bg:#0f1115;--fg:#e8eaed;--mut:#9aa0a6;--card:#1a1d23;--acc:#4f8cff}
@media (prefers-color-scheme:light){:root{--bg:#f6f7f9;--fg:#15171a;--mut:#5f6368;--card:#fff;--acc:#2563eb}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.45 -apple-system,system-ui,sans-serif}
main{max-width:720px;margin:0 auto;padding:16px}h1{font-size:20px;margin:8px 0 4px;word-break:break-all}
.mut{color:var(--mut);font-size:14px}a{color:var(--acc);text-decoration:none}
ul{list-style:none;padding:0;margin:12px 0}li{background:var(--card);border-radius:12px;margin:6px 0}
li a{display:flex;gap:10px;align-items:center;padding:12px 14px;color:var(--fg)}li .n{flex:1;word-break:break-all}
li .s{color:var(--mut);font-size:13px;white-space:nowrap}
.btn{display:inline-block;background:var(--acc);color:#fff;padding:12px 18px;border-radius:12px;font-weight:600;margin:6px 6px 6px 0}
"""


class WebServer:
    def __init__(self, settings: Settings, shares: ShareRegistry, streamer: ScreenStreamer, on_event: EventCb):
        self.s = settings
        self.shares = shares
        self.streamer = streamer
        self.on_event = on_event
        self.runner: web.AppRunner | None = None
        self.monitor = None  # LocalMonitor: hooks from Claude Code / Cursor sessions on this Mac
        self.hook_token = ensure_hook_token()
        self.on_relay: RelayCb | None = None  # node: puts updates forwarded by the hub on the bot's queue
        self.app = self._build()
        self.error: str | None = None

    # ---------- lifecycle / links ----------
    def _build(self) -> web.Application:
        app = web.Application(middlewares=[self._guard], client_max_size=1024**2)
        r = app.router
        r.add_get("/", self.h_root)
        r.add_get("/f/{t}", self.h_file)
        r.add_get("/f/{t}/{name}", self.h_file)
        r.add_get("/d/{t}", self.h_dir)
        r.add_get("/d/{t}/{sub:.*}", self.h_dir)
        r.add_get("/up/{t}", self.h_upload_page)
        r.add_post("/up/{t}", self.h_upload)
        r.add_get("/remote/{t}", self.h_remote_page)
        r.add_get("/remote/{t}/stream", self.h_stream)
        r.add_get("/remote/{t}/frame.jpg", self.h_frame)
        r.add_get("/remote/{t}/ws", self.h_ws)
        r.add_post("/remote/{t}/end", self.h_end)
        r.add_post("/hook/{source}", self.h_hook)
        r.add_post("/relay", self.h_relay)
        r.add_get("/relay/owns", self.h_relay_owns)
        r.add_get("/relay/ping", self.h_relay_ping)
        return app

    async def start(self) -> None:
        self.runner = web.AppRunner(self.app, access_log=None)
        await self.runner.setup()
        site = web.TCPSite(self.runner, host=None, port=self.s.web_port)  # all interfaces; _guard filters
        try:
            await site.start()
            log.info("web server listening on :%s (Tailscale peers only)", self.s.web_port)
            with contextlib.suppress(OSError):
                PORT_FILE.write_text(str(self.s.web_port))
        except OSError as e:
            self.error = f"port {self.s.web_port} unavailable: {e}"
            log.error("web server failed: %s", self.error)

    async def stop(self) -> None:
        await self.streamer.stop()
        if self.runner:
            await self.runner.cleanup()

    def base_url(self) -> str | None:
        host = detect_host(self.s)
        if not host:
            return None
        return f"http://{host}:{self.s.web_port}"

    def link(self, sh: Share) -> str | None:
        base = self.base_url()
        if not base:
            return None
        prefix = {"file": "f", "dir": "d", "upload": "up", "remote": "remote"}[sh.kind]
        tail = "/" + quote(Path(sh.path).name) if sh.kind == "file" else ""
        return f"{base}/{prefix}/{sh.token}{tail}"

    # ---------- middleware ----------
    @web.middleware
    async def _guard(self, request: web.Request, handler):
        if not client_allowed(request.remote, self.s.web_allow_lan):
            log.warning("web: refused %s %s", request.remote, request.path)
            return web.Response(status=403, text="Forbidden: connect through Tailscale.")
        resp = await handler(request)
        if not resp.prepared:
            resp.headers.setdefault("Cache-Control", "no-store")
            resp.headers["Referrer-Policy"] = "no-referrer"
            resp.headers["X-Robots-Tag"] = "noindex"
        return resp

    def _share(self, request: web.Request, kind: str) -> Share:
        sh = self.shares.get(request.match_info["t"], kind)
        if not sh:
            raise web.HTTPGone(
                text=_page("Link expired", "<h1>⏱ This link expired or was revoked</h1>"
                           "<p class='mut'>Ask the Telegram bot for a new one.</p>"),
                content_type="text/html",
            )
        return sh

    # ---------- handlers ----------
    async def h_root(self, request: web.Request) -> web.Response:
        return web.Response(text="Agent Bridge", content_type="text/plain")

    async def h_file(self, request: web.Request) -> web.StreamResponse:
        sh = self._share(request, "file")
        p = Path(sh.path)
        if not p.is_file() or is_secret(p):
            raise web.HTTPNotFound(text="File no longer exists.")
        return self._serve_file(request, p)

    def _serve_file(self, request: web.Request, p: Path) -> web.FileResponse:
        resp = web.FileResponse(p, chunk_size=1024 * 1024)
        inline = request.query.get("inline") == "1"
        disp = "inline" if inline else "attachment"
        resp.headers["Content-Disposition"] = f"{disp}; filename*=UTF-8''{quote(p.name)}"
        ctype = mimetypes.guess_type(p.name)[0]
        if ctype:
            resp.content_type = ctype
        return resp

    async def h_dir(self, request: web.Request) -> web.StreamResponse:
        sh = self._share(request, "dir")
        root = Path(sh.path)
        sub = request.match_info.get("sub", "")
        target = inside(root, sub)
        if target is None or not target.exists():
            raise web.HTTPNotFound(text="Not found.")
        if target.is_file():
            return self._serve_file(request, target)
        if request.query.get("zip") == "1":
            return await self._zip(request, target)
        base = f"/d/{sh.token}/"
        rel = target.relative_to(root.resolve()).as_posix()
        rel = "" if rel == "." else rel + "/"
        try:
            kids = sorted(
                (c for c in target.iterdir() if not c.name.startswith(".") and not is_secret(c)),
                key=lambda c: (not c.is_dir(), c.name.lower()),
            )
        except OSError as e:
            raise web.HTTPForbidden(text=str(e)) from e
        items = []
        if rel:
            up = rel.rstrip("/").rpartition("/")[0]
            items.append(f"<li><a href='{base}{quote(up + '/' if up else '')}'><span>⬆️</span><span class='n'>..</span></a></li>")
        for c in kids:
            href = base + quote(rel + c.name) + ("/" if c.is_dir() else "")
            with contextlib.suppress(OSError):
                size = "" if c.is_dir() else human_size(c.stat().st_size)
                icon = "📁" if c.is_dir() else "📄"
                items.append(
                    f"<li><a href='{href}'><span>{icon}</span><span class='n'>{html.escape(c.name)}</span>"
                    f"<span class='s'>{size}</span></a></li>"
                )
        body = (
            f"<h1>📂 {html.escape(root.name)}/{html.escape(rel)}</h1>"
            f"<p class='mut'>Shared from your Mac · expires in {sh.left()}</p>"
            f"<a class='btn' href='{base}{quote(rel)}?zip=1'>⬇️ Download this folder as .zip</a>"
            f"<ul>{''.join(items) or '<li><a>Empty folder</a></li>'}</ul>"
        )
        return web.Response(text=_page(root.name, body), content_type="text/html")

    async def _zip(self, request: web.Request, folder: Path) -> web.StreamResponse:
        """Streams a zip built on the fly in a thread (no temp file, back-pressure via a bounded queue)."""
        resp = web.StreamResponse()
        resp.content_type = "application/zip"
        resp.headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(folder.name)}.zip"
        resp.headers["Cache-Control"] = "no-store"
        await resp.prepare(request)
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=8)
        cancelled = False

        class Sink(io.RawIOBase):
            def writable(self) -> bool:
                return True

            def write(self, b) -> int:  # type: ignore[override]
                if cancelled:
                    raise OSError("client went away")
                asyncio.run_coroutine_threadsafe(q.put(bytes(b)), loop).result()
                return len(b)

        def build() -> None:
            try:
                with zipfile.ZipFile(Sink(), "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
                    for dirpath, dirnames, filenames in os.walk(folder):
                        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                        for fn in filenames:
                            fp = Path(dirpath) / fn
                            if fn.startswith(".") or is_secret(fp) or not fp.is_file():
                                continue
                            with contextlib.suppress(OSError):
                                z.write(fp, fp.relative_to(folder).as_posix())
            finally:
                asyncio.run_coroutine_threadsafe(q.put(None), loop).result()

        fut = loop.run_in_executor(None, build)
        try:
            while (chunk := await q.get()) is not None:
                await resp.write(chunk)
        except (ConnectionResetError, asyncio.CancelledError):
            cancelled = True
            while not fut.done():  # drain so the worker thread can finish
                with contextlib.suppress(asyncio.QueueEmpty):
                    q.get_nowait()
                await asyncio.sleep(0.01)
            raise
        await fut
        await resp.write_eof()
        return resp

    async def h_upload_page(self, request: web.Request) -> web.Response:
        sh = self._share(request, "upload")
        page = (WEB_DIR / "upload.html").read_text()
        page = page.replace("{{DEST}}", html.escape(sh.path)).replace("{{LEFT}}", sh.left())
        return web.Response(text=page, content_type="text/html")

    async def h_upload(self, request: web.Request) -> web.Response:
        sh = self._share(request, "upload")
        dest_dir = Path(sh.path)
        dest_dir.mkdir(parents=True, exist_ok=True)
        reader = await request.multipart()
        saved: list[tuple[Path, int]] = []
        while (part := await reader.next()) is not None:
            if not getattr(part, "filename", None):
                continue
            name = safe_name(part.filename, f"upload_{time.strftime('%Y%m%d-%H%M%S')}")
            final = unique_path(dest_dir / name)
            tmp = final.with_name(final.name + ".part")
            size = 0
            try:
                with tmp.open("wb") as fh:
                    while chunk := await part.read_chunk(1024 * 1024):
                        await asyncio.to_thread(fh.write, chunk)
                        size += len(chunk)
                final = unique_path(final)
                tmp.rename(final)
            except BaseException:
                with contextlib.suppress(OSError):
                    tmp.unlink()
                raise
            saved.append((final, size))
        if saved:
            await self.on_event("upload", files=saved, ip=request.remote)
        return web.json_response({"saved": [{"name": p.name, "size": n} for p, n in saved]})

    # ---------- remote screen ----------
    async def h_remote_page(self, request: web.Request) -> web.Response:
        sh = self._share(request, "remote")
        if not sh.used:
            sh.used = True
            await self.on_event("remote_open", ip=request.remote, ua=request.headers.get("User-Agent", ""))
        page = (WEB_DIR / "remote.html").read_text()
        page = page.replace("{{CFG}}", json.dumps({"presets": list(PRESETS), "preset": self.streamer.preset}))
        return web.Response(text=page, content_type="text/html")

    async def h_stream(self, request: web.Request) -> web.StreamResponse:
        sh = self._share(request, "remote")
        resp = web.StreamResponse()
        resp.content_type = "multipart/x-mixed-replace"
        resp.headers["Content-Type"] = "multipart/x-mixed-replace; boundary=frame"
        resp.headers["Cache-Control"] = "no-store"
        await resp.prepare(request)
        await self.streamer.join()
        last = 0
        try:
            while self.shares.get(sh.token, "remote"):
                got = await self.streamer.next_frame(last, timeout=5)
                if not got:
                    continue
                last, jpg = got
                await resp.write(
                    b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(jpg)).encode()
                    + b"\r\n\r\n"
                    + jpg
                    + b"\r\n"
                )
        except (ConnectionResetError, asyncio.CancelledError):
            pass
        finally:
            self.streamer.leave()
        return resp

    async def h_frame(self, request: web.Request) -> web.Response:
        """Single latest frame: fallback for browsers that can't show an MJPEG stream."""
        self._share(request, "remote")
        await self.streamer.join()
        try:
            after = max(0, int(request.query.get("after", "0") or 0))
            got = await self.streamer.next_frame(min(after, self.streamer.frame_no), timeout=8)
        finally:
            self.streamer.leave()
        if not got:
            raise web.HTTPServiceUnavailable(text=self.streamer.error or "no frame yet")
        n, jpg = got
        return web.Response(body=jpg, content_type="image/jpeg", headers={"X-Frame": str(n)})

    async def h_ws(self, request: web.Request) -> web.WebSocketResponse:
        sh = self._share(request, "remote")
        ws = web.WebSocketResponse(heartbeat=20)
        await ws.prepare(request)
        await ws.send_json({
            "type": "info",
            "ax": ie.has_accessibility(),
            "sr": ie.has_screen_recording(),
            "preset": self.streamer.preset,
        })
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            if not self.shares.get(sh.token, "remote"):
                await ws.send_json({"type": "expired"})
                break
            try:
                ev = json.loads(msg.data)
            except ValueError:
                continue
            if ev.get("t") == "quality":
                self.streamer.set_preset(str(ev.get("preset")))
                continue
            if ev.get("t") == "ping":
                await ws.send_json({"type": "pong", "ts": ev.get("ts")})
                continue
            try:
                await asyncio.to_thread(ie.handle, ev)
            except Exception as e:  # noqa: BLE001
                log.warning("remote input failed: %s", e)
                await ws.send_json({"type": "error", "msg": str(e)[:200]})
        return ws

    async def h_end(self, request: web.Request) -> web.Response:
        self._share(request, "remote")
        await self.end_remote()
        await self.on_event("remote_end", ip=request.remote)
        return web.json_response({"ok": True})

    # ---------- hooks from local Claude Code / Cursor sessions ----------
    async def h_hook(self, request: web.Request) -> web.Response:
        """Only this Mac (loopback) with the secret token; Tailscale peers can't reach it."""
        if not is_loopback(request) or not secrets.compare_digest(request.headers.get("X-Hook-Token", ""), self.hook_token):
            return web.json_response({}, status=403)
        source = request.match_info["source"]
        if source not in ("claude", "cursor") or not self.monitor:
            return web.json_response({})
        try:
            ev = await request.json()
        except ValueError:
            return web.json_response({})
        return web.json_response(await self.monitor.handle(source, ev) or {})

    # ---------- several Mac accounts: hub <-> node (relay.py) ----------
    def _relay_ok(self, request: web.Request) -> bool:
        """Loopback only (all accounts share it), and only with the shared RELAY_TOKEN."""
        tok = self.s.relay_token
        return bool(tok) and is_loopback(request) and secrets.compare_digest(
            request.headers.get("X-Relay-Token", ""), tok)

    async def h_relay(self, request: web.Request) -> web.Response:
        if not self._relay_ok(request):
            return web.json_response({"ok": False}, status=403)
        if not self.on_relay:
            return web.json_response({"ok": False}, status=404)
        try:
            data = await request.json()
        except ValueError:
            return web.json_response({"ok": False}, status=400)
        await self.on_relay(data)
        return web.json_response({"ok": True})

    async def h_relay_owns(self, request: web.Request) -> web.Response:
        if not self._relay_ok(request):
            return web.json_response({}, status=403)
        from .relay import OwnedBot

        try:
            mid = int(request.query.get("mid", ""))
        except ValueError:
            return web.json_response({"owns": False})
        return web.json_response({"owns": mid in OwnedBot.sent})

    async def h_relay_ping(self, request: web.Request) -> web.Response:
        if not self._relay_ok(request):
            return web.json_response({}, status=403)
        return web.json_response(
            {"name": self.s.name, "user": getpass.getuser(), "console": on_console(), "role": self.s.role})

    async def end_remote(self) -> int:
        n = self.shares.revoke_kind("remote")
        await self.streamer.stop()
        return n
