"""`agent-bridge` command line: setup, background service, hooks and diagnostics."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys

from . import __version__

EPILOG = """examples:
  agent-bridge setup                 interactive: bot token, your user id, projects folder
  agent-bridge install               run in the background (starts at login, restarts on crash)
  agent-bridge hooks install         report Claude Code / Cursor sessions you start on the Mac
  agent-bridge doctor                check everything and show how to fix problems
  agent-bridge logs -f               follow the log
  agent-bridge users add as-personal let /user switch to another macOS account on this Mac
  agent-bridge passkey set           the bot asks for this passkey every day before it works
"""


def _service_cmd(action: str) -> int:
    from . import service

    if action in ("start", "restart") and not service.plist_path().exists():
        print("Not installed yet: run `agent-bridge install`.")
        return 1
    if action == "stop":
        service.stop()
        print("🛑 Stopped (it starts again at login; `agent-bridge uninstall` removes it).")
        return 0
    res = service.start() if action == "start" else service.restart()
    if res.returncode != 0:
        print(f"❌ launchctl: {(res.stderr or res.stdout).strip()}")
        return 1
    print(f"✅ {action.title()}ed. `agent-bridge logs -f` to watch it.")
    return 0


def cmd_install(_: argparse.Namespace) -> int:
    from . import service
    from .config import ENV_FILE

    if not ENV_FILE.exists():
        print("No config yet: run `agent-bridge setup` first.")
        return 1
    changed, res = service.install()
    if res.returncode != 0:
        print(f"❌ launchctl bootstrap failed: {(res.stderr or res.stdout).strip()}")
        return 1
    print(f"✅ Installed and started: {service.plist_path()}")
    print(f"   Logs: {service.LOG_FILE}")
    if changed:
        print(f"\nmacOS permissions are granted to this binary:\n   {service.BINARY}\n"
              "Grant Screen Recording + Accessibility to it in System Settings → Privacy & Security\n"
              "(then `agent-bridge restart`). Send /perm to the bot to check.")
    return 0


def cmd_uninstall(args: argparse.Namespace) -> int:
    from . import hooks_setup, service
    from .config import CONFIG_DIR

    service.uninstall()
    print("✅ Background service removed.")
    if args.hooks or args.purge:
        hooks_setup.apply(remove=True)
    if args.purge:
        import shutil

        shutil.rmtree(CONFIG_DIR, ignore_errors=True)
        print(f"✅ Removed {CONFIG_DIR} (config, links, logs).")
    return 0


def cmd_status(_: argparse.Namespace) -> int:
    from . import hooks_setup, service

    st = service.status()
    print(f"Service {service.label()}: " + (
        f"running (pid {st.pid})" if st.running else
        "installed, not running" + (f" (last exit {st.last_exit})" if st.last_exit else "") if st.installed else
        "not installed"
    ))
    print("Hooks: " + ", ".join(f"{k} {'on' if v else 'off'}" for k, v in hooks_setup.installed().items()))
    return 0 if st.running else 1


def cmd_logs(args: argparse.Namespace) -> int:
    from . import service

    if not service.LOG_FILE.exists():
        print(f"No log yet at {service.LOG_FILE}")
        return 1
    cmd = ["tail", "-n", str(args.lines)] + (["-f"] if args.follow else []) + [str(service.LOG_FILE)]
    try:
        return subprocess.call(cmd)
    except KeyboardInterrupt:
        return 0


def cmd_hooks(args: argparse.Namespace) -> int:
    from . import hooks_setup

    if args.action == "status":
        for k, v in hooks_setup.installed().items():
            print(f"{k}: {'installed' if v else 'not installed'}")
        return 0
    hooks_setup.apply(remove=args.action == "remove")
    if args.action == "install":
        print("\nNew Claude Code / Cursor sessions now report to the bot (restart already-open ones).")
    return 0


def cmd_setup(args: argparse.Namespace) -> int:
    from .setup_wizard import run

    node = None
    if args.node:
        if not (args.name and args.port and args.relay_token):
            print("❌ --node needs --name, --port and --relay-token (`agent-bridge users add` prints them).")
            return 1
        node = {"name": args.name, "port": str(args.port), "relay_token": args.relay_token}
    return run(args.token, args.user_id, args.projects_root, interactive=not args.non_interactive, node=node)


def _ping(port: int, token: str) -> dict | None:
    import json
    import urllib.request

    req = urllib.request.Request(f"http://127.0.0.1:{port}/relay/ping", headers={"X-Relay-Token": token})
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.loads(r.read())
    except Exception:  # noqa: BLE001
        return None


def cmd_passkey(args: argparse.Namespace) -> int:
    from . import service
    from .lock import hash_passkey
    from .setup_wizard import ask_passkey, read_env, write_env

    vals = read_env()
    if not vals.get("TELEGRAM_BOT_TOKEN"):
        print("No config yet: run `agent-bridge setup` first.")
        return 1
    hour = int(vals.get("LOCK_HOUR") or 5)
    if args.action == "status":
        on = bool(vals.get("PASSKEY_HASH"))
        print(f"Passkey lock: {'on' if on else 'off'} · daily reset at {hour:02d}:00"
              + ("" if on else " (fresh sessions only; `agent-bridge passkey set` adds the lock)"))
        return 0
    if args.action == "off":
        vals.pop("PASSKEY_HASH", None)
        msg = "✅ Passkey lock removed."
    else:
        if args.passkey_stdin:
            pk = sys.stdin.readline().strip()
        else:
            print("The bot will ask for this passkey each day (and after /logout). It is case-sensitive.")
            pk = ask_passkey()
        if not pk:
            print("❌ No passkey set.")
            return 1
        vals["PASSKEY_HASH"] = hash_passkey(pk)
        msg = f"✅ Passkey set (only its hash is saved). The bot locks every day at {hour:02d}:00."
    if args.hour is not None:
        if not 0 <= args.hour <= 23:
            print("❌ --hour must be 0-23.")
            return 1
        vals["LOCK_HOUR"] = str(args.hour)
    write_env(vals)
    print(msg)
    if service.plist_path().exists():
        service.restart()
        print("🔄 Restarted the bridge." + (" Send your passkey to the bot to unlock it." if args.action == "set" else ""))
    return 0


def cmd_users(args: argparse.Namespace) -> int:
    import getpass
    import secrets
    import shlex

    from . import service
    from .config import parse_nodes
    from .setup_wizard import read_env, write_env

    vals = read_env()
    if not vals.get("TELEGRAM_BOT_TOKEN"):
        print("No config yet: run `agent-bridge setup` first.")
        return 1
    if vals.get("BRIDGE_ROLE", "").lower() == "node":
        print("This account is a node: add and list accounts in the hub's account.")
        return 1
    me = vals.get("BRIDGE_NAME") or getpass.getuser()
    my_port = int(vals.get("WEB_PORT") or 8765)
    nodes = dict(parse_nodes(vals.get("BRIDGE_NODES", "")))
    token = vals.get("RELAY_TOKEN", "")

    if args.action == "list":
        print(f"👤 {me} (hub, port {my_port}, this account)")
        for name, port in nodes.items():
            info = _ping(port, token) if token else None
            state = "offline" if not info else "on screen" if info.get("console") else "running"
            print(f"👤 {name} (node, port {port}): {state}")
        if not nodes:
            print("No other accounts. Add one: agent-bridge users add <name>")
        return 0

    name = (args.name or "").strip()
    if not name or ":" in name or "," in name:
        print("❌ Give the account a simple name, e.g. `agent-bridge users add as-personal`.")
        return 1
    if args.action == "remove":
        if nodes.pop(name, None) is None:
            print(f"No account named {name!r}.")
            return 1
    else:
        if name == me or name in nodes:
            print(f"❌ {name!r} is already set up.")
            return 1
        port = args.port or max([my_port, *nodes.values()]) + 1
        if port == my_port or port in nodes.values():
            print(f"❌ Port {port} is already used by another account.")
            return 1
        nodes[name] = port
        token = token or secrets.token_urlsafe(32)
        vals["RELAY_TOKEN"] = token
    vals["BRIDGE_NODES"] = ",".join(f"{n}:{p}" for n, p in nodes.items())
    write_env(vals)
    if service.plist_path().exists():
        service.restart()
        print("🔄 Restarted the bridge.")
    if args.action == "remove":
        print(f"✅ Removed {name}. Uninstall the bridge in that account with `agent-bridge uninstall` there.")
        return 0
    cmd = ["uv", "run", "agent-bridge", "setup", "--non-interactive", "--node", "--name", name,
           "--port", str(nodes[name]), "--relay-token", token, "--token", vals["TELEGRAM_BOT_TOKEN"],
           "--user-id", vals.get("ALLOWED_USER_ID", ""), "--projects-root", "~/Desktop/projects"]
    print(f"""✅ Added {name} (port {nodes[name]}). Now, in the {name} macOS account:
  1. Log in to it (fast user switching keeps this account running).
  2. Clone Agent Bridge there and install it:
       git clone https://github.com/Ankitsaroj94/agent-bridge.git && cd agent-bridge && uv sync
  3. Set it up as a node (this line holds your bot token: don't share it):
       {shlex.join(cmd)}
  4. uv run agent-bridge install   (and `claude` once to log in; `agent-bridge hooks install` is optional)
Then in Telegram: /user → {name}.""")
    return 0


def cmd_doctor(_: argparse.Namespace) -> int:
    from .doctor import run

    return run()


def cmd_run(_: argparse.Namespace) -> int:
    from .bot import main as bot_main

    bot_main()
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="agent-bridge",
        description="Control Claude Code, Cursor and your Mac from Telegram.",
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--version", action="version", version=f"agent-bridge {__version__}")
    sub = p.add_subparsers(dest="command", metavar="command")

    s = sub.add_parser("setup", help="create or update ~/.agent-bridge/.env")
    s.add_argument("--token", help="Telegram bot token from @BotFather")
    s.add_argument("--user-id", help="your numeric Telegram user id (detected if omitted)")
    s.add_argument("--projects-root", help="folder with your git projects")
    s.add_argument("--non-interactive", action="store_true", help="fail instead of asking")
    s.add_argument("--node", action="store_true", help="this account is a node of a hub in another macOS account")
    s.add_argument("--name", help="node: this account's name in /user")
    s.add_argument("--port", type=int, help="node: web port for this account (not the hub's)")
    s.add_argument("--relay-token", help="node: RELAY_TOKEN from the hub's `agent-bridge users add`")
    s.set_defaults(fn=cmd_setup)

    sub.add_parser("run", help="run the bot in the foreground").set_defaults(fn=cmd_run)
    sub.add_parser("install", help="install + start the background service").set_defaults(fn=cmd_install)
    u = sub.add_parser("uninstall", help="remove the background service")
    u.add_argument("--hooks", action="store_true", help="also remove the Claude Code / Cursor hooks")
    u.add_argument("--purge", action="store_true", help="also remove hooks and ~/.agent-bridge (config, logs)")
    u.set_defaults(fn=cmd_uninstall)
    for action in ("start", "stop", "restart"):
        sub.add_parser(action, help=f"{action} the background service").set_defaults(
            fn=lambda _a, act=action: _service_cmd(act))
    sub.add_parser("status", help="is the service running, are hooks installed").set_defaults(fn=cmd_status)
    lg = sub.add_parser("logs", help="show the log")
    lg.add_argument("-f", "--follow", action="store_true")
    lg.add_argument("-n", "--lines", type=int, default=60)
    lg.set_defaults(fn=cmd_logs)
    h = sub.add_parser("hooks", help="report Claude Code / Cursor sessions started on the Mac")
    h.add_argument("action", choices=["install", "remove", "status"])
    h.set_defaults(fn=cmd_hooks)
    sub.add_parser("doctor", help="check the setup and show fixes").set_defaults(fn=cmd_doctor)
    pk = sub.add_parser("passkey", help="passkey the bot asks for each day (daily lock + fresh sessions)")
    pk.add_argument("action", nargs="?", choices=["set", "off", "status"], default="status")
    pk.add_argument("--hour", type=int, help="hour (0-23) of the daily reset, default 5")
    pk.add_argument("--passkey-stdin", action="store_true", help="read the passkey from stdin (scripts)")
    pk.set_defaults(fn=cmd_passkey)
    us = sub.add_parser("users", help="other macOS accounts on this Mac that /user can switch to")
    us.add_argument("action", nargs="?", choices=["list", "add", "remove"], default="list")
    us.add_argument("name", nargs="?", help="the account's name in /user (e.g. its macOS user name)")
    us.add_argument("--port", type=int, help="web port for that account (default: next free one)")
    us.set_defaults(fn=cmd_users)
    return p


def main(argv: list[str] | None = None) -> None:
    if sys.platform != "darwin":
        print("Agent Bridge runs on macOS only.", file=sys.stderr)
        sys.exit(1)
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    args = build_parser().parse_args(argv)
    if not args.command:  # backwards compatible: plain `agent-bridge` runs the bot
        args.fn = cmd_run
    sys.exit(args.fn(args))


if __name__ == "__main__":
    main()
