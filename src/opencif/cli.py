"""The ``opencif`` command."""

from __future__ import annotations

import argparse
import dataclasses
import io
import json
import os
import sys
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from . import __version__
from .cif import CifImage, Layout, Track
from .convert import cif_to_iso, folder_to_cif, iso_to_cif
from .errors import CifError
from .extract import extract
from .iso9660 import IsoEntry


def _show(name: str) -> str:
    """A name from a disc, safe to print: control characters are escaped."""
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in name)


def _warn(message: str) -> None:
    print(f"opencif: warning: {message}", file=sys.stderr)


def _dump(data: object) -> None:
    print(json.dumps(data, indent=2))


def _iso_date(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


def _date(d: datetime | None) -> str:
    return d.strftime("%Y-%m-%d %H:%M:%S") if d else "-"


def _track_json(t: Track) -> dict[str, Any]:
    return {
        "number": t.number,
        "filesystem": t.filesystem,
        "mode": t.mode,
        "layout": t.layout,
        "sectors": t.sectors if t.is_data else None,
        "data_offset": t.data_offset if t.is_data else None,
        "stored_bytes": t.chunk.size,
        "truncated": t.chunk.truncated,
    }


def _info(args: argparse.Namespace) -> None:
    with CifImage(args.image) as image:
        volume: dict[str, Any] | None = None
        volume_error: str | None = None
        track = image.data_track
        if track is not None:
            try:
                fs = image.filesystem()
                volume = {
                    "label": fs.volume_id,
                    "names": "Joliet"
                    if fs.joliet
                    else "Rock Ridge"
                    if fs.rock_ridge
                    else "ISO 9660",
                    "application": fs.application,
                    "publisher": fs.publisher,
                    "preparer": fs.preparer,
                    "created": _iso_date(fs.created),
                    "sectors": fs.volume_sectors,
                }
            except CifError as e:
                volume_error = str(e)
        if args.json:
            _dump(
                {
                    "path": args.image,
                    "size": image.size,
                    "chunks": [dataclasses.asdict(c) for c in image.chunks],
                    "disc": dataclasses.asdict(image.disc) if image.disc else None,
                    "tracks": [_track_json(t) for t in image.tracks],
                    "volume": volume,
                    "volume_error": volume_error,
                }
            )
            return
        print(f"image        {args.image}")
        print(f"size         {image.size} bytes")
        chunks = ", ".join(f"{_show(c.form.strip())} ({c.size})" for c in image.chunks)
        print(f"chunks       {chunks}")
        if image.disc:
            print(f"sessions     {image.disc.sessions}")
            for i, r in enumerate(image.disc.tracks, 1):
                print(
                    f"listed {i:<5} session {r.session}, {r.length} sectors of "
                    f"{r.sector_size} bytes, pregap {r.pregap}"
                )
        for t in image.tracks:
            if t.is_data:
                what = f"{t.filesystem}, {t.mode}, {t.sectors} sectors, {t.layout} layout"
            else:
                what = f"no file system found (audio?), {t.chunk.size} bytes"
            print(f"track {t.number:<6} {what}{', cut short' if t.chunk.truncated else ''}")
        if volume:
            print(f"label        {_show(volume['label'])}")
            print(f"names        {volume['names']}")
            if volume["application"]:
                print(f"application  {_show(volume['application'])}")
            if volume["created"]:
                print(f"created      {volume['created']}")
        elif volume_error:
            print(f"volume       {volume_error}")


def _entry_json(e: IsoEntry) -> dict[str, Any]:
    return {
        "path": e.path,
        "type": "dir" if e.is_dir else "symlink" if e.is_symlink else "file",
        "size": e.size,
        "modified": _iso_date(e.modified),
        "hidden": e.hidden,
    }


def _ls(args: argparse.Namespace) -> None:
    with CifImage(args.image) as image:
        fs = image.filesystem()
        start = fs.get(args.path)
        entries = list(fs.walk(start)) if start.is_dir else [start]
        if args.json:
            _dump([_entry_json(e) for e in entries])
            return
        for e in entries:
            size = "<DIR>" if e.is_dir else "<LINK>" if e.is_symlink else str(e.size)
            print(f"{_date(e.modified):<19}  {size:>12}  {_show(e.path)}{'/' if e.is_dir else ''}")


def _extract(args: argparse.Namespace) -> None:
    with CifImage(args.image) as image:
        report = extract(image.filesystem(), args.output, args.paths, overwrite=args.force)
    for path, name in report.renamed:
        _warn(f"{_show(path)} was written as {_show(name)}")
    for path in report.skipped:
        _warn(f"{_show(path)} is a symbolic link and was left out")
    if args.json:
        _dump(dataclasses.asdict(report))
    else:
        print(
            f"extracted {report.files} files and {report.dirs} folders "
            f"({report.bytes} bytes) to {args.output}"
        )


def _to_iso(args: argparse.Namespace) -> None:
    size = cif_to_iso(args.image, args.iso, overwrite=args.force)
    print(f"wrote {args.iso} ({size} bytes)")


def _from_iso(args: argparse.Namespace) -> None:
    size = iso_to_cif(args.iso, args.image, layout=args.layout, overwrite=args.force)
    print(f"wrote {args.image} ({size} bytes)")


def _create(args: argparse.Namespace) -> None:
    report = folder_to_cif(
        args.folder, args.image, volume_id=args.label, layout=args.layout, overwrite=args.force
    )
    for path, name in report.renamed:
        _warn(f"{_show(path)} is named {_show(name)} on the disc")
    if args.json:
        _dump(dataclasses.asdict(report))
    else:
        print(
            f"wrote {args.image} ({report.image_size} bytes): "
            f"{report.files} files and {report.dirs} folders"
        )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="opencif",
        description="Read, extract, convert and create Easy CD Creator (CIF) disc images.",
    )
    parser.add_argument("--version", action="version", version=f"opencif {__version__}")
    sub = parser.add_subparsers(title="commands", required=True, metavar="COMMAND")

    as_json = argparse.ArgumentParser(add_help=False)
    as_json.add_argument("--json", action="store_true", help="print the result as JSON")
    force = argparse.ArgumentParser(add_help=False)
    force.add_argument("-f", "--force", action="store_true", help="overwrite existing files")
    layout = argparse.ArgumentParser(add_help=False)
    layout.add_argument(
        "--layout",
        choices=[x.value for x in Layout],
        default=Layout.ROXIO.value,
        help="where the sectors go: roxio (default; the one libmirage reads) or ecc4 "
        "(Easy CD Creator 4's own)",
    )

    p = sub.add_parser("info", parents=[as_json], help="show the chunks, tracks and volume")
    p.add_argument("image", help="CIF image")
    p.set_defaults(run=_info)

    p = sub.add_parser("ls", parents=[as_json], help="list the files, with sizes and dates")
    p.add_argument("image", help="CIF image")
    p.add_argument("path", nargs="?", default="", help="file or folder to list (default: all)")
    p.set_defaults(run=_ls)

    p = sub.add_parser("extract", parents=[as_json, force], help="copy files out of the image")
    p.add_argument("image", help="CIF image")
    p.add_argument("paths", nargs="*", help="files or folders to extract (default: all)")
    p.add_argument("-o", "--output", default=".", help="folder to extract to (default: this one)")
    p.set_defaults(run=_extract)

    p = sub.add_parser("to-iso", parents=[force], help="convert a CIF image to an ISO")
    p.add_argument("image", help="CIF image")
    p.add_argument("iso", help="ISO file to write")
    p.set_defaults(run=_to_iso)

    p = sub.add_parser("from-iso", parents=[force, layout], help="convert an ISO to a CIF image")
    p.add_argument("iso", help="ISO 9660 or UDF image")
    p.add_argument("image", help="CIF image to write")
    p.set_defaults(run=_from_iso)

    p = sub.add_parser(
        "create", parents=[as_json, force, layout], help="make a CIF image from a folder"
    )
    p.add_argument("folder", help="folder whose contents go on the disc")
    p.add_argument("image", help="CIF image to write")
    p.add_argument("-l", "--label", default="", help="volume label (default: CDROM)")
    p.set_defaults(run=_create)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command line and return the exit status."""
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):  # names the console's encoding lacks
            stream.reconfigure(errors="backslashreplace")
    args = _parser().parse_args(argv)
    try:
        args.run(args)
        sys.stdout.flush()
    except BrokenPipeError:  # the reader (head, say) has had enough
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
    except (CifError, OSError) as e:
        print(f"opencif: {e}", file=sys.stderr)
        return 1
    return 0
