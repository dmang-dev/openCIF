"""The Easy CD Creator CIF container: chunks, tracks, and reading and writing sectors.

A CIF file is a series of top-level chunks. Each one is::

    0   4   "RIFF"
    4   4   size of what follows, little-endian
    8   4   form type: "imag", "disc", "info" or "ofs "
    12  8   zero in newer files, leftover memory in older ones
    20  ..  payload, then a pad byte if the length is odd

``imag`` is a placeholder, ``disc`` describes the sessions and tracks, each ``info`` holds the
sectors of one track, and ``ofs `` (newer files only) lists the offsets of the info chunks.

Sectors are stored with a few bytes around their 2048 bytes of user data, and the framing
differs between versions:

* **Easy CD Creator 4** stores 2056-byte records (an 8-byte XA subheader, then the user data)
  starting at offset 20 of the info chunk. Its track length includes the 150-sector pregap.
* **Roxio** stores records right after the form type, at offset 12: 2332-byte ones (subheader,
  then 2324 bytes holding the user data) in version 5, with the last one cut short. 2056-byte
  records in the same place are what libmirage reads and what SectorZero writes.

The layout was worked out from files alone and is ported from SectorZero (MIT, same author).
"""

from __future__ import annotations

import io
import os
import struct
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from enum import Enum
from types import TracebackType
from typing import TYPE_CHECKING, BinaryIO, Union

from .errors import CifFormatError, UnsupportedError

if TYPE_CHECKING:
    from _typeshed import WriteableBuffer

    from .iso9660 import IsoImage

PathLike = Union[str, "os.PathLike[str]"]

#: Bytes of user data in a sector.
USER = 2048
#: Sectors of the standard 2-second pregap.
PREGAP = 150
#: Stored size of a sector in the images openCIF writes: XA subheader, then user data.
STRIDE = 2056
#: The most sectors an image can hold: chunk sizes and offsets stay below 2 GiB, for readers
#: that take them as signed.
MAX_SECTORS = (0x7FFFFFFF - 512) // STRIDE
#: The fewest: 16 system sectors and a volume descriptor.
MIN_SECTORS = 17

_FORM_FIELD = 12  # chunk offset where Roxio's records start
_PAYLOAD = 20  # chunk offset where other payloads (and Easy CD Creator 4's records) start

_ISO_IDS = (b"CD001",)
_UDF_IDS = (b"BEA01", b"NSR02", b"NSR03", b"BOOT2", b"CDW02", b"TEA01")

# Palette of the 16x16 track icon in the "disc" chunk, as Easy CD Creator writes it.
_PALETTE = bytes.fromhex(
    "00000000 00000000 00800000 00808000 80000000 80008000 80800000 c0c0c000"
    "80808000 0000ff00 00ff0000 00ffff00 ff000000 ff00ff00 ffff0000 ffffff00"
)


class Layout(str, Enum):
    """Where the 2056-byte sector records of a written image go."""

    #: Right after the info chunk's form type. SectorZero's layout; libmirage reads it.
    ROXIO = "roxio"
    #: Eight bytes later, with the pregap counted in the track length: Easy CD Creator 4's own.
    ECC4 = "ecc4"


@dataclass(frozen=True)
class Chunk:
    """A top-level chunk of a CIF file."""

    form: str
    #: Offset of the chunk's "RIFF" in the file.
    offset: int
    #: The size field: everything after it.
    size: int
    #: Whether the file ends before the chunk does.
    truncated: bool


@dataclass(frozen=True)
class TrackRecord:
    """A track as the "disc" chunk describes it."""

    #: Which session it belongs to, from 1.
    session: int
    #: Length in sectors. Easy CD Creator 4 counts the pregap; Roxio's layout does not.
    length: int
    sector_size: int
    pregap: int


@dataclass(frozen=True)
class DiscRecord:
    """What the "disc" chunk says about the disc."""

    sessions: int
    tracks: tuple[TrackRecord, ...]


@dataclass(frozen=True)
class Track:
    """The sectors of one info chunk."""

    #: From 1, in file order.
    number: int
    chunk: Chunk
    #: "ISO 9660" or "UDF" for a data track; None when no file system was found (audio tracks,
    #: for one).
    filesystem: str | None
    #: Stored bytes per sector, 0 when unknown.
    sector_size: int = 0
    #: Offset in the file of the first sector's user data.
    data_offset: int = 0
    #: Whole sectors stored.
    sectors: int = 0

    @property
    def is_data(self) -> bool:
        return self.filesystem is not None

    @property
    def mode(self) -> str | None:
        """The sector layout, such as ``MODE2/2056``."""
        if not self.is_data:
            return None
        return f"MODE{1 if self.sector_size == USER else 2}/{self.sector_size}"

    @property
    def layout(self) -> str | None:
        """Where the records start: ``roxio`` (offset 12 of the chunk) or ``ecc4`` (offset 20)."""
        if not self.is_data:
            return None
        subheader = 0 if self.sector_size == USER else 8
        start = self.data_offset - subheader - self.chunk.offset
        return Layout.ROXIO.value if start == _FORM_FIELD else Layout.ECC4.value


def looks_like_cif(head: bytes) -> bool:
    """Whether a file starting with ``head`` (12 bytes or more) is a CIF image."""
    return len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"imag"


def is_cif(path: PathLike) -> bool:
    """Whether the file at ``path`` is a CIF image."""
    with open(path, "rb") as f:
        return looks_like_cif(f.read(12))


def descriptor_filesystem(sector16: bytes) -> str | None:
    """The file system a disc's sector 16 announces: "ISO 9660", "UDF" or None."""
    ident = sector16[1:6]
    if ident in _ISO_IDS:
        return "ISO 9660"
    return "UDF" if ident in _UDF_IDS else None


# --- Reading -----------------------------------------------------------------------------


class DataTrack(io.RawIOBase):
    """The user data of a data track as a read-only, seekable binary file (a plain ISO)."""

    def __init__(self, file: BinaryIO, track: Track) -> None:
        super().__init__()
        if not track.is_data:
            raise UnsupportedError(f"track {track.number} is not a data track")
        self._file = file
        self.track = track
        self._pos = 0

    @property
    def size(self) -> int:
        return self.track.sectors * USER

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = os.SEEK_SET, /) -> int:
        base = {os.SEEK_SET: 0, os.SEEK_CUR: self._pos, os.SEEK_END: self.size}.get(whence)
        if base is None:
            raise ValueError(f"invalid whence ({whence})")
        if base + offset < 0:
            raise ValueError("negative seek position")
        self._pos = base + offset
        return self._pos

    def readinto(self, buffer: WriteableBuffer, /) -> int:
        if self.closed:
            raise ValueError("I/O operation on closed file")
        out = memoryview(buffer).cast("B")
        want = max(0, min(len(out), self.size - self._pos))
        stride = self.track.sector_size
        done = 0
        while done < want:
            lba, within = divmod(self._pos, USER)
            # Read a run of whole records, then pick the user data out of each.
            count = min((within + want - done + USER - 1) // USER, 512)
            self._file.seek(self.track.data_offset + lba * stride)
            raw = memoryview(self._file.read((count - 1) * stride + USER))
            if len(raw) < (count - 1) * stride + USER:
                raise CifFormatError("the image ends in the middle of its data track")
            for i in range(count):
                n = min(USER - within, want - done)
                at = i * stride + within
                out[done : done + n] = raw[at : at + n]
                done += n
                self._pos += n
                within = 0
        return done


class CifImage:
    """An open CIF image.

    ``source`` is a path or a seekable binary file. Use it as a context manager, or call
    :meth:`close`; a file object passed in is left open.
    """

    def __init__(self, source: PathLike | BinaryIO) -> None:
        self._owned: BinaryIO | None = None
        if isinstance(source, (str, os.PathLike)):
            self._owned = open(source, "rb")
            self._file: BinaryIO = self._owned
        else:
            self._file = source
        try:
            #: Size of the CIF file.
            self.size = self._file.seek(0, os.SEEK_END)
            self.chunks: tuple[Chunk, ...] = tuple(self._scan_chunks())
            self.disc: DiscRecord | None = self._read_disc()
            self.tracks: tuple[Track, ...] = tuple(self._find_tracks())
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> CifImage:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def close(self) -> None:
        if self._owned is not None:
            self._owned.close()

    def _read(self, offset: int, n: int) -> bytes:
        self._file.seek(offset)
        return self._file.read(n)

    def _scan_chunks(self) -> Iterator[Chunk]:
        if not looks_like_cif(self._read(0, 12)):
            raise CifFormatError("not an Easy CD Creator CIF image")
        at = 0
        while at + 12 <= self.size:
            head = self._read(at, 12)
            size = int.from_bytes(head[4:8], "little")
            if head[:4] != b"RIFF" or size < 4:
                break
            end = at + 8 + size
            yield Chunk(head[8:12].decode("latin-1"), at, size, end > self.size)
            at = end + (end & 1)

    def _read_disc(self) -> DiscRecord | None:
        """Walk the records of the "disc" chunk. Each starts with its own length; the disc's is
        16 bytes long, a session's 18, and a track's (icon included) far longer."""
        chunk = next((c for c in self.chunks if c.form == "disc"), None)
        if chunk is None:
            return None
        data = self._read(chunk.offset + _PAYLOAD, min(max(chunk.size - 12, 0), 1 << 20))
        sessions = 0
        tracks: list[TrackRecord] = []
        at = 0
        while at + 2 <= len(data):
            (n,) = struct.unpack_from("<H", data, at)
            if n < 2 or at + n > len(data):
                break
            if n == 18:
                sessions += 1
            elif n >= 0x1A:
                (length,) = struct.unpack_from("<I", data, at + 4)
                sector_size, pregap = struct.unpack_from("<HH", data, at + 0x16)
                tracks.append(TrackRecord(max(sessions, 1), length, sector_size, pregap))
            at += n
        return DiscRecord(sessions, tuple(tracks)) if sessions or tracks else None

    def _find_tracks(self) -> Iterator[Track]:
        infos = [c for c in self.chunks if c.form == "info"]
        if not infos:
            raise CifFormatError("CIF image without an info chunk")
        for number, chunk in enumerate(infos, 1):
            yield self._probe(number, chunk)

    def _probe(self, number: int, chunk: Chunk) -> Track:
        """Find how an info chunk frames its sectors: the layout that puts a volume descriptor
        at sector 16. Where a subheader precedes the user data, one stored twice (as XA
        subheaders are) is preferred, so that a stray "CD001" 8 bytes into a descriptor can't
        pick the wrong layout."""
        end = min(chunk.offset + 8 + chunk.size, self.size)
        fallback: Track | None = None
        for stride, user, subheader in (
            (STRIDE, _PAYLOAD + 8, True),
            (STRIDE, _FORM_FIELD + 8, True),
            (USER, _PAYLOAD, False),
            (2332, _FORM_FIELD + 8, False),
            (2336, _PAYLOAD + 8, True),
        ):
            start = chunk.offset + user
            at = start + 16 * stride
            if at + USER > end:
                continue
            head = self._read(at - 8, 16)
            filesystem = descriptor_filesystem(head[8:])
            if filesystem is None:
                continue
            # The last sector may be stored without its unused tail.
            sectors = (end - start - USER) // stride + 1
            track = Track(number, chunk, filesystem, stride, start, sectors)
            if not subheader or head[:4] == head[4:8]:
                return track
            fallback = fallback or track
        return fallback or Track(number, chunk, None)

    @property
    def data_track(self) -> Track | None:
        """The first data track, or None."""
        return next((t for t in self.tracks if t.is_data), None)

    def open_data(self, track: Track | None = None) -> BinaryIO:
        """The 2048-byte user data of ``track`` (default: the first data track) as a file.

        It reads from this image, so keep the image open while using it.
        """
        track = track or self.data_track
        if track is None:
            raise UnsupportedError("CIF image without an ISO 9660 or UDF data track")
        return io.BufferedReader(DataTrack(self._file, track), 1 << 16)

    def filesystem(self) -> IsoImage:
        """The ISO 9660 file system of the first data track."""
        from .iso9660 import IsoImage

        return IsoImage(self.open_data())


# --- Writing -----------------------------------------------------------------------------


def _chunk_header(form: bytes, payload: int) -> bytes:
    return b"RIFF" + struct.pack("<I", 12 + payload) + form + bytes(8)


def _info_size(sectors: int, layout: Layout) -> int:
    return sectors * STRIDE + (4 if layout is Layout.ROXIO else 12)


def _prefix(sectors: int, layout: Layout) -> bytes:
    """Everything before the first sector record, for one data track of ``sectors``."""
    placeholder = b"%\0\x02\0Placeholder for the image header\0"
    track = bytearray(0x128)
    # The length: the sectors stored. Easy CD Creator 4 adds the pregap.
    length = sectors + (PREGAP if layout is Layout.ECC4 else 0)
    struct.pack_into("<IIHH", track, 0, len(track), length, 3, 2)
    struct.pack_into("<HH", track, 0x16, STRIDE, PREGAP)
    track[0x28:0x68] = _PALETTE
    track[0xE8:0x108] = b"\xff" * 32  # a blank icon: every pixel transparent
    disc = (
        struct.pack("<8H", 16, 1, 1, 0, 16, 0, 1, 0)  # the disc: one session
        + struct.pack("<9H", 18, 1, 1, 1, 0, 3, 0, 0, 0)  # the session: one track
        + track
    )
    return (
        _chunk_header(b"imag", len(placeholder))
        + placeholder
        + b"\0"  # pad to an even length
        + _chunk_header(b"disc", len(disc))
        + disc
        + b"RIFF"
        + struct.pack("<I", _info_size(sectors, layout))
        + b"info"
        + (b"" if layout is Layout.ROXIO else bytes(8))
    )


def _suffix(sectors: int, layout: Layout) -> bytes:
    """The "ofs " chunk: the offset of each info chunk's form type (one track, so one)."""
    form_at = len(_prefix(sectors, layout)) - (4 if layout is Layout.ROXIO else 12)
    ofs = (
        struct.pack("<H", 1)
        + b"RIFF"
        + struct.pack("<I", _info_size(sectors, layout))
        + b"info"
        + struct.pack("<I", form_at)
        + b"\0\0\0\0\0\x10"
    )
    return _chunk_header(b"ofs ", len(ofs)) + ofs


_SUB_SYSTEM = bytes(8)
_SUB_DATA = bytes((0, 0, 0x08, 0)) * 2
_SUB_LAST = bytes((0, 0, 0x89, 0)) * 2


def write_cif(
    out: BinaryIO, data: Iterable[bytes], sectors: int, layout: Layout | str = Layout.ROXIO
) -> int:
    """Write a CIF image holding one data track to ``out`` and return its size.

    ``data`` yields the disc (an ISO 9660 or UDF image) in pieces of any size, ``sectors``
    2048-byte sectors in all; a last, partial sector is padded with zeros.
    """
    layout = Layout(layout)
    if not MIN_SECTORS <= sectors <= MAX_SECTORS:
        raise UnsupportedError(
            f"a CIF image holds a disc of {MIN_SECTORS} sectors up to about 2 GiB; "
            f"this one has {sectors} sectors"
        )
    prefix = _prefix(sectors, layout)
    out.write(prefix)
    lba = 0

    def put(view: memoryview) -> None:
        nonlocal lba
        parts: list[bytes | memoryview] = []
        for at in range(0, len(view), USER):
            if lba < 16:
                parts.append(_SUB_SYSTEM)
            else:
                parts.append(_SUB_LAST if lba + 1 == sectors else _SUB_DATA)
            parts.append(view[at : at + USER])
            lba += 1
        if lba > sectors:
            raise ValueError(f"more than {sectors} sectors of data")
        out.write(b"".join(parts))

    pending = b""
    for piece in data:
        block = pending + piece if pending else piece
        whole = len(block) - len(block) % USER
        put(memoryview(block)[:whole])
        pending = bytes(block[whole:])
    if pending:
        put(memoryview(pending.ljust(USER, b"\0")))
    if lba != sectors:
        raise ValueError(f"{lba} sectors of data instead of {sectors}")
    suffix = _suffix(sectors, layout)
    out.write(suffix)
    return len(prefix) + sectors * STRIDE + len(suffix)
