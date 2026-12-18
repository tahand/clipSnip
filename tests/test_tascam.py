"""Builds small backups with the DP-004's layout, so no real recording is needed."""
import struct
import wave
from array import array

import pytest

from clipsnip import tascam

BLOCK = 0x18000
BLOCK_SAMPLES = BLOCK // 2
NONE = 0xFFFFFFFF


def make_backup(path, sources, tracks):
    """sources: list of sample lists. tracks: {number: [(start, source index, skip, length)]}

    A fifth number in a region overrides the second copy of its length."""
    cont = bytearray(0x10000)
    free = iter(range(0x4000, 0x10000, 0x40))

    def put(address, **words):
        for key, value in words.items():
            struct.pack_into(">I", cont, address + 4 * int(key[1:]), value)

    addresses = [next(free) for _ in sources]
    audio, blocks = b"", 0
    for i, samples in enumerate(sources):
        tree, count = next(free), -(-len(samples) // BLOCK_SAMPLES)
        put(addresses[i], w0=addresses[i], w3=addresses[i + 1] if i + 1 < len(sources) else 0,
            w5=tree, w7=len(samples))
        put(tree, w0=tree, w6=count)
        audio += array("h", samples).tobytes().ljust(count * BLOCK, b"\x55")   # junk after the end
        blocks += count
    put(0x40, w0=0x40, w9=addresses[0] if sources else 0)

    for number in range(1, 9):
        track, tree = 0x1A80 + 0x80 * (number - 1), 0x1AC0 + 0x80 * (number - 1)
        struct.pack_into(">I", cont, 0x80 + 4 * (number - 1), track)
        regions = tracks.get(number, [])
        groups = [regions[i:i + 5] for i in range(0, len(regions), 5)]
        leaves = [next(free) for _ in groups]
        put(track, w0=track, w5=tree)
        put(tree, w0=tree, w6=len(regions), w9=leaves[0] if leaves else NONE)
        for i, group in enumerate(groups):
            put(leaves[i], w1=0x90010000 | len(group), w3=leaves[i + 1] if i + 1 < len(leaves) else NONE)
            for j, (start, source, skip, length, *other) in enumerate(group):
                node = next(free)
                put(leaves[i], **{f"w{4 + 2 * j}": node, f"w{5 + 2 * j}": start})
                put(node, w0=node, w7=skip, w8=other[0] if other else length, w9=addresses[source], w10=skip, w11=length, w14=start)

    offset = 0x800 + len(cont) + 0x10
    header = bytearray(0x800)
    struct.pack_into(">I", header, 0, 0x04071324)
    struct.pack_into(">I8s", header, 0x14, offset + len(audio), b"MY SONG ")
    struct.pack_into(">II", header, 0x34, 0x800, 2)
    struct.pack_into(">16sII", header, 0x3C, b"CONT", len(cont), 0)
    struct.pack_into(">16sII", header, 0x54, b"MTR_FILE", 0x10, 0)
    struct.pack_into(">II", header, 0x33C, offset, blocks)
    struct.pack_into(">I", header, 0x350, BLOCK)
    path.write_bytes(bytes(header) + bytes(cont) + bytes(0x10) + audio)
    return path


def read_wav(path):
    with wave.open(str(path)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, 44_100)
        return list(array("h", w.readframes(w.getnframes())))


def ramp(first, count):
    return [(first + i) % 30_000 for i in range(count)]


def test_tracks_are_saved_exactly_and_in_step(tmp_path):
    one, two = ramp(1, BLOCK_SAMPLES + 408), ramp(9_000, 1_000)
    path = make_backup(tmp_path / "SONG0001.001", [one, two],
                       {1: [(500, 0, 0, len(one))], 3: [(700, 1, 0, len(two))]})
    backup = tascam.read_backup(path)
    assert backup.song == "MY SONG"
    assert [t.label for t in backup.tracks] == ["Track 1", "Track 3"]
    assert backup.recordings == ()
    first, third = (read_wav(tascam.extract(backup, t, tmp_path / f"{t.suffix}.wav")) for t in backup.tracks)
    assert first == one                        # the silence before the first track is left out …
    assert third == [0] * 200 + two            # … and the later track still lines up with it
    assert not list(tmp_path.glob("*.part"))


def test_punch_in_gaps_and_replaced_takes(tmp_path):
    take, punch, unused = ramp(1, 1_000), ramp(20_000, 100), ramp(5_000, 50)
    # seven regions, so the track needs a second leaf
    regions = [(0, 0, 0, 400), (300, 1, 0, 100), (400, 0, 400, 100)] + \
        [(600 + 100 * i, 0, 600 + 100 * i, 50) for i in range(4)]
    backup = tascam.read_backup(make_backup(tmp_path / "s.001", [take, punch, unused], {2: regions}))
    (track,) = backup.tracks
    expected = take[:300] + punch + take[400:500] + [0] * 100
    for i in range(4):
        expected += take[600 + 100 * i:650 + 100 * i] + ([0] * 50 if i < 3 else [])
    assert read_wav(tascam.extract(backup, track, tmp_path / "t.wav")) == expected
    # recordings that aren't played in full can still be saved whole
    assert [r.suffix for r in backup.recordings] == ["recording1", "recording3"]
    assert read_wav(tascam.extract(backup, backup.recordings[0], tmp_path / "r.wav")) == take


def test_outdated_second_length_is_ignored_for_a_whole_recording(tmp_path):
    take = ramp(1, 2 * BLOCK_SAMPLES)
    backup = tascam.read_backup(make_backup(tmp_path / "s.001", [take], {1: [(9, 0, 0, len(take), BLOCK_SAMPLES)]}))
    assert backup.unreadable == backup.recordings == ()
    assert read_wav(tascam.extract(backup, backup.tracks[0], tmp_path / "t.wav")) == take


def test_unknown_edits_still_give_the_recordings(tmp_path):
    one, two = ramp(1, 1_000), ramp(7_000, 500)
    backup = tascam.read_backup(make_backup(
        tmp_path / "s.001", [one, two], {1: [(0, 0, 100, 800, 300)], 2: [(0, 1, 0, 500)]}))
    assert backup.unreadable == ("Track 1",)
    assert [t.label for t in backup.tracks] == ["Track 2"]
    assert [r.suffix for r in backup.recordings] == ["recording1"]
    assert read_wav(tascam.extract(backup, backup.recordings[0], tmp_path / "r.wav")) == one


def test_empty_song(tmp_path):
    backup = tascam.read_backup(make_backup(tmp_path / "s.001", [], {}))
    assert backup.tracks == backup.recordings == ()


def test_unreadable_files_are_refused(tmp_path):
    good = make_backup(tmp_path / "good.001", [ramp(0, 1_000)], {1: [(0, 0, 0, 1_000)]}).read_bytes()
    bad = tmp_path / "bad.001"
    for data, message in (
        (b"", "isn't a Tascam"),
        (b"RIFF" + good[4:], "isn't a Tascam"),
        (good[:-1], "incomplete"),
        (good[:0x340] + struct.pack(">I", 0) + good[0x344:], "can't read"),      # block count is wrong
        (good[:0x864] + struct.pack(">I", 0xFFFF00) + good[0x868:], "damaged"),  # points outside CONT
    ):
        bad.write_bytes(data)
        with pytest.raises(tascam.BackupError, match=message):
            tascam.read_backup(bad)
