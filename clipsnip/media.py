"""Media format knowledge and ffmpeg snippet extraction."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

VIDEO_EXTS = {
    ".mp4", ".m4v", ".mov", ".mkv", ".avi", ".wmv", ".webm", ".flv",
    ".mpg", ".mpeg", ".ts", ".mts", ".m2ts", ".3gp", ".ogv",
}
AUDIO_EXTS = {
    ".mp3", ".wav", ".flac", ".aac", ".m4a", ".ogg", ".oga", ".opus",
    ".wma", ".aiff", ".aif", ".ac3",
}
MEDIA_EXTS = VIDEO_EXTS | AUDIO_EXTS

_H264_AAC = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k"]

# Encoder arguments per output extension. Snippets are re-encoded (not stream
# copied) so they start exactly where requested rather than on a keyframe.
_ENCODE_ARGS: dict[str, list[str]] = {
    ".mp4": _H264_AAC + ["-movflags", "+faststart"],
    ".m4v": _H264_AAC + ["-movflags", "+faststart"],
    ".mov": _H264_AAC,
    ".mkv": _H264_AAC,
    ".flv": _H264_AAC,
    ".ts": _H264_AAC,
    ".mts": _H264_AAC,
    ".m2ts": _H264_AAC,
    ".3gp": _H264_AAC,
    ".avi": ["-c:v", "mpeg4", "-q:v", "2", "-c:a", "libmp3lame", "-q:a", "2"],
    ".mpg": ["-c:v", "mpeg2video", "-q:v", "2", "-c:a", "mp2", "-b:a", "224k"],
    ".mpeg": ["-c:v", "mpeg2video", "-q:v", "2", "-c:a", "mp2", "-b:a", "224k"],
    ".wmv": ["-c:v", "wmv2", "-q:v", "2", "-c:a", "wmav2", "-b:a", "192k"],
    ".webm": ["-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "32", "-deadline", "realtime",
              "-cpu-used", "8", "-c:a", "libopus", "-b:a", "160k"],
    ".ogv": ["-c:v", "libtheora", "-q:v", "7", "-c:a", "libvorbis", "-q:a", "6"],
    ".mp3": ["-c:a", "libmp3lame", "-q:a", "2"],
    ".wav": ["-c:a", "pcm_s16le"],
    ".flac": ["-c:a", "flac"],
    ".aac": ["-c:a", "aac", "-b:a", "192k"],
    ".m4a": ["-c:a", "aac", "-b:a", "192k"],
    ".ogg": ["-c:a", "libvorbis", "-q:a", "6"],
    ".oga": ["-c:a", "libvorbis", "-q:a", "6"],
    ".opus": ["-c:a", "libopus", "-b:a", "160k"],
    ".wma": ["-c:a", "wmav2", "-b:a", "192k"],
    ".aiff": ["-c:a", "pcm_s16be"],
    ".aif": ["-c:a", "pcm_s16be"],
    ".ac3": ["-c:a", "ac3", "-b:a", "384k"],
}


def is_media(path: Path) -> bool:
    return path.suffix.lower() in MEDIA_EXTS


def is_audio(path: Path) -> bool:
    return path.suffix.lower() in AUDIO_EXTS


def find_ffmpeg() -> str:
    """ffmpeg next to the app wins, then the bundled copy, then PATH."""
    from .paths import app_dir

    local = app_dir() / "ffmpeg.exe"
    if local.is_file():
        return str(local)
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        pass
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise FileNotFoundError("ffmpeg could not be found")


def format_time(ms: int, with_ms: bool = False) -> str:
    ms = max(0, int(ms))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, milli = divmod(rem, 1000)
    text = f"{h:d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"
    return f"{text}.{milli // 100:d}" if with_ms else text


def _file_time(ms: int) -> str:
    h, rem = divmod(max(0, int(ms)), 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, milli = divmod(rem, 1000)
    return f"{h:02d}-{m:02d}-{s:02d}.{milli // 100:d}"


def snippet_filename(index: int, source: Path, start_ms: int, end_ms: int, ext: str | None = None) -> str:
    stem = "".join(c if c.isalnum() or c in " -_." else "_" for c in source.stem).strip() or "media"
    return f"{index:03d}_{stem[:60]}_{_file_time(start_ms)}_to_{_file_time(end_ms)}{ext or source.suffix.lower()}"


@dataclass
class SnippetJob:
    source: Path
    start_ms: int
    end_ms: int
    output: Path

    @property
    def duration_ms(self) -> int:
        return self.end_ms - self.start_ms


def build_command(ffmpeg: str, job: SnippetJob) -> list[str]:
    ext = job.output.suffix.lower()
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
        "-ss", f"{job.start_ms / 1000:.3f}",
        "-i", str(job.source),
        "-t", f"{job.duration_ms / 1000:.3f}",
    ]
    if ext in AUDIO_EXTS:
        cmd += ["-vn"]  # drop embedded cover art etc.
    else:
        cmd += ["-map", "0:v:0?", "-map", "0:a:0?", "-sn", "-dn"]
    cmd += _ENCODE_ARGS.get(ext, [])
    cmd += [str(job.output)]
    return cmd


def _run(cmd: list[str]) -> subprocess.CompletedProcess:
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    return subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                          creationflags=flags, stdin=subprocess.DEVNULL)


def extract_snippet(job: SnippetJob, ffmpeg: str | None = None) -> Path:
    """Cut the snippet; returns the written file. Falls back to a universally
    supported container (mp4 for video, wav for audio) if the source's own
    container can't be written."""
    ffmpeg = ffmpeg or find_ffmpeg()
    job.output.parent.mkdir(parents=True, exist_ok=True)
    result = _run(build_command(ffmpeg, job))
    if result.returncode == 0 and job.output.is_file() and job.output.stat().st_size > 0:
        return job.output

    error = result.stderr.strip()
    if job.output.exists():
        os.remove(job.output)
    fallback_ext = ".wav" if is_audio(job.source) else ".mp4"
    if job.output.suffix.lower() != fallback_ext:
        fallback = SnippetJob(job.source, job.start_ms, job.end_ms, job.output.with_suffix(fallback_ext))
        result = _run(build_command(ffmpeg, fallback))
        if result.returncode == 0 and fallback.output.is_file():
            return fallback.output
        error += "\n" + result.stderr.strip()
    raise RuntimeError(error or "ffmpeg failed")
