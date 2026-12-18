import json
import re
import subprocess
from pathlib import Path

import pytest

from clipsnip import media, paths
from clipsnip.project import (
    CLIP, LOOP, SPLIT, Project, check_clip, check_split, sanitize_name, unique_outputs,
)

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


def test_sanitize_name():
    assert sanitize_name('My: "Talk"/1 ') == "My_ _Talk__1"
    assert sanitize_name("con") == "_con"


def test_checks():
    check_split(5_000, 20_000)
    for bad in (0, 50, 19_950):
        with pytest.raises(ValueError):
            check_split(bad, 20_000)
    check_clip(1_000, 2_000)
    with pytest.raises(ValueError):
        check_clip(2_000, 1_000)


def test_unique_outputs_avoid_existing_queued_and_fallback_names(tmp_path):
    (tmp_path / "a_part1.mp4").touch()          # e.g. a fallback from a_part1.avi
    first = unique_outputs(tmp_path, ["a_part1", "a_part2"], ".avi")
    assert [p.name for p in first] == ["a_part1 (2).avi", "a_part2 (2).avi"]
    taken = {str(p.with_suffix("")).lower() for p in first}
    assert [p.name for p in unique_outputs(tmp_path, ["a_part1", "a_part2"], ".avi", taken)] == \
        ["a_part1 (3).avi", "a_part2 (3).avi"]


def test_stage_folders(app_root):
    project = Project.create_or_open("Demo")
    assert project.input_dir(SPLIT) == app_root / "source"
    assert project.output_dir(SPLIT) == app_root / "target" / "Demo" / "split"
    assert project.input_dir(CLIP) == project.output_dir(SPLIT)
    assert project.output_dir(CLIP) == app_root / "target" / "Demo" / "clipped"
    assert project.output_dir(CLIP).is_dir()


@pytest.mark.parametrize("ext,video", [(".mp4", True), (".mkv", True), (".avi", True), (".webm", True),
                                       (".mp3", False), (".wav", False), (".flac", False), (".m4a", False),
                                       (".ogg", False)])
def test_split_then_clip(app_root, ext, video):
    src = _make(app_root / "source" / f"clip{ext}", video)
    project = Project.create_or_open("Demo")

    # Stage 1: split at 7s -> 0-7s and 7-20s
    jobs = project.split_jobs(src, 7_000)
    written = [media.cut(j) for j in jobs]
    project.log(SPLIT, jobs, written)
    assert [w.name for w in written] == [f"clip_part1{ext}", f"clip_part2{ext}"]
    assert all(w.parent == app_root / "target" / "Demo" / "split" for w in written)
    assert abs(_duration_s(written[0]) - 7.0) < 0.3
    assert abs(_duration_s(written[1]) - 13.0) < 0.3
    assert project.output_files(SPLIT) == sorted(written)

    # Stage 2: clip part2 to 2s..10s, then trim only its beginning
    part2 = written[1]
    job = project.clip_job(part2, 2_000, 10_000)
    clipped = media.cut(job)
    project.log(CLIP, [job], [clipped])
    assert clipped == app_root / "target" / "Demo" / "clipped" / f"clip_part2{ext}"
    assert abs(_duration_s(clipped) - 8.0) < 0.3

    job = project.clip_job(part2, 3_000, None)
    again = media.cut(job)
    assert again.name == f"clip_part2 (2){ext}"
    assert abs(_duration_s(again) - 10.0) < 0.3

    log = json.loads(project.log_path.read_text(encoding="utf-8"))
    assert [e["stage"] for e in log] == ["split", "clip"]
    assert log[0]["split_at_ms"] == 7_000


def test_sound_sections():
    find = media.sound_sections
    assert find([], 10, 2) == [(0, None)]
    assert find([(0, 10)], 10, 2) == []
    assert find([(0, None)], 10, 2) == []
    # quiet at the start, middle and end
    assert find([(-0.01, 2), (4, 7), (9, 12)], 12, 2) == [(1_750, 4_250), (6_750, 9_250)]
    # the padding shrinks with short pauses, and a 50ms click is not a section
    assert find([(3, 3.2), (3.25, 5)], 8, 0.2) == [(0, 3_100), (4_900, None)]


def _make_with_pauses(path: Path, video: bool) -> Path:
    """12s: sound 0-3, quiet 3-6, sound 6-8, quiet 8-9, sound 9-10, quiet 10-12."""
    tone = "aevalsrc='0.5*sin(2764*t)*(lt(t,3)+between(t,6,8)+between(t,9,10))':d=12"
    inputs = ["-f", "lavfi", "-i", "testsrc=size=320x240:rate=25:duration=12"] if video else []
    subprocess.run([FFMPEG, "-loglevel", "error", "-y", *inputs, "-f", "lavfi", "-i", tone, str(path)], check=True)
    return path


@pytest.mark.parametrize("ext,video", [(".mp4", True), (".ts", True), (".mp3", False), (".wav", False)])
def test_auto_clip(app_root, ext, video):
    src = _make_with_pauses(app_root / "source" / f"talk{ext}", video)
    assert len(media.find_sound_sections(src, 0.5, -35)) == 3
    assert media.find_sound_sections(src, 5, -35) == [(0, None)]

    sections = media.find_sound_sections(src, 1.5, -35)   # the 1s pause is too short to cut at
    project = Project.create_or_open("Demo")
    for stage, label in ((SPLIT, "part"), (CLIP, "clip")):
        jobs = project.auto_jobs(stage, src, sections)
        written = [media.cut(j) for j in jobs]
        project.log(stage, jobs, written, {"quiet_seconds": 1.5, "threshold_db": -35})
        assert [w.name for w in written] == [f"talk_{label}1{ext}", f"talk_{label}2{ext}"]
        assert project.output_files(stage) == written
        assert abs(_duration_s(written[0]) - 3.25) < 0.3
        assert abs(_duration_s(written[1]) - 4.5) < 0.3
    entry = json.loads(project.log_path.read_text(encoding="utf-8"))[0]
    assert entry["auto"]["quiet_seconds"] == 1.5 and len(entry["sections"]) == 2


def test_auto_clip_needs_audio(tmp_path):
    src = tmp_path / "mute.mp4"
    subprocess.run([FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=1", str(src)], check=True)
    with pytest.raises(RuntimeError, match="no audio track"):
        media.find_sound_sections(src, 1, -35)


@pytest.mark.parametrize("ext,video", [(".mp4", True), (".webm", True), (".mp3", False), (".wav", False)])
def test_loop(app_root, ext, video):
    """Loop 1s of sound with a 0.5s pause: the sound must return every 1.5s without drifting."""
    src = _make_with_pauses(app_root / "source" / f"beat{ext}", video)
    project = Project.create_or_open("Demo")
    assert project.loop_inputs() == [src]
    job = project.loop_job(src, 1_010, 2_010, 20, 500)
    written = media.make_loop(job)
    project.log(LOOP, [job], [written])
    assert written == app_root / "target" / "Demo" / "looped" / f"beat_loop{ext}"
    assert abs(_duration_s(written) - 30) < 0.1

    out = subprocess.run([FFMPEG, "-i", str(written), "-af", "silencedetect=noise=-35dB:d=0.3", "-f", "null", "-"],
                         capture_output=True, text=True).stderr
    starts = [float(s) for s in re.findall(r"silence_start: ([\d.]+)", out)]
    assert len(starts) == 20
    assert all(abs(s - (1 + 1.5 * i)) < 0.06 for i, s in enumerate(starts))
    if video:   # the picture must go black in step with the silence
        out = subprocess.run([FFMPEG, "-i", str(written), "-vf", "blackdetect=d=0.3", "-an", "-f", "null", "-"],
                             capture_output=True, text=True).stderr
        black = [float(s) for s in re.findall(r"black_start:([\d.]+)", out)]
        assert len(black) == 20
        assert all(abs(s - (1 + 1.5 * i)) < 0.1 for i, s in enumerate(black))
    entry = json.loads(project.log_path.read_text(encoding="utf-8"))[0]
    assert (entry["stage"], entry["loops"], entry["pause_ms"]) == ("loop", 20, 500)


def test_loop_without_pause_is_seamless(app_root):
    src = _make(app_root / "source" / "tone.wav", False)
    project = Project.create_or_open("Demo")
    written = media.make_loop(project.loop_job(src, 18_000, None, 3, 0))
    assert abs(_duration_s(written) - 6) < 0.02
    assert media.find_sound_sections(written, 0.01, -35) == [(0, None)]


def test_loop_video_without_audio(app_root):
    src = app_root / "source" / "mute.mp4"
    subprocess.run([FFMPEG, "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=2", str(src)], check=True)
    written = media.make_loop(Project.create_or_open("Demo").loop_job(src, 0, None, 3, 250))
    assert abs(_duration_s(written) - 6.75) < 0.1
