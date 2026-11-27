"""Projects: a project is a named sub folder of target/ holding its snippets."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import media
from .paths import target_dir

LOG_NAME = "snippets.json"
_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def sanitize_name(name: str) -> str:
    name = _INVALID.sub("_", name).strip().rstrip(". ")
    if name.upper() in _RESERVED:
        name = f"_{name}"
    return name[:100]


def list_projects() -> list[str]:
    root = target_dir()
    if not root.is_dir():
        return []
    return sorted((p.name for p in root.iterdir() if p.is_dir()), key=str.lower)


@dataclass
class SnippetCapture:
    """Tracks an in-progress snippet. Starting goes back `preroll_ms` from the
    current play position, because you often only know you want something
    after you've heard it."""

    preroll_ms: int = 5000
    start_ms: int | None = None
    source: Path | None = None

    @property
    def active(self) -> bool:
        return self.start_ms is not None

    def begin(self, source: Path, position_ms: int) -> int:
        self.source = source
        self.start_ms = max(0, int(position_ms) - self.preroll_ms)
        return self.start_ms

    def finish(self, position_ms: int) -> tuple[Path, int, int]:
        if self.start_ms is None or self.source is None:
            raise RuntimeError("No snippet in progress")
        start, source = self.start_ms, self.source
        self.cancel()
        end = int(position_ms)
        if end - start < 100:
            raise ValueError("Snippet end is before (or at) its start - did you seek backwards?")
        return source, start, end

    def cancel(self) -> None:
        self.start_ms = None
        self.source = None


@dataclass
class Project:
    name: str
    folder: Path = field(init=False)

    def __post_init__(self) -> None:
        self.folder = target_dir() / self.name

    @classmethod
    def create_or_open(cls, name: str) -> "Project":
        clean = sanitize_name(name)
        if not clean:
            raise ValueError("Please enter a valid project name")
        project = cls(clean)
        project.folder.mkdir(parents=True, exist_ok=True)
        return project

    def exists(self) -> bool:
        return self.folder.is_dir()

    @property
    def log_path(self) -> Path:
        return self.folder / LOG_NAME

    def snippet_files(self) -> list[Path]:
        if not self.folder.is_dir():
            return []
        return sorted(p for p in self.folder.iterdir() if p.is_file() and media.is_media(p))

    def next_index(self) -> int:
        highest = 0
        for p in self.snippet_files():
            head = p.name.split("_", 1)[0]
            if head.isdigit():
                highest = max(highest, int(head))
        return highest + 1

    def new_job(self, source: Path, start_ms: int, end_ms: int, reserved: int = 0) -> media.SnippetJob:
        """`reserved` = snippets already queued but not yet written to disk."""
        name = media.snippet_filename(self.next_index() + reserved, source, start_ms, end_ms)
        return media.SnippetJob(source, start_ms, end_ms, self.folder / name)

    def log_snippet(self, job: media.SnippetJob, written: Path) -> None:
        entries = []
        if self.log_path.is_file():
            try:
                entries = json.loads(self.log_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                entries = []
        entries.append({
            "file": written.name,
            "source": job.source.name,
            "start": media.format_time(job.start_ms, with_ms=True),
            "end": media.format_time(job.end_ms, with_ms=True),
            "start_ms": job.start_ms,
            "end_ms": job.end_ms,
            "created": datetime.now().isoformat(timespec="seconds"),
        })
        self.log_path.write_text(json.dumps(entries, indent=2), encoding="utf-8")
