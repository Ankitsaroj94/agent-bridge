import datetime as dt
import json
from pathlib import Path

import pytest
from aiohttp import web
from telegram import Chat, Message, Update
from telegram.ext import ExtBot

from agent_bridge import hook_client, relay
from agent_bridge.config import Settings, parse_nodes
from agent_bridge.relay import OwnedBot, Router, SentIds, command_name
from agent_bridge.screen import ScreenStreamer
from agent_bridge.shares import ShareRegistry
from agent_bridge.webserver import WebServer

ME = 42


def settings(**kw) -> Settings:
    base = {
        "bot_token": "1:x", "allowed_user_id": ME, "projects_root": Path("/tmp"), "default_project": None,
        "claude_model": None, "cursor_model": None, "cursor_bin": "cursor-agent", "cursor_timeout_s": 1,
        "approval_timeout_s": 1, "public_host": "mac.test", "name": "hub", "relay_token": "secret-token",
        "nodes": (("work", 1),),
    }
    base.update(kw)
    return Settings(**base)


def text_update(text: str, user: int = ME, reply_to: int | None = None) -> Update:
    msg = {"message_id": 900, "date": 0, "chat": {"id": user, "type": "private"},
           "from": {"id": user, "is_bot": False, "first_name": "A"}, "text": text}
    if reply_to:
        msg["reply_to_message"] = {"message_id": reply_to, "date": 0, "chat": {"id": user, "type": "private"}}
    return Update.de_json({"update_id": 1, "message": msg}, None)


def tap_update(data: str, mid: int, user: int = ME) -> Update:
    return Update.de_json({"update_id": 2, "callback_query": {
        "id": "q", "chat_instance": "c", "data": data, "from": {"id": user, "is_bot": False, "first_name": "A"},
        "message": {"message_id": mid, "date": 0, "chat": {"id": user, "type": "private"}},
    }}, None)


@pytest.fixture
def router(tmp_path, monkeypatch):
    monkeypatch.setattr(OwnedBot, "sent", SentIds())
    r = Router(settings(), ("📸 Screen",), route_file=tmp_path / "route.json")
    node_owns: set[int] = set()

    async def owns(name, mid):
        return mid in node_owns

    monkeypatch.setattr(r, "_owns", owns)
    r.node_owns = node_owns
    return r


# ---------------- small helpers ----------------
def test_parse_nodes_and_command_name():
    assert parse_nodes("as-personal:8766, work:8767,bad,:1,x:y") == (("as-personal", 8766), ("work", 8767))
    assert parse_nodes("") == ()
    assert command_name("/vol@my_bot 30") == "vol"
    assert command_name("/User") == "user"
    assert command_name("hello /screen") is None


def test_sent_ids_cap_and_persist(tmp_path):
    p = tmp_path / "sent.json"
    s = SentIds(p, cap=3)
    for mid in range(1, 6):
        s.add(mid)
    assert len(s) == 3 and 1 not in s and 5 in s
    s.save()
    assert json.loads(p.read_text()) == [3, 4, 5]
    assert 4 in SentIds(p, cap=3)


async def test_owned_bot_records_sent_messages(monkeypatch):
    monkeypatch.setattr(OwnedBot, "sent", SentIds())
    msg = Message(77, dt.datetime.now(dt.UTC), Chat(ME, "private"))

    async def fake_send(self, endpoint, data, *a, **kw):
        return msg

    monkeypatch.setattr(ExtBot, "_send_message", fake_send)
    bot = OwnedBot("1:x")
    assert await bot._send_message("sendMessage", {}) is msg
    assert 77 in OwnedBot.sent


# ---------------- routing rules ----------------
async def test_unauthorized_and_user_command_stay_on_hub(router):
    router.set_active("work")
    assert await router.target_for(text_update("do it", user=999)) == "hub"
    assert await router.target_for(text_update("/user")) == "hub"
    assert await router.target_for(tap_update("usr:1", mid=5)) == "hub"


async def test_tasks_follow_the_active_account(router, tmp_path):
    assert await router.target_for(text_update("fix the bug")) == "hub"
    assert router.set_active("work") and not router.set_active("nobody")
    assert await router.target_for(text_update("fix the bug")) == "work"
    assert await router.target_for(text_update("/sh whoami")) == "work"
    assert Router(settings(), route_file=tmp_path / "route.json").active == "work"  # remembered


async def test_taps_and_replies_go_to_the_sender(router):
    OwnedBot.sent.add(10)  # a hub message
    router.node_owns.add(20)  # a node message
    router.set_active("work")
    assert await router.target_for(tap_update("c:1:0", mid=10)) == "hub"
    router.set_active("hub")
    assert await router.target_for(tap_update("c:1:0", mid=20)) == "work"
    assert await router.target_for(text_update("next step", reply_to=20)) == "work"
    assert await router.target_for(tap_update("c:1:0", mid=99)) == "hub"  # unknown -> active


async def test_screen_commands_go_to_the_account_on_screen(router, monkeypatch):
    router.set_active("hub")

    async def console():
        return "work"

    monkeypatch.setattr(router, "console_instance", console)
    assert await router.target_for(text_update("/screen")) == "work"
    assert await router.target_for(text_update("📸 Screen")) == "work"
    assert await router.target_for(text_update("/projects")) == "hub"


# ---------------- hub -> node over loopback ----------------
@pytest.fixture
def node(tmp_path, monkeypatch):
    import agent_bridge.webserver as ws_mod

    monkeypatch.setattr(ws_mod, "HOOK_TOKEN_FILE", tmp_path / "hook_token")
    monkeypatch.setattr(OwnedBot, "sent", SentIds())

    async def on_event(kind, **info):
        pass

    srv = WebServer(settings(role="node", name="work", nodes=()), ShareRegistry(tmp_path / "s.json"),
                    ScreenStreamer(), on_event)
    got = []

    async def sink(data):
        got.append(data)

    srv.on_relay = sink
    srv.got = got
    return srv


async def test_relay_endpoints_need_loopback_and_token(node, aiohttp_client):
    @web.middleware
    async def fake_remote(request, handler):
        ip = request.headers.get("X-Test-IP")
        return await handler(request.clone(remote=ip) if ip else request)

    node.app.middlewares.insert(0, fake_remote)
    client = await aiohttp_client(node.app)
    assert (await client.post("/relay", json={})).status == 403
    assert (await client.post("/relay", json={}, headers={relay.HEADER: "wrong"})).status == 403
    good = {relay.HEADER: "secret-token"}
    assert (await client.post("/relay", json={}, headers={**good, "X-Test-IP": "100.90.1.2"})).status == 403
    assert (await client.get("/relay/ping", headers={**good, "X-Test-IP": "100.90.1.2"})).status == 403
    r = await client.post("/relay", json={"update_id": 5}, headers=good)
    assert r.status == 200 and node.got == [{"update_id": 5}]


async def test_router_forwards_pings_and_finds_owner(node, aiohttp_server, tmp_path, monkeypatch):
    server = await aiohttp_server(node.app)
    monkeypatch.setattr(OwnedBot, "sent", SentIds())
    r = Router(settings(nodes=(("work", server.port),)), route_file=tmp_path / "route.json")
    try:
        info = await r.ping("work")
        assert info["name"] == "work" and info["role"] == "node" and r.peers["work"].mac_user
        assert await r.forward("work", text_update("hello"))
        assert node.got[0]["message"]["text"] == "hello"
        assert await r.owner_of(31) is None
        OwnedBot.sent.add(31)  # the same process plays both sides here
        assert await r.owner_of(31) == "hub"
    finally:
        await r.close()


async def test_offline_node_is_reported_not_raised(tmp_path, monkeypatch):
    monkeypatch.setattr(OwnedBot, "sent", SentIds())
    r = Router(settings(nodes=(("work", 1),)), route_file=tmp_path / "route.json")
    try:
        assert await r.ping("work") is None
        assert not await r.forward("work", text_update("hi"))
        assert await r.ping_all() == {"work": None}
    finally:
        await r.close()


def test_hook_client_reads_this_accounts_port(tmp_path, monkeypatch):
    monkeypatch.setattr(hook_client, "PORT_FILE", tmp_path / "port")
    monkeypatch.delenv("AGENT_BRIDGE_PORT", raising=False)
    assert hook_client.port() == "8765"
    (tmp_path / "port").write_text("8766")
    assert hook_client.port() == "8766"
    monkeypatch.setenv("AGENT_BRIDGE_PORT", "9000")
    assert hook_client.port() == "9000"
