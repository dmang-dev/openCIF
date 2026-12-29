"""Build an ISO 9660 + Joliet disc from a folder, as a stream of sectors.

Everything is laid out first, so the size is known before anything is written and the disc can
go straight into a CIF without a temporary ISO. Dates are stored in UTC, to the second.
"""

from __future__ import annotations

import os
import stat
import struct
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .cif import PathLike
from .errors import CifError, UnsupportedError

SECTOR = 2048
_MAX_FILE = 0xFFFFF800
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_D_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_")


@dataclass
class _Tree:
    """Where a folder is in one of the two directory trees."""

    lba: int = 0
    size: int = 0


@dataclass
class _Node:
    host: str
    name: str
    is_dir: bool
    size: int
    mtime: datetime
    parent: _Node | None
    children: list[_Node] = field(default_factory=list)
    #: Identifiers on the disc: plain, and Joliet.
    ids: list[bytes] = field(default_factory=lambda: [b"", b""])
    joliet_name: str = ""
    trees: tuple[_Tree, _Tree] = field(default_factory=lambda: (_Tree(), _Tree()))
    lba: int = 0

    def path(self) -> str:
        above = self.parent.path() if self.parent else ""
        return f"{above}/{self.name}" if above else self.name


def _file_key(path: PathLike, st: os.stat_result) -> object:
    """What identifies a file however its path is spelled. Some network file systems have no
    file numbers, so there the resolved path has to do."""
    return (st.st_dev, st.st_ino) if st.st_ino else os.path.normcase(os.path.realpath(path))


def _scan(folder: str, skip: Iterable[PathLike]) -> list[_Node]:
    """The tree under ``folder``, parents first. Links are followed."""
    top = os.stat(folder)
    if not stat.S_ISDIR(top.st_mode):
        raise CifError(f"{folder} is not a folder")
    skipped = {_file_key(p, os.stat(p)) for p in skip if os.path.exists(p)}

    def mtime(st: os.stat_result) -> datetime:
        try:
            return _EPOCH + timedelta(seconds=st.st_mtime_ns // 10**9)
        except OverflowError:
            return _EPOCH

    root = _Node(folder, "", True, 0, mtime(top), None)
    nodes = [root]
    above: dict[int, tuple[object, ...]] = {id(root): (_file_key(folder, top),)}
    for node in nodes:  # grows as folders are found
        if not node.is_dir:
            continue
        for name in sorted(os.listdir(node.host)):
            host = os.path.join(node.host, name)
            st = os.stat(host)
            key = _file_key(host, st)
            if key in skipped:
                continue
            is_dir = stat.S_ISDIR(st.st_mode)
            if not is_dir and not stat.S_ISREG(st.st_mode):
                raise UnsupportedError(f"{host} is neither a file nor a folder")
            if not is_dir and st.st_size > _MAX_FILE:
                raise UnsupportedError(f"{host} is 4 GiB or more, too big for ISO 9660")
            if is_dir and key in above[id(node)]:
                raise CifError(f"{host} links back to a folder that contains it")
            child = _Node(host, name, is_dir, 0 if is_dir else st.st_size, mtime(st), node)
            if is_dir:
                above[id(child)] = (*above[id(node)], key)
            node.children.append(child)
            nodes.append(child)
    return nodes


def _d_chars(s: str, limit: int) -> str:
    # str.upper() can lengthen a string ("ß"), so only ASCII letters are changed.
    up = (chr(ord(c) - 32) if "a" <= c <= "z" else c for c in s[:limit])
    return "".join(c if c in _D_CHARS else "_" for c in up)


def _assign_iso_names(folder: _Node) -> None:
    """Unique level 1 names (``NAME.EXT;1``, folders ``NAME``) for a folder's children."""
    used: set[str] = set()
    counters: dict[tuple[str, str], int] = {}
    for n in folder.children:
        dot = -1 if n.is_dir else n.name.rfind(".")
        base, ext = (n.name[:dot], n.name[dot + 1 :]) if dot > 0 else (n.name, "")
        base, ext = _d_chars(base, 8) or "_", _d_chars(ext, 3)
        tail = "" if n.is_dir else f".{ext}"
        name = base + tail
        i = counters.get((base, tail), 0)
        while name in used:
            i += 1
            suffix = f"_{i}"
            name = base[: 8 - len(suffix)] + suffix + tail
        counters[base, tail] = i
        used.add(name)
        n.ids[0] = (name if n.is_dir else f"{name};1").encode("ascii")


def _cut(s: str, units: int) -> bytes:
    """``s`` as big-endian UTF-16, at most ``units`` long, without half a character at the end."""
    raw = s.encode("utf-16-be")[: units * 2]
    if raw and 0xD8 <= raw[-2] <= 0xDB:
        raw = raw[:-2]
    return raw


def _assign_joliet_names(folder: _Node) -> None:
    """Unique names of up to 64 UTF-16 units for a folder's children."""
    used: set[bytes] = set()
    counters: dict[bytes, int] = {}
    for n in folder.children:
        clean = "".join(
            "_" if c in "*/:;?\\" or c < " " or "\ud800" <= c <= "\udfff" else c for c in n.name
        )
        first = raw = _cut(clean, 64)
        i = counters.get(first, 0)
        while raw in used:
            i += 1
            suffix = f"~{i}"
            raw = _cut(clean, 64 - len(suffix)) + suffix.encode("utf-16-be")
        counters[first] = i
        used.add(raw)
        n.joliet_name = raw.decode("utf-16-be")
        n.ids[1] = raw if n.is_dir else raw + ";1".encode("utf-16-be")


def _both16(v: int) -> bytes:
    return struct.pack("<H", v) + struct.pack(">H", v)


def _both32(v: int) -> bytes:
    return struct.pack("<I", v) + struct.pack(">I", v)


def _record_date(t: datetime) -> bytes:
    year = min(max(t.year - 1900, 0), 255)
    return bytes((year, t.month, t.day, t.hour, t.minute, t.second, 0))


def _record(ident: bytes, lba: int, size: int, date: datetime, is_dir: bool) -> bytes:
    n = 33 + len(ident) + (1 - len(ident) % 2)
    head = (
        bytes((n, 0))
        + _both32(lba)
        + _both32(size)
        + _record_date(date)
        + bytes((2 if is_dir else 0, 0, 0))
        + _both16(1)
        + bytes((len(ident),))
    )
    return (head + ident).ljust(n, b"\0")


def _pack(records: Iterable[bytes]) -> bytes:
    """Directory records one after another, none crossing a sector boundary."""
    out = bytearray()
    for r in records:
        room = SECTOR - len(out) % SECTOR
        if len(r) > room:
            out += bytes(room)
        out += r
    return bytes(out) + _padding(len(out))


def _padding(n: int) -> bytes:
    return bytes(-n % SECTOR)


def _sectors(n: int) -> int:
    return (n + SECTOR - 1) // SECTOR


class IsoBuilder:
    """A disc made from ``folder``, whose contents go in the root.

    ``volume_id`` is the label: up to 32 of A-Z, 0-9 and ``_`` in ISO 9660, the first 16
    characters as they are in Joliet. ``created`` is the volume date (default: now). Files in
    ``skip`` are left out.
    """

    def __init__(
        self,
        folder: PathLike,
        *,
        volume_id: str = "",
        created: datetime | None = None,
        skip: Iterable[PathLike] = (),
    ) -> None:
        self._nodes = _scan(os.fspath(folder), skip)
        self._volume_id = volume_id.strip() or "CDROM"
        when = created or datetime.now(timezone.utc)
        self._created = when.astimezone(timezone.utc)
        for n in self._nodes:
            _assign_iso_names(n)
            _assign_joliet_names(n)

        self.files = sum(not n.is_dir for n in self._nodes)
        self.dirs = len(self._nodes) - self.files - 1
        #: Bytes in all the files together.
        self.bytes = sum(n.size for n in self._nodes)
        #: (path in the folder, name on the disc) of what Joliet could not name as it is.
        self.renamed = [
            (n.path(), n.joliet_name) for n in self._nodes[1:] if n.name != n.joliet_name
        ]

        # System area, primary and Joliet descriptors and their terminator, path tables,
        # directories, files.
        lba = 16 + 3
        self._orders = [self._path_order(t) for t in (0, 1)]
        self._table_lbas: list[tuple[int, int]] = []
        for t in (0, 1):
            size = _sectors(len(self._path_table(t, "<")))
            self._table_lbas.append((lba, lba + size))
            lba += 2 * size
        for t in (0, 1):
            for d in self._orders[t]:
                d.trees[t].size = len(self._directory(d, t))
                d.trees[t].lba = lba
                lba += _sectors(d.trees[t].size)
        for n in self._nodes:
            if not n.is_dir and n.size:
                n.lba = lba
                lba += _sectors(n.size)
        #: Size of the disc in 2048-byte sectors.
        self.sectors = lba
        if lba > 0xFFFFFFFF:
            raise UnsupportedError("the disc would be larger than 8 TiB")

    @staticmethod
    def _sorted(folder: _Node, tree: int) -> list[_Node]:
        return sorted(folder.children, key=lambda n: n.ids[tree])

    def _path_order(self, tree: int) -> list[_Node]:
        """Folders in path table order: by depth, then by parent, then by name."""
        order = [self._nodes[0]]
        for d in order:  # grows
            order += [n for n in self._sorted(d, tree) if n.is_dir]
        if len(order) > 0xFFFF:
            raise UnsupportedError("more than 65535 folders")
        return order

    def _path_table(self, tree: int, endian: str) -> bytes:
        number = {id(d): i for i, d in enumerate(self._orders[tree], 1)}
        out = bytearray()
        for d in self._orders[tree]:
            ident = d.ids[tree] or b"\0"
            parent = number[id(d.parent or d)]
            out += struct.pack(f"{endian}BBIH", len(ident), 0, d.trees[tree].lba, parent)
            out += ident + bytes(len(ident) % 2)
        return bytes(out)

    def _directory(self, d: _Node, tree: int) -> bytes:
        def folder(ident: bytes, n: _Node) -> bytes:
            return _record(ident, n.trees[tree].lba, n.trees[tree].size, n.mtime, True)

        records = [folder(b"\0", d), folder(b"\1", d.parent or d)]
        for n in self._sorted(d, tree):
            if n.is_dir:
                records.append(folder(n.ids[tree], n))
            else:
                records.append(_record(n.ids[tree], n.lba, n.size, n.mtime, False))
        return _pack(records)

    def _descriptor(self, tree: int) -> bytes:
        def text(s: str, size: int) -> bytes:
            if tree == 0:
                return s.encode("ascii").ljust(size)
            raw = _cut(s, size // 2)
            return (raw + b"\0 " * ((size - len(raw)) // 2)).ljust(size, b"\0")

        d = bytearray(SECTOR)
        d[0:7] = bytes((tree + 1,)) + b"CD001\1"
        d[8:40] = text("", 32)
        if tree == 0:
            d[40:72] = text(_d_chars(self._volume_id, 32), 32)
        else:
            label = "".join("_" if "\ud800" <= c <= "\udfff" else c for c in self._volume_id)
            d[40:72] = text(label, 32)
            d[88:91] = b"%/E"
        d[80:88] = _both32(self.sectors)
        d[120:124] = _both16(1)
        d[124:128] = _both16(1)
        d[128:132] = _both16(SECTOR)
        d[132:140] = _both32(len(self._path_table(tree, "<")))
        little, big = self._table_lbas[tree]
        struct.pack_into("<I", d, 140, little)
        struct.pack_into(">I", d, 148, big)
        root = self._nodes[0]
        d[156:190] = _record(b"\0", root.trees[tree].lba, root.trees[tree].size, root.mtime, True)
        for a, b in ((190, 318), (318, 446), (446, 574), (702, 739), (739, 776), (776, 813)):
            d[a:b] = text("", b - a)
        d[574:702] = text("OPENCIF", 128)
        date = f"{self._created:%m%d%H%M%S}00".encode("ascii")
        date = f"{self._created.year:04d}".encode("ascii") + date + b"\0"
        d[813:830] = d[830:847] = date  # created, modified
        d[847:864] = d[864:881] = b"0" * 16 + b"\0"  # no expiry, no effective date
        d[881] = 1
        return bytes(d)

    def blocks(self) -> Iterator[bytes]:
        """The disc, in order, in pieces that are whole numbers of sectors."""
        yield bytes(16 * SECTOR)
        yield self._descriptor(0)
        yield self._descriptor(1)
        yield b"\xffCD001\1".ljust(SECTOR, b"\0")
        for t in (0, 1):
            for endian in "<>":
                table = self._path_table(t, endian)
                yield table + _padding(len(table))
        for t in (0, 1):
            for d in self._orders[t]:
                yield self._directory(d, t)
        for n in self._nodes:
            if not n.is_dir and n.size:
                yield from self._contents(n)

    @staticmethod
    def _contents(n: _Node) -> Iterator[bytes]:
        left = n.size
        with open(n.host, "rb") as f:
            while left:
                want = min(left, 1 << 20)
                data = f.read(want)
                if len(data) < want:
                    raise CifError(f"{n.host} changed size while the disc was being built")
                left -= want
                yield data + _padding(want)
            if f.read(1):
                raise CifError(f"{n.host} changed size while the disc was being built")
