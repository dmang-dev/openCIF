"""Convert between CIF and ISO files, and make a CIF from a folder."""

from __future__ import annotations

import os
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import BinaryIO

from .cif import USER, CifImage, Layout, PathLike, descriptor_filesystem, write_cif
from .errors import CifError, UnsupportedError
from .isobuild import IsoBuilder


@dataclass(frozen=True)
class CreateReport:
    """What :func:`folder_to_cif` put on the disc."""

    files: int
    dirs: int
    #: Bytes in all the files together.
    bytes: int
    #: Size of the CIF file.
    image_size: int
    #: (path in the folder, name on the disc) of what could not keep its name: Joliet names
    #: have at most 64 characters and none of ``* / : ; ? \\``.
    renamed: tuple[tuple[str, str], ...]


def _check_target(path: str, overwrite: bool) -> None:
    if os.path.isdir(path):
        raise CifError(f"{path} is a folder")
    if not overwrite and os.path.lexists(path):
        raise CifError(f"{path} already exists")


@contextmanager
def _output(path: str, overwrite: bool) -> Iterator[BinaryIO]:
    """A file that appears at ``path`` only once it is complete."""
    _check_target(path, overwrite)
    folder, name = os.path.split(path)
    tmp = os.path.join(folder, f".{name}.{secrets.token_hex(4)}.tmp")
    try:
        with open(tmp, "xb") as f:
            yield f
        _check_target(path, overwrite)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _not_same(src: str, dst: str) -> None:
    if os.path.exists(dst) and os.path.samefile(src, dst):
        raise CifError(f"{dst} is the file being read")


def _pieces(f: BinaryIO) -> Iterator[bytes]:
    while piece := f.read(1 << 20):
        yield piece


def cif_to_iso(cif: PathLike, iso: PathLike, *, overwrite: bool = False) -> int:
    """Write the first data track of ``cif`` as a plain ISO file and return its size."""
    src, dst = os.fspath(cif), os.fspath(iso)
    _not_same(src, dst)
    with CifImage(src) as image:
        track = image.data_track
        if track is not None and track.chunk.truncated:
            raise CifError(f"{src} is cut short: it ends in the middle of its data track")
        with image.open_data() as data, _output(dst, overwrite) as out:
            return sum(out.write(piece) for piece in _pieces(data))


def iso_to_cif(
    iso: PathLike,
    cif: PathLike,
    *,
    layout: Layout | str = Layout.ROXIO,
    overwrite: bool = False,
) -> int:
    """Wrap an ISO 9660 or UDF image in a one-track CIF and return the CIF's size."""
    src, dst = os.fspath(iso), os.fspath(cif)
    _not_same(src, dst)
    with open(src, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        f.seek(16 * USER)
        if descriptor_filesystem(f.read(8)) is None:
            raise UnsupportedError(
                f"{src} is not a disc image with 2048-byte sectors: "
                "no ISO 9660 or UDF volume descriptor at sector 16"
            )
        f.seek(0)
        with _output(dst, overwrite) as out:
            return write_cif(out, _pieces(f), (size + USER - 1) // USER, layout)


def folder_to_cif(
    folder: PathLike,
    cif: PathLike,
    *,
    volume_id: str = "",
    layout: Layout | str = Layout.ROXIO,
    created: datetime | None = None,
    overwrite: bool = False,
) -> CreateReport:
    """Make an ISO 9660 + Joliet disc from the contents of ``folder``, as a CIF.

    An older ``cif`` inside the folder is left off the disc. ``created`` is the volume's date
    (default: now); give one to get the same image from the same files every time.
    """
    dst = os.fspath(cif)
    _check_target(dst, overwrite)
    disc = IsoBuilder(folder, volume_id=volume_id, created=created, skip=(dst,))
    with _output(dst, overwrite) as out:
        size = write_cif(out, disc.blocks(), disc.sectors, layout)
    return CreateReport(disc.files, disc.dirs, disc.bytes, size, tuple(disc.renamed))
