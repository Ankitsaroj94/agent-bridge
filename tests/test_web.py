import io
import time
import zipfile
from pathlib import Path

import pytest
from aiohttp import FormData, web
from yarl import URL

from agent_bridge.config import Settings
from agent_bridge.files import inside, is_secret, safe_name
from agent_bridge.screen import ScreenStreamer
from agent_bridge.shares import ShareRegistry
from agent_bridge.webserver import WebServer, client_allowed


def make_settings(**kw) -> Settings:
    base = {
        "bot_token": "x", "allowed_user_id": 1, "projects_root": Path("/tmp"), "default_project": None,
        "claude_model": None, "cursor_model": None, "cursor_bin": "cursor-agent", "cursor_timeout_s": 1,
        "approval_timeout_s": 1, "public_host": "mac.test",
    }
    base.update(kw)
    return Settings(**base)


# ---------------- pure helpers ----------------
@pytest.mark.parametrize(
    ("ip", "lan", "ok"),
    [
        ("127.0.0.1", False, True),
        ("::1", False, True),
        ("100.101.102.103", False, True),
        ("::ffff:100.64.0.1", False, True),
        ("fd7a:115c:a1e0::1", False, True),
        ("192.168.1.20", False, False),
        ("192.168.1.20", True, True),
        ("8.8.8.8", True, False),
        ("100.128.0.1", False, False),  # just outside 100.64.0.0/10
        (None, False, False),
        ("garbage", False, False),
    ],
)
def test_client_allowed(ip, lan, ok):
    assert client_allowed(ip, lan) is ok


def test_inside_blocks_traversal_and_secrets(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "ok.txt").write_text("hi")
    (tmp_path / "a" / ".env").write_text("SECRET=1")
    assert inside(tmp_path / "a", "ok.txt") == (tmp_path / "a" / "ok.txt").resolve()
    assert inside(tmp_path / "a", "../") is None
    assert inside(tmp_path / "a", "../../etc/passwd") is None
    assert inside(tmp_path / "a", ".env") is None
    assert is_secret(Path.home() / ".ssh" / "id_ed25519")
    assert is_secret(tmp_path / "server.pem")
    assert not is_secret(tmp_path / "photo.jpg")
    assert safe_name("../../evil.sh") == "evil.sh"
    assert safe_name("..\\..\\x.txt") == "x.txt"
    assert safe_name("") == "file"


def test_registry_expiry_revoke_and_persistence(tmp_path):
    store = tmp_path / "shares.json"
    reg = ShareRegistry(store)
    f = reg.create("file", tmp_path / "x", 3600, "x")
    r = reg.create("remote", "screen", 3600)
    gone = reg.create("file", tmp_path / "y", -1)
    assert reg.get(f.token, "file") is f
    assert reg.get(f.token, "dir") is None  # wrong kind
    assert reg.get(gone.token) is None  # expired
    assert store.stat().st_mode & 0o777 == 0o600
    reloaded = ShareRegistry(store)
    assert reloaded.get(f.token) is not None
    assert reloaded.get(r.token) is None  # remote tokens are never persisted
    assert reg.revoke_kind("remote") == 1
    assert reg.revoke(f.token) and not reg.revoke(f.token)
    assert reg.active() == []


# ---------------- web server ----------------
@pytest.fixture
def env(tmp_path, monkeypatch):
    events = []

    async def on_event(kind, **info):
        events.append((kind, info))

    import agent_bridge.webserver as ws_mod

    monkeypatch.setattr(ws_mod, "HOOK_TOKEN_FILE", tmp_path / "hook_token")
    shares = ShareRegistry(tmp_path / "shares.json")
    srv = WebServer(make_settings(), shares, ScreenStreamer(), on_event)
    return srv, shares, events, tmp_path


async def test_file_download_range_and_expiry(env, aiohttp_client):
    srv, shares, _, tmp = env
    f = tmp / "big.bin"
    f.write_bytes(bytes(range(256)) * 100)
    sh = shares.create("file", f, 3600)
    client = await aiohttp_client(srv.app)

    r = await client.get(f"/f/{sh.token}/big.bin")
    assert r.status == 200
    assert await r.read() == f.read_bytes()
    assert "attachment" in r.headers["Content-Disposition"]

    r = await client.get(f"/f/{sh.token}", headers={"Range": "bytes=100-199"})
    assert r.status == 206
    assert await r.read() == f.read_bytes()[100:200]

    assert srv.link(sh) == f"http://mac.test:8765/f/{sh.token}/big.bin"

    shares.revoke(sh.token)
    assert (await client.get(f"/f/{sh.token}")).status == 410
    assert (await client.get("/f/not-a-token")).status == 410


async def test_secret_file_never_served(env, aiohttp_client):
    srv, shares, _, tmp = env
    key = tmp / "deploy.pem"
    key.write_text("-----BEGIN KEY-----")
    sh = shares.create("file", key, 3600)
    client = await aiohttp_client(srv.app)
    assert (await client.get(f"/f/{sh.token}")).status == 404


async def test_dir_listing_zip_and_traversal(env, aiohttp_client):
    srv, shares, _, tmp = env
    root = tmp / "proj"
    (root / "sub").mkdir(parents=True)
    (root / "readme.md").write_text("hello")
    (root / "sub" / "data.csv").write_text("1,2")
    (root / ".env").write_text("TOKEN=secret")
    (tmp / "outside.txt").write_text("nope")
    sh = shares.create("dir", root, 3600)
    client = await aiohttp_client(srv.app)

    page = await (await client.get(f"/d/{sh.token}")).text()
    assert "readme.md" in page and "sub" in page and ".env" not in page

    r = await client.get(f"/d/{sh.token}/sub/data.csv")
    assert r.status == 200 and await r.text() == "1,2"

    assert (await client.get(f"/d/{sh.token}/../outside.txt")).status in (404, 410)  # client may normalise
    # Send the traversal raw (encoded=True stops the client from normalising it away)
    base = str(client.make_url("/")).rstrip("/")
    for evil in ("/..%2Foutside.txt", "/%2e%2e/outside.txt", "/sub/../../outside.txt"):
        r = await client.session.get(URL(f"{base}/d/{sh.token}{evil}", encoded=True))
        assert r.status in (404, 410), evil
        assert "nope" not in await r.text()
    assert (await client.get(f"/d/{sh.token}/.env")).status == 404

    r = await client.get(f"/d/{sh.token}?zip=1")
    assert r.status == 200
    z = zipfile.ZipFile(io.BytesIO(await r.read()))
    assert sorted(z.namelist()) == ["readme.md", "sub/data.csv"]
    assert z.read("readme.md") == b"hello"


async def test_upload_streams_to_inbox_and_notifies(env, aiohttp_client):
    srv, shares, events, tmp = env
    inbox = tmp / "inbox"
    sh = shares.create("upload", inbox, 3600)
    client = await aiohttp_client(srv.app)

    assert (await client.get(f"/up/{sh.token}")).status == 200
    payload = b"x" * (3 * 1024 * 1024 + 7)
    for _ in range(2):  # second upload of the same name gets a unique name
        form = FormData()
        form.add_field("file", payload, filename="../../video.mp4")
        r = await client.post(f"/up/{sh.token}", data=form)
        assert r.status == 200
    assert sorted(p.name for p in inbox.iterdir()) == ["video (1).mp4", "video.mp4"]
    assert (inbox / "video.mp4").read_bytes() == payload
    assert [k for k, _ in events] == ["upload", "upload"]
    assert events[0][1]["files"][0][1] == len(payload)


async def test_non_tailscale_clients_are_refused(env, aiohttp_client):
    srv, shares, _, tmp = env
    f = tmp / "a.txt"
    f.write_text("a")
    sh = shares.create("file", f, 3600)

    @web.middleware
    async def fake_remote(request, handler):
        ip = request.headers.get("X-Test-IP")
        return await handler(request.clone(remote=ip) if ip else request)

    srv.app.middlewares.insert(0, fake_remote)
    client = await aiohttp_client(srv.app)
    assert (await client.get(f"/f/{sh.token}", headers={"X-Test-IP": "192.168.1.9"})).status == 403
    assert (await client.get(f"/f/{sh.token}", headers={"X-Test-IP": "203.0.113.5"})).status == 403
    assert (await client.get(f"/f/{sh.token}", headers={"X-Test-IP": "100.90.1.2"})).status == 200


async def test_remote_page_announces_once_and_end_revokes(env, aiohttp_client):
    srv, shares, events, _ = env
    sh = shares.create("remote", "screen", 3600)
    client = await aiohttp_client(srv.app)
    for _ in range(2):
        r = await client.get(f"/remote/{sh.token}")
        assert r.status == 200
        assert "{{CFG}}" not in await r.text()
    assert [k for k, _ in events] == ["remote_open"]
    assert (await client.post(f"/remote/{sh.token}/end")).status == 200
    assert (await client.get(f"/remote/{sh.token}")).status == 410
    assert shares.active("remote") == []


async def test_streamer_publishes_frames():
    s = ScreenStreamer()
    await s._publish(b"\xff\xd8jpeg\xff\xd9")
    t0 = time.monotonic()
    got = await s.next_frame(0, timeout=1)
    assert got == (1, b"\xff\xd8jpeg\xff\xd9") and time.monotonic() - t0 < 0.5
    assert await s.next_frame(1, timeout=0.1) is None


async def test_streamer_after_stop_never_returns_empty_frame():
    s = ScreenStreamer()
    await s._publish(b"\xff\xd8a\xff\xd9")
    await s.stop()  # clears the frame but not the counter
    assert await s.next_frame(0, timeout=0.1) is None  # used to return (1, None) and crash the stream
    await s._publish(b"\xff\xd8b\xff\xd9")
    assert await s.next_frame(0, timeout=0.1) == (2, b"\xff\xd8b\xff\xd9")


def test_engine_and_model_survive_restart(tmp_path, monkeypatch):
    import agent_bridge.state as st_mod
    from agent_bridge import menus

    monkeypatch.setattr(st_mod, "PREFS_FILE", tmp_path / "prefs.json")
    monkeypatch.setattr(st_mod, "ShareRegistry", lambda _p: ShareRegistry(None))
    a = st_mod.BridgeState(make_settings())
    assert a.engine == "claude" and a.model is None
    menus.select_cursor(a, "gpt-5.3-codex", "Codex 5.3")
    menus.select_cursor(a, "auto", "Auto")
    b = st_mod.BridgeState(make_settings())  # "restart"
    assert (b.engine, b.cursor_model, b.cursor_label) == ("cursor", "auto", "Auto")
    assert b.cursor_recent == [("auto", "Auto"), ("gpt-5.3-codex", "Codex 5.3")]
    assert (tmp_path / "prefs.json").stat().st_mode & 0o777 == 0o600


async def test_claude_choice_survives_restart(tmp_path, monkeypatch):
    import agent_bridge.state as st_mod
    from agent_bridge import menus

    monkeypatch.setattr(st_mod, "PREFS_FILE", tmp_path / "prefs.json")
    monkeypatch.setattr(st_mod, "ShareRegistry", lambda _p: ShareRegistry(None))
    a = st_mod.BridgeState(make_settings())
    menus.select_cursor(a, "auto", "Auto")
    await menus.select_claude(a, 2)  # Sonnet 5.5
    b = st_mod.BridgeState(make_settings())
    assert (b.engine, b.model, b.cursor_model) == ("claude", "claude-sonnet-5-5", "auto")


async def test_hook_endpoint_needs_loopback_and_token(env, aiohttp_client, monkeypatch, tmp_path):
    import agent_bridge.webserver as ws_mod

    srv, _shares, _, _ = env
    seen = []

    class Mon:
        async def handle(self, source, ev):
            seen.append((source, ev["hook_event_name"]))
            return {"ok": 1}

    srv.monitor = Mon()

    @web.middleware
    async def fake_remote(request, handler):
        ip = request.headers.get("X-Test-IP")
        return await handler(request.clone(remote=ip) if ip else request)

    srv.app.middlewares.insert(0, fake_remote)
    client = await aiohttp_client(srv.app)
    body = {"hook_event_name": "Stop"}
    assert (await client.post("/hook/claude", json=body)).status == 403  # no token
    assert (await client.post("/hook/claude", json=body, headers={"X-Hook-Token": "wrong"})).status == 403
    good = {"X-Hook-Token": srv.hook_token}
    r = await client.post("/hook/claude", json=body, headers={**good, "X-Test-IP": "100.90.1.2"})
    assert r.status == 403  # a Tailscale peer can't drive local hooks
    r = await client.post("/hook/claude", json=body, headers=good)
    assert r.status == 200 and await r.json() == {"ok": 1}
    assert seen == [("claude", "Stop")]
    assert ws_mod.ensure_hook_token(tmp_path / "t") != ws_mod.ensure_hook_token(tmp_path / "u")
