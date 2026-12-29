# openCIF

[![CI](https://github.com/dmang-dev/openCIF/actions/workflows/ci.yml/badge.svg)](https://github.com/dmang-dev/openCIF/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.10%2B-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](https://github.com/dmang-dev/openCIF/blob/main/LICENSE)
[![Ruff](https://img.shields.io/badge/lint-ruff-261230)](https://github.com/astral-sh/ruff)
[![Checked with mypy](https://img.shields.io/badge/mypy-checked-2a6db2)](https://mypy-lang.org/)

Read, extract, convert and create **Easy CD Creator** disc images (`.cif`) in pure Python.

CIF is the disc image format of Adaptec, later Roxio, Easy CD Creator (about 1997 to 2002).
openCIF is a library and a command, `opencif`, that need nothing but the standard library.

(This has nothing to do with the *Crystallographic Information File*, which is also `.cif`.)

## Install

```bash
pip install opencif
```

Python 3.10 or later, on Windows, macOS and Linux.

## Command line

```bash
opencif info     disc.cif                     # chunks, sessions, tracks, volume label
opencif ls       disc.cif                     # every file, with its size and date
opencif ls       disc.cif DOCS                # only what is below one folder
opencif extract  disc.cif -o out              # everything, with its dates
opencif extract  disc.cif README.TXT DOCS -o out
opencif to-iso   disc.cif disc.iso            # a plain ISO, to mount or burn
opencif from-iso disc.iso disc.cif            # wrap an ISO 9660 or UDF image
opencif create   folder   disc.cif -l MYDISC  # a new disc from a folder
```

- `info`, `ls`, `extract` and `create` take `--json`.
- Nothing is overwritten without `--force`.
- `from-iso` and `create` take `--layout ecc4` for Easy CD Creator 4's own sector layout
  (see [below](#the-format)). The default, `roxio`, is the one more programs read.

The exit status is 0 on success, 1 on an error and 2 for a wrong command line.

## Library

```python
import opencif

with opencif.CifImage("disc.cif") as image:
    for track in image.tracks:
        print(track.number, track.filesystem, track.mode, track.sectors)

    data = image.open_data()  # the first data track as a seekable file: a plain ISO
    data.seek(16 * 2048)
    descriptor = data.read(2048)

    fs = image.filesystem()  # its ISO 9660 file system
    for entry in fs.walk():
        print(entry.path, entry.size, entry.modified)
    text = fs.read("README.TXT")
    opencif.extract(fs, "out")

opencif.cif_to_iso("disc.cif", "disc.iso")
opencif.iso_to_cif("disc.iso", "copy.cif", layout="ecc4")
opencif.folder_to_cif("folder", "new.cif", volume_id="MYDISC")
```

Every error openCIF raises about an image derives from `opencif.CifError`. The package is typed
(PEP 561).

## What is supported

| | Read | Write |
|---|---|---|
| One data track, 2056-byte sectors (Easy CD Creator 4) | yes | yes |
| One data track, 2332-byte sectors (Roxio 5) | yes | no |
| 2048 and 2336-byte sectors | yes | no |
| Several tracks or sessions, audio, Video CD | the first data track; the rest is only listed | no |
| ISO 9660, with Joliet or Rock Ridge names | yes | ISO 9660 + Joliet |
| UDF | `to-iso` only | `from-iso` only |

Limits worth knowing:

- Discs with several tracks or sessions are **untested**: no sample was available.
- An image holds up to about 2 GiB. Its size fields could go to 4 GiB, but some readers take
  them as signed.
- `create` stores names of up to 64 characters, without `* / : ; ? \`. Other names are changed,
  with a warning (`renamed` in the report).
- Dates are stored in UTC, to the second. `extract` restores them.
- `from-iso` pads an image that ends in a partial sector with zeros.
- `extract` refuses a disc with names that lead out of the target folder (`..`, `/`, `\`), and
  checks this before it writes anything. Symbolic links are left out. On Windows, names that
  Windows does not allow are changed, with a warning.

## The format

There is no published description. This one was worked out from files that various programs
wrote, for [SectorZero](https://github.com/dmang-dev/sectorzero), whose Rust code openCIF is
ported from. No other CIF reader's source was used.

A CIF file is a series of chunks:

| Offset | Size | |
|---|---|---|
| 0 | 4 | `RIFF` |
| 4 | 4 | size of everything after this field, little-endian |
| 8 | 4 | type: `imag`, `disc`, `info` or `ofs ` |
| 12 | 8 | zero in newer files, leftover memory in older ones |
| 20 | | contents, then a zero byte if the length is odd |

- `imag` comes first and is a placeholder.
- `disc` has a record for the disc, each session and each track. A record starts with its own
  length. A track's holds its length in sectors, stored sector size, pregap and an icon.
- `info` holds the sectors of a track. There is one for each track.
- `ofs `, in newer files, lists the offsets of the `info` chunks.

Sectors are stored in one of these ways:

| | Sector | Starts at | Track length |
|---|---|---|---|
| Easy CD Creator 4 (`ecc4`) | 2056: an 8-byte XA subheader, 2048 of data | 20 | includes the 150-sector pregap |
| Roxio 5 | 2332: subheader, then 2324 holding the data; the last is cut short | 12 | |
| What openCIF writes (`roxio`) | 2056: subheader, 2048 of data | 12 | the sectors stored |

Nothing reliable in the file says which one it is, so openCIF looks for the one that puts a
volume descriptor at sector 16, where every data disc has one.

### How it is checked

- The tests build discs, wrap them in each layout and read them back: files, sizes and dates.
- openCIF writes the same bytes as SectorZero from the same disc, in both layouts. WinImage 11
  opens SectorZero's images in both and extracts them correctly.
- In CI, [libmirage](https://cdemu.sourceforge.io/) (CDEmu's image library, run as a program)
  must read the data track of images in the `roxio` layout back as the original disc.

## Development

```bash
pip install -e ".[dev]"
pytest
ruff check src/ tests/
mypy src/opencif
```

Set `OPENCIF_S0` to the path of SectorZero's `s0` to run the cross-checks against it. Please do
not add disc images made by others to the repository; the tests make their own.

## License

[MIT](https://github.com/dmang-dev/openCIF/blob/main/LICENSE). Easy CD Creator, Roxio, Adaptec
and WinImage are trademarks of their owners, who have nothing to do with this project.
