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

    return run(args.token, args.user_id, args.projects_root, interactive=not args.non_interactive)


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
