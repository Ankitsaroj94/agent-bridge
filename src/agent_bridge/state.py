"""Bot-wide state shared by the command handlers, the menus and the web server."""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import TYPE_CHECKING

from .config import CONFIG_DIR, Settings, discover_projects
from .local_sessions import LocalMonitor
from .screen import ScreenStreamer
from .session import ProjectSession
from .shares import ShareRegistry
from .telegram_ui import Messenger, Prompter, esc

if TYPE_CHECKING:
    from .cursor_runner import Family
    from .webserver import WebServer

log = logging.getLogger(__name__)
PREFS_FILE = CONFIG_DIR / "prefs.json"

CLAUDE_MODELS = [
    ("Auto: Haiku for chat, Opus for work", None),
    ("Opus 5.5", "claude-opus-5-5"),
    ("Sonnet 5.5", "claude-sonnet-5-5"),
    ("Haiku 5.5", "claude-haiku-5-5"),
    ("Fable 5.2", "claude-fable-5-2"),
]


class BridgeState:
    def __init__(self, settings: Settings):
        self.s = settings
        self.mode = "ask"  # ask | edits | yolo
        self.engine = "claude"  # claude: Claude orchestrates (may delegate to Cursor) | cursor: Cursor does tasks directly
        self.model: str | None = None  # Claude model (None = auto)
        self.cursor_model: str | None = settings.cursor_model  # Cursor model id (None = Cursor's default)
        self.cursor_label: str = settings.cursor_model or "Auto"
        self.cursor_recent: list[tuple[str, str]] = []  # recently picked (id, label)
        self.cursor_catalog: list[Family] = []
        self.cursor_catalog_at = 0.0
        self.project: str | None = None
        self.projects: dict[str, Path] = {}
        self.custom: dict[str, Path] = {}  # folders picked with /browse or /use <path>
        self.browse_dir: Path = Path.home()
        self.browse_entries: list[str] = []
        self.browse_page = 0
        self.file_target: Path | None = None  # file picked in the browser / inbox (file-action menu)
        self.file_back = "browse"  # where the file-action menu's Back goes
        self.app_list: list[str] = []  # index -> app name for the Apps buttons
        self.inbox_list: list[str] = []  # index -> path for the Inbox buttons
        self.attachments: list[Path] = []  # files received from the phone, added to the next task
        self.project_list: list[str] = []
        self.sessions: dict[str, ProjectSession] = {}
        self.prompter = Prompter()
        self.messenger: Messenger | None = None
        self.shares = ShareRegistry(CONFIG_DIR / "shares.json")
        self.streamer = ScreenStreamer(settings.remote_fps)
        self.web: WebServer | None = None
        self.monitor = LocalMonitor(settings.projects_root, self.prompter)
        self.prefs_file = PREFS_FILE
        self.load_prefs()

    # ---------- remembered choices (survive restarts) ----------
    def load_prefs(self) -> None:
        try:
            p = json.loads(self.prefs_file.read_text())
        except (OSError, ValueError):
            return
        if p.get("engine") in ("claude", "cursor"):
            self.engine = p["engine"]
        if p.get("model") is None or p.get("model") in {mid for _, mid in CLAUDE_MODELS}:
            self.model = p.get("model")
        if p.get("cursor_model"):
            self.cursor_model = p["cursor_model"]
            self.cursor_label = p.get("cursor_label") or p["cursor_model"]
        self.cursor_recent = [tuple(r) for r in p.get("cursor_recent", []) if len(r) == 2][:4]

    def save_prefs(self) -> None:
        data = {
            "engine": self.engine,
            "model": self.model,
            "cursor_model": self.cursor_model,
            "cursor_label": self.cursor_label,
            "cursor_recent": self.cursor_recent,
        }
        try:
            self.prefs_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.prefs_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, indent=1))
            os.chmod(tmp, 0o600)
            tmp.replace(self.prefs_file)
        except OSError as e:
            log.warning("could not save %s: %s", self.prefs_file, e)

    @property
    def yolo(self) -> bool:
        return self.mode == "yolo"

    @yolo.setter
    def yolo(self, on: bool) -> None:
        self.mode = "yolo" if on else "ask"

    def engine_label(self) -> str:
        if self.engine == "cursor":
            return f"🟣 Cursor · {self.cursor_label}"
        label = next((lbl for lbl, mid in CLAUDE_MODELS if mid == self.model), self.model or "Auto")
        return f"🟠 Claude · {label}"

    @property
    def cwd(self) -> Path:
        """Current project folder, or home."""
        return self.projects.get(self.project or "", Path.home())

    def refresh_projects(self) -> None:
        self.projects = {**discover_projects(self.s.projects_root), **self.custom}
        self.project_list = sorted(self.projects)

    def add_folder(self, path: Path) -> str:
        """Register any folder on the Mac as a workspace; returns its display name."""
        path = path.expanduser().resolve()
        home = Path.home()
        try:
            name = "~/" + str(path.relative_to(home)) if path != home else "~"
        except ValueError:
            name = str(path)
        for n, p in {**discover_projects(self.s.projects_root)}.items():
            if p.resolve() == path:
                name = n
        self.custom[name] = path
        self.refresh_projects()
        return name

    def match(self, query: str) -> list[str]:
        q = query.lower().strip()
        exact = [n for n in self.project_list if n.lower() == q or Path(n).name.lower() == q]
        return exact or [n for n in self.project_list if q in n.lower()]

    def session(self, name: str) -> ProjectSession:
        if name not in self.sessions:
            assert self.messenger
            self.sessions[name] = ProjectSession(
                name, self.projects[name], self.s, self.messenger, self.prompter, self
            )
        return self.sessions[name]

    async def select_project(self, name: str) -> None:
        self.project = name
        s = self.session(name)
        note = " (session already open, so follow-ups continue it)" if s.client else ""
        assert self.messenger
        await self.messenger.send(f"📁 Project: <b>{esc(name)}</b>{note}\nSend me a task.")
