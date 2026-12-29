"""The ISO 9660 reader and builder, and safe extraction."""

from __future__ import annotations

import io
import os
import struct
import sys
from datetime import datetime, timedelta, timezone

import pytest

from opencif import CifError, IsoBuilder, IsoError, IsoImage, UnsafePathError, extract
from opencif.extract import _host_name
from opencif.isobuild import _record

WHEN = datetime(1999, 12, 31, 23, 59, 58, tzinfo=timezone.utc)


def utf16(s: str) -> bytes:
    return s.encode("utf-16-be")


def patched(iso: bytes, old: str, new: str) -> IsoImage:
    """The disc with a Joliet name changed (to one of the same length)."""
    assert len(old) == len(new)
    assert utf16(old) in iso
    return IsoImage(io.BytesIO(iso.replace(utf16(old), utf16(new))))


def test_names_sizes_and_dates(tree, iso):
    fs = IsoImage(io.BytesIO(iso))
    assert fs.joliet
    assert fs.volume_id == "CDTEST"
    assert fs.application == "OPENCIF"
    assert fs.volume_sectors * 2048 == len(iso)
    entries = {e.path: e for e in fs.walk()}
    assert set(entries) == {p.relative_to(tree).as_posix() for p in tree.rglob("*")}
    for path, e in entries.items():
        host = tree / path
        assert e.is_dir == host.is_dir()
        assert e.size == (0 if e.is_dir else host.stat().st_size)
        assert e.modified is not None
        assert e.modified.timestamp() == int(host.stat().st_mtime)
    assert fs.read("readme.txt") == b"hello\r\n"  # case does not matter
    assert fs.get("/sub/deeper/").is_dir
    for bad in ("nope", "README.TXT/x"):
        with pytest.raises(IsoError, match="no such file"):
            fs.get(bad)


def test_plain_iso_names(tree, iso):
    fs = IsoImage(io.BytesIO(iso), joliet=False)
    assert not fs.joliet
    names = [e.name for e in fs.listdir("MANY")]
    assert len(set(names)) == 150  # IMG_00001.JPG and the rest all start with "IMG_0000"
    paths = [e.path for e in fs.walk()]
    assert all(
        len(base) <= 8 and len(ext) <= 3 and set(base + ext) <= set(ALLOWED)
        for p in paths
        for base, _, ext in [p.rpartition("/")[2].partition(".")]
    )
    # Records are in order, as ISO 9660 requires.
    assert names == sorted(names)
    assert fs.read("BIG.BIN") == (tree / "big.bin").read_bytes()


ALLOWED = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"


def test_path_tables_agree_with_the_directories(iso):
    for lba, joliet in ((16, False), (17, True)):
        d = iso[lba * 2048 : (lba + 1) * 2048]
        (size,) = struct.unpack_from("<I", d, 132)
        (little,) = struct.unpack_from("<I", d, 140)
        (big,) = struct.unpack_from(">I", d, 148)
        tables = []
        for at, endian in ((little, "<"), (big, ">")):
            table, pos, rows = iso[at * 2048 :][:size], 0, []
            while pos < size:
                n, _, extent, parent = struct.unpack_from(f"{endian}BBIH", table, pos)
                rows.append((table[pos + 8 : pos + 8 + n], extent, parent))
                pos += 8 + n + n % 2
            tables.append(rows)
        assert tables[0] == tables[1]
        fs = IsoImage(io.BytesIO(iso), joliet=joliet)
        folders = {fs.root.extents[0][0]} | {e.extents[0][0] for e in fs.walk() if e.is_dir}
        assert {row[1] for row in tables[0]} == folders


def test_same_input_same_disc(tree):
    a, b = (b"".join(IsoBuilder(tree, created=WHEN).blocks()) for _ in range(2))
    assert a == b
    assert IsoImage(io.BytesIO(a)).created == WHEN
    assert IsoImage(io.BytesIO(a)).volume_id == "CDROM"


def test_names_joliet_cannot_hold(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    stem = "n" * 70
    for i in range(3):
        (src / f"{stem}{i}").write_bytes(b"%d" % i)
    disc = IsoBuilder(src)
    assert len(disc.renamed) == 3
    fs = IsoImage(io.BytesIO(b"".join(disc.blocks())))
    contents = {e.name: fs.read(e) for e in fs.walk()}
    assert set(contents) == {"n" * 64, "n" * 62 + "~1", "n" * 62 + "~2"}
    assert sorted(contents.values()) == [b"0", b"1", b"2"]
    assert dict(disc.renamed) == {f"{stem}{contents[n].decode()}": n for n in contents}


def test_empty_folder(tmp_path):
    (tmp_path / "e").mkdir()
    fs = IsoImage(io.BytesIO(b"".join(IsoBuilder(tmp_path / "e").blocks())))
    assert list(fs.walk()) == []
    with pytest.raises(CifError):
        IsoBuilder(__file__)


def test_file_that_changes_size(tmp_path):
    f = tmp_path / "f"
    for size in (1, 3):
        f.write_bytes(b"12")
        disc = IsoBuilder(tmp_path)
        f.write_bytes(b"x" * size)
        with pytest.raises(CifError, match="changed size"):
            list(disc.blocks())


@pytest.mark.skipif(sys.platform == "win32", reason="making links needs a privilege on Windows")
def test_links_in_the_source_folder(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "f").write_bytes(b"data")
    (src / "link").symlink_to("f")
    fs = IsoImage(io.BytesIO(b"".join(IsoBuilder(src).blocks())))
    assert fs.read("link") == b"data"
    (src / "loop").symlink_to(src)
    with pytest.raises(CifError, match="links back"):
        IsoBuilder(src)


# --- Hand-made discs ----------------------------------------------------------------------


def handmade(records: list[bytes], extra: dict[int, bytes], root_su: bytes = b"") -> IsoImage:
    """A disc with only a primary descriptor: the root is sector 20, ``extra`` the others."""
    pvd = bytearray(2048)
    pvd[0:7] = b"\1CD001\1"
    struct.pack_into("<H", pvd, 128, 2048)
    pvd[156:190] = _record(b"\0", 20, 2048, WHEN, True)
    dot = with_su(_record(b"\0", 20, 2048, WHEN, True), root_su)
    sectors = {16: bytes(pvd), 17: b"\xffCD001\1", **extra}
    sectors[20] = dot + _record(b"\1", 20, 2048, WHEN, True) + b"".join(records)
    last = max(sectors)
    return IsoImage(
        io.BytesIO(b"".join(sectors.get(i, b"").ljust(2048, b"\0") for i in range(last + 1)))
    )


def with_su(rec: bytes, su: bytes) -> bytes:
    su += b"\0" * (len(su) % 2)
    return bytes([len(rec) + len(su)]) + rec[1:] + su


def susp(sig: bytes, data: bytes) -> bytes:
    return sig + bytes([4 + len(data), 1]) + data


def test_multi_extent_file():
    first = bytearray(_record(b"BIG.BIN;1", 21, 2048, WHEN, False))
    first[25] |= 0x80
    fs = handmade(
        [bytes(first), _record(b"BIG.BIN;1", 23, 5, WHEN, False), _record(b"Z.;1", 0, 0, WHEN, 0)],
        {21: b"a" * 2048, 23: b"b" * 5},
    )
    assert [(e.name, e.size) for e in fs.listdir()] == [("BIG.BIN", 2053), ("Z", 0)]
    assert fs.read("BIG.BIN") == b"a" * 2048 + b"b" * 5


def test_rock_ridge(tmp_path):
    sp = b"SP\7\1\xbe\xef\0"
    cont = susp(b"NM", b"\0name.txt")
    ce = susp(b"CE", b"".join(struct.pack("<I", v) + bytes(4) for v in (22, 100, len(cont))))
    long_name = with_su(
        _record(b"LONG.TXT;1", 21, 4, WHEN, False), susp(b"NM", b"\1a long ") + ce
    )
    link = with_su(
        _record(b"LINK.;1", 0, 0, WHEN, False), susp(b"NM", b"\0link") + susp(b"SL", b"\0\0\0")
    )
    child = susp(b"NM", b"\0deep") + susp(b"CL", struct.pack("<I", 23) + struct.pack(">I", 23))
    placeholder = with_su(_record(b"DEEP.;1", 0, 0, WHEN, False), child)
    moved = with_su(_record(b"RR_MOVED", 23, 2048, WHEN, True), susp(b"RE", b""))
    fs = handmade(
        [long_name, link, placeholder, moved],
        {
            21: b"data",
            22: bytes(100) + cont,
            23: _record(b"\0", 23, 2048, WHEN, True)
            + _record(b"\1", 20, 2048, WHEN, True)
            + _record(b"IN.TXT;1", 21, 3, WHEN, False),
        },
        sp,
    )
    assert fs.rock_ridge
    assert [e.path for e in fs.walk()] == ["a long name.txt", "link", "deep", "deep/IN.TXT"]
    assert fs.read("deep/IN.TXT") == b"dat"
    report = extract(fs, tmp_path / "out")
    assert report.skipped == ["link"]
    assert (report.files, report.dirs) == (2, 1)
    assert not (tmp_path / "out" / "link").exists()


def test_dates_with_a_time_zone():
    rec = bytearray(_record(b"A.;1", 0, 0, WHEN, False))
    rec[24] = 256 - 32  # 8 hours behind UTC
    blank = bytearray(_record(b"B.;1", 0, 0, WHEN, False))
    blank[18:25] = bytes(7)
    a, b = handmade([bytes(rec), bytes(blank)], {}).listdir()
    assert a.modified == WHEN + timedelta(hours=8)
    assert b.modified is None


def test_damaged_discs():
    with pytest.raises(IsoError):
        IsoImage(io.BytesIO(bytes(40 * 2048)))
    loop = handmade([_record(b"LOOP", 20, 2048, WHEN, True)], {})
    with pytest.raises(IsoError, match="contains itself"):
        list(loop.walk())
    beyond = handmade([_record(b"A.;1", 5000, 10, WHEN, False)], {})
    with pytest.raises(IsoError, match="cut short"):
        beyond.read("A")
    with pytest.raises(IsoError, match="damaged record"):
        handmade([b"\x05abcd"], {}).listdir()


# --- Extraction ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["../evil.tx", "..\\evil.tx", "/abs/ev.tx", "nul\0name.x"])
def test_unsafe_names_write_nothing(iso, tmp_path, name):
    out = tmp_path / "a" / "out"
    with pytest.raises(UnsafePathError):
        extract(patched(iso, "README.TXT", name), out)
    assert not out.exists()
    assert not (tmp_path / "a").exists()


def test_dot_dot_folder(iso, tmp_path):
    # A folder called ".." (the source folder "and" with its name cut to two characters).
    evil = iso.replace(b"\x06" + utf16("and"), b"\x04" + utf16("..") + b"\0\0")
    assert evil != iso
    with pytest.raises(UnsafePathError):
        extract(IsoImage(io.BytesIO(evil)), tmp_path / "out")
    assert not (tmp_path / "out").exists()


def test_host_names():
    for bad in ("", ".", "..", "a/b", "a\\b", "\0"):
        for windows in (False, True):
            with pytest.raises(UnsafePathError):
                _host_name(bad, windows)
    assert _host_name("a:b?", False) == "a:b?"
    for name, safe in {
        "C:evil": "C_evil",
        "a?*<>|\"\x01": "a_______",
        "dots. .": "dots___",
        "con": "con_",
        "Aux.c": "Aux_.c",
        "console.log": "console.log",
        "plain.txt": "plain.txt",
    }.items():
        assert _host_name(name, True) == safe


def test_extract_some(iso, tmp_path):
    fs = IsoImage(io.BytesIO(iso))
    out = tmp_path / "out"
    report = extract(fs, out, ["sub/deeper", "README.TXT", "readme.txt"])
    assert (report.files, report.dirs) == (2, 4)
    assert {p.name for p in out.iterdir()} == {"deeper", "README.TXT"}
    assert (out / "deeper/and/deeper/still/leaf.txt").read_bytes() == b"leaf"


def test_overwriting(iso, tmp_path):
    fs = IsoImage(io.BytesIO(iso))
    (tmp_path / "over.bin").write_bytes(b"mine")
    with pytest.raises(CifError, match="already exists"):
        extract(fs, tmp_path, ["README.TXT", "over.bin"])
    assert not (tmp_path / "README.TXT").exists()  # checked before anything is written
    assert (tmp_path / "over.bin").read_bytes() == b"mine"
    extract(fs, tmp_path, ["over.bin"], overwrite=True)
    assert (tmp_path / "over.bin").stat().st_size == 2049


@pytest.mark.skipif(sys.platform == "win32", reason="making links needs a privilege on Windows")
def test_links_in_the_target_folder(iso, tmp_path):
    out, elsewhere = tmp_path / "out", tmp_path / "elsewhere"
    out.mkdir()
    elsewhere.mkdir()
    os.symlink(elsewhere, out / "sub")
    with pytest.raises(UnsafePathError):
        extract(IsoImage(io.BytesIO(iso)), out, overwrite=True)
    assert list(elsewhere.iterdir()) == []


def test_names_that_clash(iso, tmp_path):
    fs = patched(iso, "exact.bin", "empty.dat")
    with pytest.raises(CifError, match="would both be"):
        extract(fs, tmp_path / "out")
