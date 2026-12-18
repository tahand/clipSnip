"""Media format knowledge and ffmpeg cutting."""

from __future__ import annotations

import os
import re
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

# Encoder arguments per output extension. Cuts are re-encoded (not stream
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


def file_time(ms: int) -> str:
    """Time formatted for use in a file name, e.g. 00-12-04.5"""
    h, rem = divmod(max(0, int(ms)), 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, milli = divmod(rem, 1000)
    return f"{h:02d}-{m:02d}-{s:02d}.{milli // 100:d}"


def safe_stem(path: Path) -> str:
    stem = "".join(c if c.isalnum() or c in " -_.()" else "_" for c in path.stem).strip()
    return stem[:80] or "media"


@dataclass
class CutJob:
    """Copy source[start_ms:end_ms] to output. end_ms None means to the end of the source."""

    source: Path
    start_ms: int
    end_ms: int | None
    output: Path

    @property
    def duration_ms(self) -> int | None:
        return None if self.end_ms is None else self.end_ms - self.start_ms


def build_command(ffmpeg: str, job: CutJob) -> list[str]:
    ext = job.output.suffix.lower()
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    if job.start_ms > 0:
        cmd += ["-ss", f"{job.start_ms / 1000:.3f}"]
    cmd += ["-i", str(job.source)]
    if job.duration_ms is not None:
        cmd += ["-t", f"{job.duration_ms / 1000:.3f}"]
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


def sound_sections(silences: list[tuple[float, float | None]], end_s: float, quiet_s: float,
                   pad_ms: int = 250, min_ms: int = 100) -> list[tuple[int, int | None]]:
    """The (start_ms, end_ms) sections between `silences`; end_ms None = end of file.

    `end_s` is where the audio ends; a silence end of None means it lasts until then.
    Up to `pad_ms` of quiet is kept around each section so speech isn't cut off
    abruptly. Sounds shorter than `min_ms` (clicks) are dropped."""
    pad = min(pad_ms, int(quiet_s * 1000) // 2)  # never lets neighbouring sections overlap
    sections: list[tuple[int, int | None]] = []
    pos = 0      # where the sound since the last silence began
    for start_s, stop_s in silences:
        start = max(0, round(start_s * 1000))
        if start - pos >= min_ms:
            sections.append((max(0, pos - pad), start + pad))
        if stop_s is None or stop_s >= end_s - 0.05:
            return sections
        pos = round(stop_s * 1000)
    if end_s * 1000 - pos >= min_ms:
        sections.append((max(0, pos - pad), None))
    return sections


_SILENCE = re.compile(r"silence_(start|end): (-?[\d.]+(?:e[-+]?\d+)?)")
_STATS_TIME = re.compile(r"time=(\d+):(\d+):([\d.]+)")


def find_sound_sections(source: Path, quiet_s: float, threshold_db: float,
                        ffmpeg: str | None = None) -> list[tuple[int, int | None]]:
    """Sections of `source` separated by at least `quiet_s` seconds in which its
    audio track stays below `threshold_db` (dBFS)."""
    result = _run([ffmpeg or find_ffmpeg(), "-hide_banner", "-i", str(source), "-map", "0:a:0",
                   "-af", f"silencedetect=noise={threshold_db:g}dB:d={quiet_s:g}", "-f", "null", "-"])
    if result.returncode != 0:
        if "matches no streams" in result.stderr:
            raise RuntimeError(f"{source.name} has no audio track, so quiet parts can't be found")
        raise RuntimeError(result.stderr.strip() or "ffmpeg failed")

    silences: list[tuple[float, float | None]] = []
    for kind, value in _SILENCE.findall(result.stderr):
        if kind == "start":
            silences.append((float(value), None))
        elif silences:
            silences[-1] = (silences[-1][0], float(value))
    times = _STATS_TIME.findall(result.stderr)
    if not times:
        raise RuntimeError(f"Could not read the audio of {source.name}")
    h, m, s = times[-1]
    return sound_sections(silences, int(h) * 3600 + int(m) * 60 + float(s), quiet_s)


def cut(job: CutJob, ffmpeg: str | None = None) -> Path:
    """Cut the job; returns the written file. Falls back to a universally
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
        fallback = CutJob(job.source, job.start_ms, job.end_ms, job.output.with_suffix(fallback_ext))
        result = _run(build_command(ffmpeg, fallback))
        if result.returncode == 0 and fallback.output.is_file():
            return fallback.output
        error += "\n" + result.stderr.strip()
    raise RuntimeError(error or "ffmpeg failed")
