"""Mac controls used by the Telegram menus. Each returns a short HTML-safe status text or a file."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import socket
import tempfile
import time
from pathlib import Path

import psutil

from . import input_events as ie
from .config import console_user, on_console, tailscale_ip
from .files import human_size
from .screen import avf_index, display_asleep, ffmpeg_bin, wake_display
from .telegram_ui import esc

TMP = Path(tempfile.gettempdir()) / "agent-bridge"


async def run(*argv: str, stdin: bytes | None = None, timeout: float = 20) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(stdin), timeout)
    except TimeoutError:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
        return -1, "timed out"
    return proc.returncode or 0, out.decode(errors="replace").strip()


def as_str(s: str) -> str:
    """Quote a Python string as an AppleScript string literal."""
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


async def osa(script: str, timeout: float = 20) -> tuple[int, str]:
    return await run("osascript", "-e", script, timeout=timeout)


def _tmp(name: str) -> Path:
    TMP.mkdir(parents=True, exist_ok=True)
    return TMP / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.jpg"


def _result(code: int, ok: str, out: str) -> str:
    return ok if code == 0 else f"❌ {esc(out[-400:] or 'failed')}"


def off_screen_note() -> str | None:
    """Why the screen can't be used from this account (another Mac user is on the screen), or None."""
    if on_console():
        return None
    who = console_user() or "the login window"
    return (f"🖥 This Mac account isn't on the screen right now ({esc(who)} is). Screenshots, the live screen "
            "and input only work for the account on the screen.")


# ---------- screen & media ----------
async def screenshot() -> Path | str:
    if note := off_screen_note():
        return note
    await wake_display()  # an asleep display would give a black image
    out = _tmp("screen")
    code, _ = await run("screencapture", "-x", "-m", "-t", "jpg", str(out))
    if code != 0 or not out.exists() or out.stat().st_size == 0:
        return "❌ Screenshot failed. Give the bridge the Screen Recording permission (/perm)."
    return out


async def volume_info() -> str:
    code, out = await osa("set s to get volume settings\nreturn (output volume of s as text) & \",\" & (output muted of s as text)")
    if code != 0 or "," not in out:
        return "?"
    vol, muted = out.split(",", 1)
    return f"{vol}%" + (" (muted)" if muted.strip() == "true" else "")


async def set_volume(level: int) -> str:
    level = max(0, min(100, level))
    code, out = await osa(f"set volume output volume {level} without output muted")
    return _result(code, f"🔊 Volume {level}%", out)


async def change_volume(delta: int) -> str:
    _, out = await osa("output volume of (get volume settings)")
    try:
        cur = int(out)
    except ValueError:
        cur = 50
    return await set_volume(cur + delta)


async def toggle_mute() -> str:
    code, out = await osa(
        "set m to not (output muted of (get volume settings))\nset volume output muted m\nreturn m as text"
    )
    return _result(code, "🔇 Muted" if out == "true" else "🔊 Unmuted", out)


async def media(key: str) -> str:
    if not ie.has_accessibility():
        return "⛔ Media and brightness keys need the Accessibility permission (/perm)."
    await asyncio.to_thread(ie.media_key, key)
    return {
        "play": "⏯ Play/pause", "next": "⏭ Next", "prev": "⏮ Previous",
        "bright_up": "🔆 Brighter", "bright_down": "🔅 Dimmer",
    }.get(key, "✅ Done")


async def open_url(url: str) -> str:
    url = url.strip()
    if not re.match(r"^[a-z][a-z0-9+.-]*://", url, re.IGNORECASE):
        url = "https://" + url
    code, out = await run("open", url)
    return _result(code, f"🌐 Opened {esc(url)}", out)


async def open_app(name: str) -> str:
    code, out = await run("open", "-a", name.strip())
    return _result(code, f"🚀 Opened {esc(name)}", out)


async def quit_app(name: str) -> str:
    code, out = await osa(f"tell application {as_str(name)} to quit")
    return _result(code, f"✖️ Quit {esc(name)}", out)


def running_apps() -> list[str]:
    from AppKit import NSWorkspace

    apps = NSWorkspace.sharedWorkspace().runningApplications()
    names = {
        str(a.localizedName()).strip("\u200e\u200f ")
        for a in apps
        if a.activationPolicy() == 0 and a.localizedName()
    }
    return sorted(names, key=str.lower)


def frontmost_app() -> str:
    from AppKit import NSWorkspace

    app = NSWorkspace.sharedWorkspace().frontmostApplication()
    return str(app.localizedName()) if app else "?"


async def say(text: str) -> str:
    code, out = await run("say", text[:1000], timeout=120)
    return _result(code, "🗣 Said it", out)


# ---------- system ----------
def _uptime() -> str:
    s = int(time.time() - psutil.boot_time())
    d, h, m = s // 86400, s % 86400 // 3600, s % 3600 // 60
    return (f"{d}d " if d else "") + f"{h}h {m}m"


async def _wifi_name() -> str:
    _, out = await run("ipconfig", "getsummary", "en0", timeout=5)
    m = re.search(r"^\s*SSID : (.+)$", out, re.MULTILINE)
    name = m.group(1).strip() if m else ""
    return "connected (name hidden by macOS)" if not name or "redacted" in name else name


def _lan_ip() -> str:
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    return "—"


async def sysinfo() -> str:
    cpu = await asyncio.to_thread(psutil.cpu_percent, 0.5)
    vm = psutil.virtual_memory()
    disk = psutil.disk_usage("/")
    bat = psutil.sensors_battery()
    if bat:
        plug = "🔌 charging" if bat.power_plugged else "🔋 on battery"
        left = ""
        if not bat.power_plugged and bat.secsleft not in (psutil.POWER_TIME_UNLIMITED, psutil.POWER_TIME_UNKNOWN):
            left = f", {bat.secsleft // 3600}h {bat.secsleft % 3600 // 60}m left"
        battery = f"{bat.percent:.0f}% {plug}{left}"
    else:
        battery = "—"
    load = " / ".join(f"{x:.1f}" for x in os.getloadavg())
    return "\n".join([
        "📊 <b>System</b>",
        f"🔋 Battery: {battery}",
        f"🧠 CPU: {cpu:.0f}% (load {load}, {psutil.cpu_count()} cores)",
        f"💾 RAM: {human_size(vm.used)} / {human_size(vm.total)} ({vm.percent:.0f}%)",
        f"🗄 Disk: {human_size(disk.free)} free of {human_size(disk.total)}",
        f"📶 Wi-Fi: {esc(await _wifi_name())} · LAN {_lan_ip()}",
        f"🛡 Tailscale: {tailscale_ip() or 'not connected'}",
        f"⏱ Uptime: {_uptime()}",
        f"🪟 Front app: {esc(frontmost_app())}",
        f"🔊 Volume: {await volume_info()}",
    ])


def top_processes(by: str = "cpu", n: int = 10) -> list[tuple[int, str, float, int]]:
    """[(pid, name, cpu%, rss)] sorted by cpu or memory."""
    procs = list(psutil.process_iter(["pid", "name"]))
    for p in procs:
        with contextlib.suppress(psutil.Error):
            p.cpu_percent(None)
    time.sleep(0.6)
    rows = []
    for p in procs:
        with contextlib.suppress(psutil.Error):
            rows.append((p.pid, p.info["name"] or "?", p.cpu_percent(None), p.memory_info().rss))
    rows.sort(key=lambda r: r[2] if by == "cpu" else r[3], reverse=True)
    return rows[:n]


def proc_name(pid: int) -> str | None:
    try:
        return psutil.Process(pid).name()
    except psutil.Error:
        return None


def kill(pid: int, force: bool = False) -> str:
    if pid <= 1 or pid == os.getpid() or pid in {p.pid for p in psutil.Process().parents()}:
        return "⛔ Not killing that process (system or the bridge itself)."
    try:
        p = psutil.Process(pid)
        name = p.name()
        p.kill() if force else p.terminate()
    except psutil.NoSuchProcess:
        return "That process is already gone."
    except psutil.AccessDenied:
        return "⛔ Permission denied (it belongs to another user or the system)."
    return f"☠️ Sent {'SIGKILL' if force else 'SIGTERM'} to {esc(name)} ({pid})"


# ---------- power ----------
_caffeinate: asyncio.subprocess.Process | None = None


async def lock() -> str:
    if ie.has_accessibility():
        await asyncio.to_thread(ie.key, "q", ["ctrl", "cmd"])
        return "🔒 Locked"
    code, out = await run("pmset", "displaysleepnow")
    return _result(code, "🔒 Display off (locks if your Mac asks for a password right away)", out)


async def wake() -> str:
    was = await wake_display(10)
    return "☀️ Display woken (it shows the lock screen if the Mac is locked)." if was else "☀️ Display is already on."


def screen_locked() -> bool:
    try:
        import Quartz as Q

        return bool((Q.CGSessionCopyCurrentDictionary() or {}).get("CGSSessionScreenIsLocked"))
    except Exception:  # noqa: BLE001
        return False


def display_state() -> str:
    return ("🌑 asleep" if display_asleep() else "☀️ on") + (" · 🔒 locked" if screen_locked() else "")


async def display_sleep() -> str:
    code, out = await run("pmset", "displaysleepnow")
    return _result(code, "🌑 Display asleep", out)


async def sleep() -> str:
    code, out = await run("pmset", "sleepnow")
    return _result(code, "😴 Going to sleep. The bot is offline until the Mac wakes.", out)


async def restart() -> str:
    code, out = await osa('tell application "System Events" to restart')
    return _result(code, "🔄 Restarting…", out)


async def shutdown() -> str:
    code, out = await osa('tell application "System Events" to shut down')
    return _result(code, "⏻ Shutting down…", out)


def keep_awake_on() -> bool:
    return _caffeinate is not None and _caffeinate.returncode is None


async def toggle_keep_awake() -> str:
    global _caffeinate
    if keep_awake_on():
        assert _caffeinate
        _caffeinate.terminate()
        _caffeinate = None
        return "☕ Keep-awake off (display may sleep normally)."
    _caffeinate = await asyncio.create_subprocess_exec("caffeinate", "-di")
    return "☕ Keep-awake on: display and Mac stay awake."


# ---------- clipboard, camera, notifications ----------
async def clipboard_get() -> str:
    code, out = await run("pbpaste")
    if code != 0:
        return f"❌ {esc(out)}"
    if not out:
        return "📋 Clipboard is empty (or holds an image/file)."
    return f"📋 <b>Clipboard</b> ({len(out)} chars)\n<pre>{esc(out[:3500])}</pre>"


async def clipboard_set(text: str) -> str:
    code, out = await run("pbcopy", stdin=text.encode())
    return _result(code, f"📋 Copied {len(text)} chars to the Mac clipboard.", out)


async def webcam_photo() -> Path | str:
    ff = ffmpeg_bin()
    if not ff:
        return "❌ ffmpeg is not installed."
    idx = await avf_index(ff, r"(?!Capture screen)[^\n]*?(Camera|FaceTime|Webcam|Cam)")
    if idx is None:
        return "❌ No camera found."
    out = _tmp("webcam")
    code, msg = await run(
        ff, "-hide_banner", "-loglevel", "error", "-f", "avfoundation", "-framerate", "30",
        "-i", f"{idx}:none", "-vf", r"select=gte(n\,25)", "-frames:v", "1", "-y", str(out),
        timeout=20,
    )
    if code != 0 or not out.exists():
        return f"❌ Camera failed (give the bridge the Camera permission): {esc(msg[-300:])}"
    return out


async def notify(text: str) -> str:
    code, out = await osa(f'display notification {as_str(text[:500])} with title "Agent Bridge" sound name "Glass"')
    return _result(code, "🔔 Notification shown on the Mac.", out)
