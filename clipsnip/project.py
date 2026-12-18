"""Projects and workflow stages.

A project is a named sub folder of target/. Files move through the stages:

    source/  --(1. Split)-->  target/<project>/split/  --(2. Clip)-->  target/<project>/clipped/

Stage 3, Loop, takes a file from any of those folders (or elsewhere) and writes to
target/<project>/looped/.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Iterable

from . import media
from .paths import source_dir, target_dir

LOG_NAME = "workflow.json"
MIN_LENGTH_MS = 100
_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


@dataclass(frozen=True)
class Stage:
    number: int
    key: str
    title: str
    folder: str          # output sub folder of the project
    description: str


SPLIT = Stage(1, "split", "Split", "split",
              "Pick a source file, go to the point you want and split it into two files.")
CLIP = Stage(2, "clip", "Clip", "clipped",
             "Pick a split file, set where it should start and end, and save the clip.")
LOOP = Stage(3, "loop", "Loop", "looped",
             "Pick any file, mark the part to repeat, and save it as a loop.")
STAGES = (SPLIT, CLIP, LOOP)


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


def check_split(at_ms: int, duration_ms: int) -> None:
    if at_ms < MIN_LENGTH_MS or (duration_ms > 0 and at_ms > duration_ms - MIN_LENGTH_MS):
        raise ValueError("Move away from the very start or end of the file to split it")


def check_clip(start_ms: int, end_ms: int) -> None:
    if end_ms - start_ms < MIN_LENGTH_MS:
        raise ValueError("The end must be after the start")


def media_files(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted((p for p in folder.iterdir() if p.is_file() and media.is_media(p)),
                  key=lambda p: p.name.lower())


def unique_outputs(folder: Path, stems: list[str], ext: str, taken: Iterable[str] = ()) -> list[Path]:
    """Output paths for `stems` that clash with nothing in `folder` (any extension,
    since a cut may fall back to .mp4/.wav) nor with `taken` (lower-case paths
    without extension, for jobs still queued)."""
    used = {str(p.with_suffix("")).lower() for p in folder.iterdir()} if folder.is_dir() else set()
    used |= set(taken)
    n = 1
    while True:
        suffix = "" if n == 1 else f" ({n})"
        paths = [folder / f"{stem}{suffix}{ext}" for stem in stems]
        if not any(str(p.with_suffix("")).lower() in used for p in paths):
            return paths
        n += 1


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
        project.ensure_folders()
        return project

    def ensure_folders(self) -> None:
        for stage in STAGES:
            self.output_dir(stage).mkdir(parents=True, exist_ok=True)

    def exists(self) -> bool:
        return self.folder.is_dir()

    @property
    def log_path(self) -> Path:
        return self.folder / LOG_NAME

    def input_dir(self, stage: Stage) -> Path:
        """Each stage works on the files the previous stage produced."""
        return source_dir() if stage.number == 1 else self.output_dir(STAGES[stage.number - 2])

    def output_dir(self, stage: Stage) -> Path:
        return self.folder / stage.folder

    def output_files(self, stage: Stage) -> list[Path]:
        return media_files(self.output_dir(stage))

    def split_jobs(self, source: Path, at_ms: int, taken: Iterable[str] = ()) -> list[media.CutJob]:
        stem = media.safe_stem(source)
        first, second = unique_outputs(self.output_dir(SPLIT), [f"{stem}_part1", f"{stem}_part2"],
                                       source.suffix.lower(), taken)
        return [media.CutJob(source, 0, at_ms, first), media.CutJob(source, at_ms, None, second)]

    def clip_job(self, source: Path, start_ms: int, end_ms: int | None,
                 taken: Iterable[str] = ()) -> media.CutJob:
        """end_ms None = keep everything up to the end of the file."""
        (out,) = unique_outputs(self.output_dir(CLIP), [media.safe_stem(source)], source.suffix.lower(), taken)
        return media.CutJob(source, start_ms, end_ms, out)

    def loop_inputs(self) -> list[Path]:
        """Files offered for looping: the most finished ones first."""
        return self.output_files(CLIP) + self.output_files(SPLIT) + media_files(source_dir())

    def loop_job(self, source: Path, start_ms: int, end_ms: int | None, count: int, gap_ms: int,
                 taken: Iterable[str] = ()) -> media.LoopJob:
        (out,) = unique_outputs(self.output_dir(LOOP), [f"{media.safe_stem(source)}_loop"],
                                source.suffix.lower(), taken)
        return media.LoopJob(source, start_ms, end_ms, count, gap_ms, out)

    def auto_jobs(self, stage: Stage, source: Path, sections: list[tuple[int, int | None]],
                  taken: Iterable[str] = ()) -> list[media.CutJob]:
        """One job per section, written to the stage's output folder."""
        label = "part" if stage == SPLIT else "clip"
        stems = [f"{media.safe_stem(source)}_{label}{i}" for i in range(1, len(sections) + 1)]
        outputs = unique_outputs(self.output_dir(stage), stems, source.suffix.lower(), taken)
        return [media.CutJob(source, start, end, out) for (start, end), out in zip(sections, outputs)]

    def log(self, stage: Stage, jobs: list[media.CutJob] | list[media.LoopJob], written: list[Path],
            auto: dict | None = None) -> None:
        """`auto` holds the quiet settings when the cuts were found automatically."""
        entries = []
        if self.log_path.is_file():
            try:
                entries = json.loads(self.log_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                entries = []
        entry: dict = {"stage": stage.key, "source": jobs[0].source.name,
                       "files": [p.name for p in written]}
        if auto is not None:
            entry["auto"] = auto
            entry["sections"] = [{"start_ms": j.start_ms, "end_ms": j.end_ms} for j in jobs]
        elif stage == SPLIT:
            entry["split_at"] = media.format_time(jobs[0].end_ms, with_ms=True)
            entry["split_at_ms"] = jobs[0].end_ms
        else:
            job = jobs[0]
            entry["start"] = media.format_time(job.start_ms, with_ms=True)
            entry["end"] = "end of file" if job.end_ms is None else media.format_time(job.end_ms, with_ms=True)
            entry["start_ms"], entry["end_ms"] = job.start_ms, job.end_ms
            if stage == LOOP:
                entry["loops"], entry["pause_ms"] = job.count, job.gap_ms
        entry["created"] = datetime.now().isoformat(timespec="seconds")
        entries.append(entry)
        self.log_path.write_text(json.dumps(entries, indent=2), encoding="utf-8")
