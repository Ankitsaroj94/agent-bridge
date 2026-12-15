"""Live screen frames for the remote viewer: one ffmpeg process shared by every viewer."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import shutil
import tempfile
import time
from pathlib import Path

log = logging.getLogger(__name__)

PRESETS = {  # name: (width px, jpeg q: 2 best .. 31 worst)
    "low": (960, 11),
    "med": (1280, 7),
    "high": (1728, 4),
}
IDLE_STOP_S = 15


def ffmpeg_bin() -> str | None:
    return shutil.which("ffmpeg") or next(
        (p for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", str(Path.home() / ".local/bin/ffmpeg"))
         if Path(p).exists()),
        None,
    )


async def _avf_devices(ff: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        ff, "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", "",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await proc.communicate()
    return out.decode(errors="replace")


async def avf_index(ff: str, pattern: str) -> str | None:
    """Index of the first AVFoundation video device whose name matches pattern."""
    video = (await _avf_devices(ff)).split("audio devices")[0]
    m = re.search(r"\[(\d+)\] " + pattern, video)
    return m.group(1) if m else None


def display_asleep() -> bool:
    try:
        import Quartz as Q

        return bool(Q.CGDisplayIsAsleep(Q.CGMainDisplayID()))
    except Exception:  # noqa: BLE001
        return False


async def wake_display(seconds: int = 5) -> bool:
    """Wake the display (like touching the trackpad). Returns True if it was asleep."""
    if not display_asleep():
        return False
    p = await asyncio.create_subprocess_exec("caffeinate", "-u", "-t", str(seconds))
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(p.wait(), 0.1)
    await asyncio.sleep(1.0)  # give AVFoundation a moment to list the screen again
    return True


class ScreenStreamer:
    def __init__(self, fps: int = 8):
        self.fps = max(1, min(fps, 30))
        self.preset = "med"
        self.frame: bytes | None = None
        self.frame_no = 0
        self.frame_at = 0.0
        self.viewers = 0
        self._cond = asyncio.Condition()
        self._task: asyncio.Task | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._idle_since = 0.0
        self._reaper: asyncio.Task | None = None
        self.error: str | None = None

    # ----- viewer lifecycle -----
    async def join(self) -> None:
        self.viewers += 1
        if self.viewers == 1:
            await wake_display()
        self._ensure_running()

    def leave(self) -> None:
        self.viewers = max(0, self.viewers - 1)
        if self.viewers == 0:
            self._idle_since = time.monotonic()
            if not self._reaper or self._reaper.done():
                self._reaper = asyncio.create_task(self._reap())

    async def _reap(self) -> None:
        await asyncio.sleep(IDLE_STOP_S)
        if self.viewers == 0 and time.monotonic() - self._idle_since >= IDLE_STOP_S - 0.5:
            await self.stop()

    def set_preset(self, name: str) -> None:
        if name in PRESETS and name != self.preset:
            self.preset = name
            if self._task and not self._task.done():
                self._task.cancel()
                self._task = None
                self._ensure_running()

    def _ensure_running(self) -> None:
        if not self._task or self._task.done():
            self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        self._task = None
        self.frame = None

    # ----- frames -----
    async def next_frame(self, after: int, timeout: float = 10.0) -> tuple[int, bytes] | None:
        async with self._cond:
            try:
                await asyncio.wait_for(
                    self._cond.wait_for(lambda: self.frame_no > after and self.frame is not None), timeout
                )
            except TimeoutError:
                return None
            assert self.frame is not None
            return self.frame_no, self.frame

    async def _publish(self, jpeg: bytes) -> None:
        async with self._cond:
            self.frame = jpeg
            self.frame_no += 1
            self.frame_at = time.monotonic()
            self._cond.notify_all()

    async def _run(self) -> None:
        # Keep the display awake while anyone is watching (an asleep display can't be captured).
        awake = await asyncio.create_subprocess_exec("caffeinate", "-d")
        try:
            ff = ffmpeg_bin()
            while True:
                # The screen device disappears while the display sleeps, so look it up every round.
                idx = await avf_index(ff, r"Capture screen 0") if ff else None
                if ff and idx is not None:
                    got = await self._run_ffmpeg(ff, idx)
                    await self._kill()
                    if got:
                        await asyncio.sleep(0.5)
                        continue
                # No ffmpeg / no screen device: slow screenshots for a while, then try ffmpeg again.
                await self._run_screencapture(seconds=8 if ff else 3600)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.exception("screen streamer crashed")
            self.error = str(e)
        finally:
            await self._kill()
            with contextlib.suppress(ProcessLookupError):
                awake.terminate()

    async def _run_ffmpeg(self, ff: str, idx: str) -> bool:
        """Streams until ffmpeg exits; True if it produced frames (worth restarting)."""
        width, q = PRESETS[self.preset]
        args = [
            ff, "-hide_banner", "-loglevel", "error",
            "-f", "avfoundation", "-capture_cursor", "1", "-capture_mouse_clicks", "1",
            "-pixel_format", "nv12", "-framerate", str(self.fps), "-i", f"{idx}:none",
            "-vf", f"fps={self.fps},scale={width}:-2", "-f", "image2pipe", "-c:v", "mjpeg", "-q:v", str(q),
            "pipe:1",
        ]
        self._proc = await asyncio.create_subprocess_exec(
            *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        assert self._proc.stdout
        buf = bytearray()
        got_any = False
        while True:
            chunk = await self._proc.stdout.read(256 * 1024)
            if not chunk:
                break
            buf += chunk
            while True:  # ffmpeg writes whole JPEGs back to back: SOI ... EOI
                start = buf.find(b"\xff\xd8")
                end = buf.find(b"\xff\xd9", start + 2) if start >= 0 else -1
                if start < 0 or end < 0:
                    break
                await self._publish(bytes(buf[start : end + 2]))
                got_any = True
                del buf[: end + 2]
            if len(buf) > 20 * 1024 * 1024:
                buf.clear()
        err = b""
        if self._proc.stderr:
            with contextlib.suppress(Exception):
                err = await asyncio.wait_for(self._proc.stderr.read(), 2)
        self.error = err.decode(errors="replace").strip()[-500:] or None
        log.warning("ffmpeg screen capture ended (frames=%s): %s", got_any, self.error)
        return got_any

    async def _run_screencapture(self, seconds: float) -> None:
        width, _ = PRESETS[self.preset]
        end = time.monotonic() + seconds
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "s.jpg"
            while time.monotonic() < end:
                t0 = time.monotonic()
                p = await asyncio.create_subprocess_exec("screencapture", "-x", "-C", "-t", "jpg", str(out))
                await p.wait()
                if p.returncode == 0 and out.exists():
                    sp = await asyncio.create_subprocess_exec(
                        "sips", "--resampleWidth", str(width), str(out),
                        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                    )
                    await sp.wait()
                    await self._publish(out.read_bytes())
                else:
                    self.error = "screencapture failed: grant Screen Recording permission"
                    await asyncio.sleep(3)
                await asyncio.sleep(max(0.0, 0.5 - (time.monotonic() - t0)))

    async def _kill(self) -> None:
        p, self._proc = self._proc, None
        if p and p.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                p.terminate()
            with contextlib.suppress(Exception):
                await asyncio.wait_for(p.wait(), 3)
            if p.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    p.kill()
