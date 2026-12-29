"""A reader for ISO 9660 discs: plain names, Joliet and Rock Ridge long names, multi-extent
files. It works on any seekable binary file, so also on plain ``.iso`` images."""

from __future__ import annotations

import os
import re
import struct
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import BinaryIO

from .errors import IsoError, UnsupportedError

SECTOR = 2048
_MAX_DIR = 64 << 20
_COPY = 1 << 20


@dataclass(frozen=True)
class IsoEntry:
    """A file or folder on the disc."""

    #: Path from the root, with ``/`` between names; empty for the root itself.
    path: str
    #: The last part of the path. A damaged or hostile disc can have a ``/`` in it.
    name: str
    is_dir: bool
    #: Bytes in the file; 0 for a folder.
    size: int
    #: The recorded date with its time zone, or None if it is blank or invalid.
    modified: datetime | None
    hidden: bool = False
    #: A Rock Ridge symbolic link. The target is not read.
    is_symlink: bool = False
    #: Where the contents are: (first sector, length in bytes) of each piece.
    extents: tuple[tuple[int, int], ...] = field(default=(), repr=False)
    interleaved: bool = field(default=False, repr=False)

    @property
    def parent(self) -> str:
        """The path of the folder it is in."""
        return self.path[: len(self.path) - len(self.name)].removesuffix("/")


def _text(b: bytes, joliet: bool = False) -> str:
    if joliet:
        return b[: len(b) & ~1].decode("utf-16-be", "replace").rstrip(" \0")
    return _decode(b).rstrip(" \0")


def _decode(b: bytes) -> str:
    # Names outside ASCII are not standard; Latin-1 at least keeps different ones different.
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return b.decode("latin-1")


def _zone(quarters: int) -> timezone:
    signed = quarters - 256 if quarters > 127 else quarters
    return timezone(timedelta(minutes=15 * signed)) if -48 <= signed <= 56 else timezone.utc


def _record_date(d: bytes) -> datetime | None:
    try:
        return datetime(1900 + d[0], d[1], d[2], d[3], d[4], d[5], tzinfo=_zone(d[6]))
    except ValueError:
        return None


def _descriptor_date(d: bytes) -> datetime | None:
    try:
        parts = [int(d[a:b]) for a, b in ((0, 4), (4, 6), (6, 8), (8, 10), (10, 12), (12, 14))]
        return datetime(*parts, tzinfo=_zone(d[16]))  # type: ignore[arg-type, misc]
    except ValueError:
        return None


class IsoImage:
    """The ISO 9660 file system in ``file``.

    Joliet names are used when the disc has them, then Rock Ridge ones, then the plain 8.3
    style names. ``joliet=False`` ignores Joliet.
    """

    def __init__(self, file: BinaryIO, *, joliet: bool = True) -> None:
        self._file = file
        self.size = file.seek(0, os.SEEK_END)
        pvd: bytes | None = None
        svd: bytes | None = None
        for lba in range(16, 80):
            if (lba + 1) * SECTOR > self.size:
                break
            d = self._read(lba * SECTOR, SECTOR)
            if d[1:6] != b"CD001" or d[0] == 255:
                break
            if d[0] == 1 and pvd is None:
                pvd = d
            elif d[0] == 2 and d[88:91] in (b"%/@", b"%/C", b"%/E"):
                svd = d
        if pvd is None:
            raise IsoError("the disc has no ISO 9660 file system (UDF-only discs are not read)")
        (block,) = struct.unpack_from("<H", pvd, 128)
        if block != SECTOR:
            raise UnsupportedError(f"ISO 9660 logical block size {block}")

        self.joliet = joliet and svd is not None
        desc = svd if self.joliet and svd is not None else pvd
        self.volume_id = _text(desc[40:72], self.joliet)
        self.system_id = _text(pvd[8:40])
        self.publisher = _text(desc[318:446], self.joliet)
        self.preparer = _text(desc[446:574], self.joliet)
        self.application = _text(desc[574:702], self.joliet)
        self.created = _descriptor_date(pvd[813:830])
        #: Sectors the file system says it has.
        (self.volume_sectors,) = struct.unpack_from("<I", pvd, 80)

        self.root = self._directory("", "", desc[156:190])
        self.rock_ridge = not self.joliet and self._has_rock_ridge()

    # --- Low level -----------------------------------------------------------------------

    def _read(self, offset: int, n: int) -> bytes:
        if offset + n > self.size:
            raise IsoError("the disc image is cut short: it ends before the data it lists")
        self._file.seek(offset)
        parts = []
        while n:
            piece = self._file.read(n)
            if not piece:
                raise IsoError("the disc image is cut short: it ends before the data it lists")
            parts.append(piece)
            n -= len(piece)
        return b"".join(parts)

    @staticmethod
    def _extent(rec: bytes) -> tuple[int, int]:
        lba, size = struct.unpack_from("<I4xI", rec, 2)
        return lba + rec[1], size  # past the extended attribute record, if any

    def _directory(self, path: str, name: str, rec: bytes) -> IsoEntry:
        date = _record_date(rec[18:25])
        return IsoEntry(path, name, True, 0, date, extents=(self._extent(rec),))

    def _has_rock_ridge(self) -> bool:
        first = self._read(self.root.extents[0][0] * SECTOR, SECTOR)
        su = self._system_use(first[: first[0]]) if first[0] >= 34 else b""
        return len(su) >= 7 and su[:2] == b"SP" and su[4:6] == b"\xbe\xef"

    @staticmethod
    def _system_use(rec: bytes) -> bytes:
        return rec[33 + rec[32] + (1 - rec[32] % 2) :]

    def _susp(self, area: bytes) -> Iterator[tuple[bytes, bytes]]:
        """The Rock Ridge fields of a record as (signature, field), continuations included."""
        for _ in range(32):
            following = None
            i = 0
            while i + 4 <= len(area):
                sig, n = area[i : i + 2], area[i + 2]
                if n < 4 or i + n > len(area) or sig == b"ST":
                    break
                if sig == b"CE" and n >= 28:
                    following = struct.unpack_from("<I4xI4xI", area, i + 4)
                else:
                    yield sig, area[i : i + n]
                i += n
            if following is None:
                return
            block, offset, length = following
            area = self._read(block * SECTOR + offset, min(length, 64 << 10))

    def _records(self, entry: IsoEntry) -> Iterator[bytes]:
        lba, size = entry.extents[0]
        if size > _MAX_DIR:
            raise IsoError(f"folder /{entry.path} is damaged: {size} bytes long")
        data = self._read(lba * SECTOR, size)
        pos = 0
        while pos < len(data):
            n = data[pos]
            if n == 0:  # records do not cross sectors: on to the next one
                pos = (pos // SECTOR + 1) * SECTOR
                continue
            rec = data[pos : pos + n]
            if len(rec) < n or n < 34 or 33 + rec[32] > n:
                raise IsoError(f"folder /{entry.path} has a damaged record")
            pos += n
            if rec[32] != 1 or rec[33] > 1:  # not "." or ".."
                yield rec

    def _entry(self, parent: str, rec: bytes) -> IsoEntry | None:
        raw = rec[33 : 33 + rec[32]]
        is_dir = bool(rec[25] & 2)
        if self.joliet:
            name = raw[: len(raw) & ~1].decode("utf-16-be", "replace")
        else:
            name = _decode(raw)
        if not is_dir:
            name = re.sub(r";\d*\Z", "", name)
            if not self.joliet:
                name = name.removesuffix(".")
        symlink = False
        moved: int | None = None
        if self.rock_ridge:
            long_name = b""
            for sig, f in self._susp(self._system_use(rec)):
                if sig == b"RE":
                    return None  # shown at its original place instead
                if sig == b"NM" and len(f) >= 5 and not f[4] & 0x06:
                    long_name += f[5:]
                elif sig == b"SL":
                    symlink = True
                elif sig == b"CL" and len(f) >= 12:
                    (moved,) = struct.unpack_from("<I", f, 4)
            if long_name:
                name = _decode(long_name)
        path = f"{parent}/{name}" if parent else name
        if moved is not None:  # a deep folder stored elsewhere: its own "." has its size
            dot = self._read(moved * SECTOR, 34)
            return self._directory(path, name, dot)
        extent = self._extent(rec)
        return IsoEntry(
            path,
            name,
            is_dir,
            0 if is_dir else extent[1],
            _record_date(rec[18:25]),
            bool(rec[25] & 1),
            symlink,
            (extent,),
            bool(rec[26] or rec[27]),
        )

    # --- Files ---------------------------------------------------------------------------

    def listdir(self, folder: str | IsoEntry = "") -> list[IsoEntry]:
        """What is in ``folder`` (default: the root), in disc order."""
        entry = self.get(folder) if isinstance(folder, str) else folder
        if not entry.is_dir:
            raise IsoError(f"/{entry.path} is not a folder")
        out: list[IsoEntry] = []
        continuing = False
        for rec in self._records(entry):
            item = self._entry(entry.path, rec)
            if item is None:
                continue
            if continuing and out:
                last = out[-1]
                out[-1] = replace(
                    last, size=last.size + item.size, extents=last.extents + item.extents
                )
            else:
                out.append(item)
            continuing = bool(rec[25] & 0x80)
        return out

    def walk(self, start: str | IsoEntry = "") -> Iterator[IsoEntry]:
        """Everything below ``start`` (default: the root), each folder before its contents."""
        entry = self.get(start) if isinstance(start, str) else start
        # A folder reached twice means a damaged or hostile disc: it could go on for ever.
        seen = {entry.extents[0][0]}
        stack = [iter(self.listdir(entry))]
        while stack:
            item = next(stack[-1], None)
            if item is None:
                stack.pop()
                continue
            yield item
            if item.is_dir:
                lba = item.extents[0][0]
                if lba in seen:
                    raise IsoError(f"folder /{item.path} is damaged: it contains itself")
                seen.add(lba)
                stack.append(iter(self.listdir(item)))

    def get(self, path: str) -> IsoEntry:
        """The file or folder at ``path``. Case matters only between names that differ in it."""
        entry = self.root
        for part in path.replace("\\", "/").split("/"):
            if part in ("", "."):
                continue
            items = self.listdir(entry) if entry.is_dir else []
            found = next((e for e in items if e.name == part), None) or next(
                (e for e in items if e.name.casefold() == part.casefold()), None
            )
            if found is None:
                raise IsoError(f"no such file on the disc: {path}")
            entry = found
        return entry

    def iter_data(self, file: str | IsoEntry) -> Iterator[bytes]:
        """The contents of a file, in pieces."""
        entry = self.get(file) if isinstance(file, str) else file
        if entry.is_dir:
            raise IsoError(f"/{entry.path} is a folder")
        if entry.interleaved:
            raise UnsupportedError(f"/{entry.path} is an interleaved file")
        for lba, size in entry.extents:
            done = 0
            while done < size:
                n = min(size - done, _COPY)
                yield self._read(lba * SECTOR + done, n)
                done += n

    def read(self, file: str | IsoEntry) -> bytes:
        """The whole contents of a file."""
        return b"".join(self.iter_data(file))
