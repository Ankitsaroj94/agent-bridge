import json
import plistlib

import pytest

from agent_bridge import cli, hooks_setup, service, setup_wizard


def test_write_env_roundtrip_is_private(tmp_path, monkeypatch):
    env = tmp_path / ".agent-bridge" / ".env"
    monkeypatch.setattr(setup_wizard, "ENV_FILE", env)
    monkeypatch.setattr(setup_wizard, "CONFIG_DIR", env.parent)
    setup_wizard.write_env({"TELEGRAM_BOT_TOKEN": "1:abc", "ALLOWED_USER_ID": "42", "MY_EXTRA": "x"})
    vals = setup_wizard.read_env()
    assert vals["TELEGRAM_BOT_TOKEN"] == "1:abc" and vals["ALLOWED_USER_ID"] == "42"
    assert vals["WEB_PORT"] == "8765"  # defaults filled in
    assert vals["MY_EXTRA"] == "x"  # unknown keys kept
    assert env.stat().st_mode & 0o777 == 0o600


def test_setup_non_interactive_requires_token(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(setup_wizard, "ENV_FILE", tmp_path / ".env")
    assert setup_wizard.run(interactive=False) == 1
    assert "--token" in capsys.readouterr().out


def test_service_label_and_plist(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "ENV_FILE", tmp_path / "missing.env")
    monkeypatch.delenv("SERVICE_LABEL", raising=False)
    monkeypatch.delenv("SIGN_ID", raising=False)
    assert service.label() == "io.github.agent-bridge" and service.sign_id() == service.label()
    monkeypatch.setenv("SERVICE_LABEL", "com.example.bridge")
    monkeypatch.setattr(service, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(service.Path, "home", lambda: tmp_path)
    p = service.write_plist()
    assert p == tmp_path / "Library/LaunchAgents/com.example.bridge.plist"
    data = plistlib.loads(p.read_bytes())
    assert data["Label"] == "com.example.bridge"
    assert data["ProgramArguments"] == [str(service.BINARY), "-m", "agent_bridge.bot"]
    assert data["KeepAlive"] is True and data["RunAtLoad"] is True


def test_cli_parser():
    p = cli.build_parser()
    a = p.parse_args(["setup", "--token", "t", "--user-id", "5", "--non-interactive"])
    assert (a.token, a.user_id, a.non_interactive) == ("t", "5", True)
    assert p.parse_args(["hooks", "remove"]).action == "remove"
    assert p.parse_args(["logs", "-f", "-n", "10"]).follow is True
    with pytest.raises(SystemExit):
        p.parse_args(["hooks", "bogus"])


def test_hooks_install_keeps_other_hooks_and_removes_cleanly(tmp_path, monkeypatch, capsys):
    claude = tmp_path / "claude.json"
    cursor = tmp_path / "hooks.json"
    other = {"type": "command", "command": "/usr/local/bin/my-tracker"}
    claude.write_text(json.dumps({"model": "opus", "hooks": {"Stop": [{"hooks": [other]}]}}))
    cursor.write_text(json.dumps({"version": 1, "hooks": {"stop": [{"command": "my-cursor-hook"}]}}))
    monkeypatch.setattr(hooks_setup, "CLAUDE_SETTINGS", claude)
    monkeypatch.setattr(hooks_setup, "CURSOR_HOOKS", cursor)
    for _ in range(2):  # twice: must not duplicate
        hooks_setup.apply()
    c = json.loads(claude.read_text())
    assert c["model"] == "opus"
    assert [h["command"] for g in c["hooks"]["Stop"] for h in g["hooks"]].count(other["command"]) == 1
    assert sum(hooks_setup.MARK in h["command"] for g in c["hooks"]["Stop"] for h in g["hooks"]) == 1
    assert c["hooks"]["PermissionRequest"][0]["hooks"][0]["timeout"] == 660
    assert hooks_setup.installed() == {"claude": True, "cursor": True}
    hooks_setup.apply(remove=True)
    assert json.loads(claude.read_text()) == {"model": "opus", "hooks": {"Stop": [{"hooks": [other]}]}}
    assert json.loads(cursor.read_text()) == {"version": 1, "hooks": {"stop": [{"command": "my-cursor-hook"}]}}
    assert list(tmp_path.glob("*.bak-agent-bridge-*"))  # backups written


def _cli(argv):
    args = cli.build_parser().parse_args(argv)
    return args.fn(args)


def test_users_add_writes_nodes_and_prints_node_command(tmp_path, monkeypatch, capsys):
    env = tmp_path / ".agent-bridge" / ".env"
    monkeypatch.setattr(setup_wizard, "ENV_FILE", env)
    monkeypatch.setattr(setup_wizard, "CONFIG_DIR", env.parent)
    monkeypatch.setattr(service, "plist_path", lambda: tmp_path / "missing.plist")
    setup_wizard.write_env({"TELEGRAM_BOT_TOKEN": "1:abc", "ALLOWED_USER_ID": "42", "BRIDGE_NAME": "me"})
    assert _cli(["users", "add", "as-personal"]) == 0
    vals = setup_wizard.read_env()
    assert vals["BRIDGE_NODES"] == "as-personal:8766" and len(vals["RELAY_TOKEN"]) >= 32
    out = capsys.readouterr().out
    assert "--node --name as-personal --port 8766" in out and vals["RELAY_TOKEN"] in out
    assert _cli(["users", "add", "as-personal"]) == 1  # already there
    assert _cli(["users", "add", "work", "--port", "8765"]) == 1  # the hub's port
    assert _cli(["users", "remove", "as-personal"]) == 0
    assert setup_wizard.read_env().get("BRIDGE_NODES", "") == ""


def test_passkey_set_stores_only_a_hash(tmp_path, monkeypatch, capsys):
    import io

    from agent_bridge.lock import check_passkey

    env = tmp_path / ".agent-bridge" / ".env"
    monkeypatch.setattr(setup_wizard, "ENV_FILE", env)
    monkeypatch.setattr(setup_wizard, "CONFIG_DIR", env.parent)
    monkeypatch.setattr(service, "plist_path", lambda: tmp_path / "missing.plist")
    setup_wizard.write_env({"TELEGRAM_BOT_TOKEN": "1:abc", "ALLOWED_USER_ID": "42"})
    monkeypatch.setattr("sys.stdin", io.StringIO("Secret1\n"))
    assert _cli(["passkey", "set", "--passkey-stdin", "--hour", "6"]) == 0
    raw = env.read_text()
    vals = setup_wizard.read_env()
    assert "Secret1" not in raw and check_passkey("Secret1", vals["PASSKEY_HASH"])
    assert vals["LOCK_HOUR"] == "6"
    assert _cli(["passkey", "off"]) == 0
    assert "PASSKEY_HASH=" not in env.read_text().replace("# PASSKEY_HASH=", "")
