"""Reads song backups (SONGxxxx.001) made by a Tascam DP-004 Pocketstudio.

Tascam doesn't publish the format; this was worked out from a real backup. All
numbers are big-endian, except the audio. The file is a 0x800 byte header, the
files CONT, MTR_FILE and MIS_FILE, and then the audio in blocks of 0x18000 bytes
(16-bit little-endian mono, 44.1 kHz):

    0x000  magic            0x014  file size        0x018  song name (8 characters)
    0x034  header size      0x038  number of files  0x03c  per file: name[16], size, 0
    0x33c  audio offset     0x340  audio blocks     0x350  block size

CONT holds the song as 64-byte nodes of 16 words that refer to each other by their
offset in CONT. Each recording is a "source"; its blocks are stored together, in the
order of the source list. A track is a sorted tree of regions, each of which plays
part of a source from some point in the song.
"""

from __future__ import annotations

import os
import struct
import wave
from dataclasses import dataclass
from pathlib import Path

SAMPLE_RATE = 44_100
_MAGIC = 0x04071324
_SONG = 0x40            # song node in CONT
_TRACK_POINTERS = 0x80  # the eight tracks' nodes
_NONE = (0, 0xFFFFFFFF)


class BackupError(ValueError):
    """The file isn't a backup this module understands."""


class _UnknownEdit(Exception):
    """A track was edited in a way this module doesn't understand."""


@dataclass(frozen=True)
class Source:
    """One recording: `length` samples from byte `offset` of the backup file."""

    offset: int
    length: int


@dataclass(frozen=True)
class Region:
    """Plays source[skip:skip+length] from sample `start` of the song."""

    start: int
    source: Source
    skip: int
    length: int


@dataclass(frozen=True)
class Item:
    """Something that can be saved as a WAV file."""

    label: str           # shown to the user
    suffix: str          # for the file name
    regions: tuple[Region, ...]

    @property
    def start(self) -> int:
        return self.regions[0].start

    @property
    def end(self) -> int:
        return max(r.start + r.length for r in self.regions)


@dataclass(frozen=True)
class Backup:
    path: Path
    song: str
    tracks: tuple[Item, ...]
    recordings: tuple[Item, ...]   # recordings that no track plays in full, e.g. replaced takes
    unreadable: tuple[str, ...] = ()   # tracks with unknown edits; their recordings are in `recordings`

    @property
    def start(self) -> int:
        """Where the first track starts. Files start here, so that tracks stay in step
        without all beginning with the same silence."""
        return min((t.start for t in self.tracks), default=0)


def read_backup(path: Path) -> Backup:
    try:
        return _read(path)
    except (struct.error, IndexError) as exc:
        raise BackupError(f"{path.name} is damaged or isn't a DP-004 song backup") from exc


def _read(path: Path) -> Backup:
    size = path.stat().st_size
    with path.open("rb") as f:
        header = f.read(0x800)
        if len(header) < 0x800 or _u32(header, 0) != _MAGIC:
            raise BackupError(f"{path.name} isn't a Tascam DP-004 song backup")
        if _u32(header, 0x14) != size:
            raise BackupError(f"{path.name} is incomplete: it should be {_u32(header, 0x14):,} bytes "
                              f"but is {size:,}. Copy it from the recorder again.")
        position, cont = _u32(header, 0x34), None
        for i in range(min(_u32(header, 0x38), 16)):
            entry = 0x3C + 24 * i
            length = _u32(header, entry + 16)
            if _text(header[entry:entry + 16]) == "CONT" and length <= size:
                f.seek(position)
                cont = f.read(length)
            position += length
    if cont is None:
        raise BackupError(f"{path.name} has no song data")
    audio, blocks, block_size = _u32(header, 0x33C), _u32(header, 0x340), _u32(header, 0x350)
    if block_size == 0 or audio + blocks * block_size > size:
        raise BackupError(f"{path.name} has an audio layout this version can't read")

    nodes = _Nodes(cont)
    song = nodes[_SONG]
    sources: dict[int, Source] = {}
    used = 0
    for address in nodes.chain(song[9]):
        node = nodes[address]
        length, count = node[7], nodes[node[5]][6]
        if length * 2 > count * block_size:
            raise BackupError(f"{path.name} has an audio layout this version can't read")
        sources[address] = Source(audio + used * block_size, length)
        used += count
    if used != blocks:
        raise BackupError(f"{path.name} has an audio layout this version can't read "
                          f"({used} blocks are listed, {blocks} are stored)")

    tracks, unreadable = [], []
    for number, address in enumerate(struct.unpack_from(">8I", cont, _TRACK_POINTERS), 1):
        if address in _NONE:
            continue
        try:
            regions = tuple(_regions(nodes, nodes[address][5], sources))
        except _UnknownEdit:
            unreadable.append(f"Track {number}")
            continue
        if regions:
            tracks.append(Item(f"Track {number}", f"track{number}", regions))

    played = {r.source for t in tracks for r in t.regions if r.length == r.source.length}
    recordings = [Item(f"Recording {i} (complete, as recorded)", f"recording{i}", (Region(0, s, 0, s.length),))
                  for i, s in enumerate(sources.values(), 1) if s.length and s not in played]
    return Backup(path, _text(header[0x18:0x20]) or path.stem, tuple(tracks), tuple(recordings),
                  tuple(unreadable))


def _regions(nodes: "_Nodes", tree: int, sources: dict[int, Source]) -> list[Region]:
    found = []
    for address in nodes.tree_items(tree):
        node = nodes[address]
        source, skip, length, start = sources.get(node[9]), node[10], node[11], node[14]
        if source is None or skip + length > source.length:
            raise _UnknownEdit
        # Words 7 and 8 normally repeat the offset and length. On one real song word 8 was a
        # whole number of blocks and far too short, while the song's end point agreed with
        # word 11, so a region that plays its entire recording is taken at its word. Any other
        # difference hasn't been seen: better to say so than to save the wrong audio.
        if (node[7], node[8]) != (skip, length) and (node[7], skip, length) != (0, 0, source.length):
            raise _UnknownEdit
        if length:
            found.append(Region(start, source, skip, length))
    found.sort(key=lambda r: r.start)
    # A region plays until the next one starts.
    return [Region(r.start, r.source, r.skip, min(r.length, n.start - r.start) if n else r.length)
            for r, n in zip(found, [*found[1:], None]) if n is None or n.start > r.start]


class _Nodes:
    def __init__(self, cont: bytes) -> None:
        self._cont = cont

    def __getitem__(self, address: int) -> tuple[int, ...]:
        return struct.unpack_from(">16I", self._cont, address)

    def chain(self, address: int) -> list[int]:
        """The node and everything after it in its linked list."""
        found: list[int] = []
        seen: set[int] = set()
        while address not in _NONE:
            if address in seen:
                raise IndexError("the list loops")
            seen.add(address)
            found.append(address)
            address = self[address][3]
        return found

    def tree_items(self, tree: int) -> list[int]:
        """What a tree's leaves refer to, in order. A leaf holds (reference, key) pairs."""
        items = []
        for leaf in self.chain(self[tree][9]):
            node = self[leaf]
            items += [node[4 + 2 * i] for i in range(node[1] & 0xFFFF)]
        if len(items) != self[tree][6]:
            raise IndexError("the tree is inconsistent")
        return items


def _u32(data: bytes, offset: int) -> int:
    return struct.unpack_from(">I", data, offset)[0]


def _text(data: bytes) -> str:
    return data.split(b"\0")[0].decode("ascii", "replace").strip()


def extract(backup: Backup, item: Item, output: Path) -> Path:
    """Write the item as a 16-bit mono WAV file, sample for sample as recorded."""
    output.parent.mkdir(parents=True, exist_ok=True)
    partial = output.with_name(output.name + ".part")
    try:
        with backup.path.open("rb") as f, wave.open(str(partial), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(SAMPLE_RATE)
            position = backup.start if item in backup.tracks else item.start
            for region in item.regions:
                _copy(None, wav, region.start - position)
                f.seek(region.source.offset + region.skip * 2)
                _copy(f, wav, region.length)
                position = region.start + region.length
        os.replace(partial, output)
    finally:
        partial.unlink(missing_ok=True)
    return output


def _copy(f, wav: wave.Wave_write, samples: int) -> None:
    """Copy samples from f, or write silence if f is None."""
    while samples > 0:
        count = min(samples, 1 << 19)
        data = f.read(count * 2) if f else bytes(count * 2)
        if len(data) != count * 2:
            raise OSError("The backup file ended unexpectedly")
        wav.writeframesraw(data)
        samples -= count
