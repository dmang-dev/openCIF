"""Copy files from a disc to a folder, without letting names on the disc escape it."""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field

from .cif import PathLike
from .errors import CifError, UnsafePathError
from .iso9660 import IsoEntry, IsoImage

_RESERVED = re.compile(r"(CON|PRN|AUX|NUL|COM[0-9¹²³]|LPT[0-9¹²³]|CONIN\$|CONOUT\$)(?=\.|\Z)", re.I)


@dataclass
class ExtractReport:
    """What :func:`extract` did."""

    files: int = 0
    dirs: int = 0
    bytes: int = 0
    #: (path on the disc, name written) of names Windows does not allow.
    renamed: list[tuple[str, str]] = field(default_factory=list)
    #: Paths on the disc that were left out: symbolic links.
    skipped: list[str] = field(default_factory=list)


def _host_name(name: str, windows: bool = os.name == "nt") -> str:
    """The name to give a file. Names that could lead out of the folder are refused; ones that
    are only illegal on Windows are changed."""
    if name in ("", ".", "..") or re.search(r"[/\\\0]", name):
        raise UnsafePathError(f"unsafe name on the disc: {name!r}")
    if windows:
        name = re.sub(r'[<>:"|?*\x01-\x1f]', "_", name)
        name = re.sub(r"[ .]+\Z", lambda m: "_" * len(m[0]), name)
        name = _RESERVED.sub(r"\1_", name, count=1) if _RESERVED.match(name) else name
    return name


def _inside(path: str, folder: str) -> bool:
    try:
        common = os.path.commonpath((os.path.realpath(path), folder))
        return os.path.normcase(common) == os.path.normcase(folder)
    except ValueError:  # different drives
        return False


def _set_date(target: str, entry: IsoEntry) -> None:
    if entry.modified is None:
        return
    seconds = int(entry.modified.timestamp())
    try:
        os.utime(target, (seconds, seconds))
    except (OSError, OverflowError):
        pass  # a date this file system cannot hold


def extract(
    image: IsoImage,
    dest: PathLike,
    paths: Iterable[str] = (),
    *,
    overwrite: bool = False,
) -> ExtractReport:
    """Extract everything, or the given files and folders, into ``dest`` with their dates.

    A path that is given is written straight into ``dest`` under its own name. Everything is
    checked before anything is written: unsafe names, names that clash, files that exist.
    """
    report = ExtractReport()
    chosen = list({e.path: e for e in map(image.get, paths)}.values()) or [image.root]
    top = os.path.realpath(os.fspath(dest))
    fold = sys.platform in ("win32", "darwin")
    plan: dict[str, tuple[str, IsoEntry]] = {}

    def add(entry: IsoEntry, folder: str) -> str:
        name = _host_name(entry.name)
        if name != entry.name:
            report.renamed.append((entry.path, name))
        target = os.path.join(folder, name)
        if entry.is_symlink:
            report.skipped.append(entry.path)
            return target
        key = target.casefold() if fold else target
        if key in plan:
            raise CifError(f"/{plan[key][1].path} and /{entry.path} would both be {target}")
        if os.path.lexists(target):
            # A link already in the folder could lead out of it.
            if not _inside(target, top):
                raise UnsafePathError(f"{target} leads outside {top}")
            if not entry.is_dir and not overwrite:
                raise CifError(f"{target} already exists")
        plan[key] = target, entry
        return target

    for start in chosen:
        folders = {start.path: top if start is image.root else add(start, top)}
        if start.is_dir:
            for entry in image.walk(start):
                folders[entry.path] = add(entry, folders[entry.parent])

    os.makedirs(top, exist_ok=True)
    for target, entry in plan.values():
        if entry.is_dir:
            os.makedirs(target, exist_ok=True)
            report.dirs += 1
            continue
        out = open(target, "wb")
        try:
            with out:
                for piece in image.iter_data(entry):
                    out.write(piece)
        except BaseException:
            os.unlink(target)  # half a file
            raise
        _set_date(target, entry)
        report.files += 1
        report.bytes += entry.size
    # Last, as writing into a folder changes its date; the deepest first.
    for target, entry in reversed(plan.values()):
        if entry.is_dir:
            _set_date(target, entry)
    return report
