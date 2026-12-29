"""Fixtures. Every image is made here: no third-party samples are committed or needed."""

from __future__ import annotations

import os
import random
from pathlib import Path

import pytest

from opencif import IsoBuilder

# An odd second and a date before the DST change, to catch rounding and time zone mistakes.
MTIME = 962_454_321


def snapshot(folder: Path) -> dict[str, tuple[bytes | None, int]]:
    """Every file and folder below ``folder``: its contents (None for a folder) and date."""
    return {
        p.relative_to(folder).as_posix(): (
            None if p.is_dir() else p.read_bytes(),
            int(p.stat().st_mtime),
        )
        for p in sorted(folder.rglob("*"))
    }


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """A folder with the awkward cases: empty files and folders, sector-sized files, long,
    clashing and non-ASCII names, and enough entries to fill several directory sectors."""
    root = tmp_path / "tree"
    rng = random.Random(1997)
    files = {
        "README.TXT": b"hello\r\n",
        "empty.dat": b"",
        "exact.bin": rng.randbytes(2048),
        "over.bin": rng.randbytes(2049),
        "big.bin": rng.randbytes(3 * 1024 * 1024 + 17),
        "no extension": b"x",
        ".hidden": b"dot",
        "two.dots.tar.gz": b"gz",
        "Résumé – 日本語 😀.txt": "naïve".encode(),
        "a rather long file name that Joliet still holds.document": b"long",
        "sub/deeper/and/deeper/still/leaf.txt": b"leaf",
        **{f"many/IMG_{i:05}.JPG": b"%d" % i for i in range(150)},
    }
    for name, data in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    (root / "empty folder").mkdir()
    # Folders last, as adding to one changes its date.
    paths = sorted(root.rglob("*"), key=lambda p: (p.is_dir(), -len(p.parts)))
    for i, p in enumerate(paths):
        os.utime(p, (MTIME + i, MTIME + i))
    return root


@pytest.fixture
def iso(tree: Path) -> bytes:
    return b"".join(IsoBuilder(tree, volume_id="CDTEST").blocks())


@pytest.fixture
def fake_iso() -> bytes:
    """40 sectors that are not a file system, except for a volume descriptor's identifier."""
    data = bytearray(b"".join(bytes([i]) * 2048 for i in range(40)))
    data[16 * 2048 : 16 * 2048 + 6] = b"\x01CD001"
    return bytes(data)
