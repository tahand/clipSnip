import re
import subprocess
from pathlib import Path

import pytest

from clipsnip import media, paths
from clipsnip.project import Project, SnippetCapture, sanitize_name

FFMPEG = media.find_ffmpeg()


def _duration_s(path: Path) -> float:
    out = subprocess.run([FFMPEG, "-hide_banner", "-i", str(path)], capture_output=True, text=True).stderr
    h, m, s = re.search(r"Duration: (\d+):(\d+):([\d.]+)", out).groups()
    return int(h) * 3600 + int(m) * 60 + float(s)


@pytest.fixture
def app_root(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "app_dir", lambda: tmp_path)
    paths.ensure_app_folders()
    return tmp_path


def _make(path: Path, video: bool) -> Path:
    inputs = ["-f", "lavfi", "-i", "sine=frequency=440:duration=20"]
    if video:
        inputs = ["-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=20"] + inputs
    subprocess.run([FFMPEG, "-hide_banner", "-loglevel", "error", "-y", *inputs, "-shortest", str(path)], check=True)
    return path


def test_capture_goes_back_preroll():
    cap = SnippetCapture(preroll_ms=5000)
    assert cap.begin(Path("x.mp3"), 12_000) == 7_000
    assert cap.finish(15_000) == (Path("x.mp3"), 7_000, 15_000)
    assert not cap.active


def test_capture_clamps_at_zero_and_rejects_backwards():
    cap = SnippetCapture(preroll_ms=5000)
    assert cap.begin(Path("x.mp3"), 2_000) == 0
    cap.begin(Path("x.mp3"), 10_000)
    with pytest.raises(ValueError):
        cap.finish(4_000)


def test_sanitize_name():
    assert sanitize_name('My: "Talk"/1 ') == "My_ _Talk__1"
    assert sanitize_name("con") == "_con"


@pytest.mark.parametrize("ext,video", [(".mp4", True), (".mkv", True), (".avi", True), (".webm", True),
                                       (".mp3", False), (".wav", False), (".flac", False), (".m4a", False),
                                       (".ogg", False)])
def test_extract_snippet(app_root, ext, video):
    src = _make(app_root / "source" / f"clip{ext}", video)
    project = Project.create_or_open("Demo")
    job = project.new_job(src, 7_000, 15_000)
    written = media.extract_snippet(job)
    project.log_snippet(job, written)
    assert written.parent == app_root / "target" / "Demo"
    assert written.suffix == ext
    assert written.name.startswith("001_clip_")
    assert abs(_duration_s(written) - 8.0) < 0.3
    assert project.next_index() == 2
    assert project.log_path.is_file()
