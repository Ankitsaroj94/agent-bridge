"""Background service (macOS launchd LaunchAgent): install, start/stop, status.

launchd starts .venv/bin/AgentBridge: a copy of the venv's Python, re-signed (ad-hoc) with its own
identifier. macOS privacy permissions (Screen Recording, Accessibility, Camera, Full Disk Access)
are then granted to "AgentBridge" only, not to a shared python3 or to caffeinate/uv.
The signature is deterministic, so reinstalling keeps those permissions.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

from .config import CONFIG_DIR, ENV_FILE

ROOT = Path(__file__).resolve().parents[2]  # the repository checkout
VENV_BIN = ROOT / ".venv" / "bin"
BINARY = VENV_BIN / "AgentBridge"
LOG_FILE = CONFIG_DIR / "bridge.log"
DEFAULT_LABEL = "io.github.agent-bridge"


def _env() -> dict[str, str]:
    vals = {k: v for k, v in dotenv_values(ENV_FILE).items() if v} if ENV_FILE.exists() else {}
    return {**vals, **{k: v for k, v in os.environ.items() if k in ("SERVICE_LABEL", "SIGN_ID")}}


def label() -> str:
    return _env().get("SERVICE_LABEL", DEFAULT_LABEL)


def sign_id() -> str:
    return _env().get("SIGN_ID", label())


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{label()}.plist"


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, check=False)


@dataclass
class Status:
    installed: bool
    loaded: bool
    running: bool
    pid: int | None
    last_exit: str | None


def status() -> Status:
    out = _launchctl("print", f"{_domain()}/{label()}")
    loaded = out.returncode == 0
    pid = None
    last_exit = None
    running = False
    for line in out.stdout.splitlines():
        line = line.strip()
        if line.startswith("pid = "):
            pid = int(line.split("=")[1])
        elif line.startswith("state = "):
            running = running or line.endswith("running")
        elif line.startswith("last exit code = "):
            last_exit = line.split("=", 1)[1].strip()
    return Status(plist_path().exists(), loaded, running and pid is not None, pid, last_exit)


def build_binary() -> bool:
    """(Re)creates the signed AgentBridge binary. Returns True if it changed (permissions must be granted again)."""
    real = (VENV_BIN / "python").resolve()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td) / "AgentBridge"
        shutil.copy2(real, tmp)
        subprocess.run(["codesign", "--force", "--sign", "-", "--identifier", sign_id(), str(tmp)],
                       capture_output=True, check=True)
        if BINARY.exists() and BINARY.read_bytes() == tmp.read_bytes():
            return False
        shutil.move(str(tmp), BINARY)
        return True


def write_plist() -> Path:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    p = plist_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "Label": label(),
        "ProgramArguments": [str(BINARY), "-m", "agent_bridge.bot"],
        "WorkingDirectory": str(ROOT),
        "EnvironmentVariables": {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(Path.home())},
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 15,
        "StandardOutPath": str(LOG_FILE),
        "StandardErrorPath": str(LOG_FILE),
    }
    with p.open("wb") as fh:
        plistlib.dump(data, fh)
    return p


def stop(wait: float = 10) -> None:
    _launchctl("bootout", f"{_domain()}/{label()}")
    end = time.monotonic() + wait  # bootout is asynchronous: wait until the old job is gone
    while time.monotonic() < end and status().loaded:
        time.sleep(0.5)


def start() -> subprocess.CompletedProcess:
    if status().loaded:
        return _launchctl("kickstart", f"{_domain()}/{label()}")
    return _launchctl("bootstrap", _domain(), str(plist_path()))


def restart() -> subprocess.CompletedProcess:
    if status().loaded:
        return _launchctl("kickstart", "-k", f"{_domain()}/{label()}")
    return start()


def install() -> tuple[bool, subprocess.CompletedProcess]:
    """Build the binary, write the LaunchAgent and (re)start it. Returns (binary_changed, launchctl result)."""
    changed = build_binary()
    stop()
    write_plist()
    res = _launchctl("bootstrap", _domain(), str(plist_path()))
    return changed, res


def uninstall() -> None:
    stop()
    plist_path().unlink(missing_ok=True)
