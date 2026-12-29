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
  (see [Sector modes](#sector-modes-the-info-chunk)). The default, `roxio`, is the one more programs read.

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

There is no published description of CIF. This one was worked out from files that various
programs wrote, for [SectorZero](https://github.com/dmang-dev/sectorzero), whose Rust code
openCIF is ported from. No other CIF reader's source was used.

All numbers are little-endian, and offsets are in bytes. The last column of the tables says how
much is known:

- **known**: confirmed by reading images, or by other programs reading images written this way.
- **seen**: the only value seen. It comes from a single-track Easy CD Creator 4 data disc, and
  what it means is a guess or unknown. openCIF writes the same value.

### Chunks

A CIF file is a series of chunks, one after another. They look like RIFF, but each has its own
`RIFF` signature and there is no outer chunk around them.

| Offset | Size | Field | |
|---|---|---|---|
| 0 | 4 | `RIFF` | known |
| 4 | 4 | Size of everything after this field, without the pad byte | known |
| 8 | 4 | Type: `imag`, `disc`, `info` or `ofs ` (with a space) | known |
| 12 | 8 | Zero in newer files, leftover memory in older ones. In `info` chunks of the Roxio layouts these 8 bytes are missing, and the sectors start here | known |
| 20 | | Contents | known |
| | 0 or 1 | A zero byte if the size is odd, so that the next chunk starts at an even offset | known |

They come in this order:

| Type | Contents |
|---|---|
| `imag` | A placeholder. A file is a CIF if it starts with `RIFF` and has `imag` at offset 8 |
| `disc` | Descriptors of the disc, its sessions and its tracks |
| `info` | The sectors of one track. There seems to be one for each track, audio included |
| `ofs ` | Where the `info` chunks are. Only in newer files |

The contents of `imag` are 37 bytes: the number 37 (2 bytes), the number 2 (2 bytes), then
`Placeholder for the image header` and a zero byte.

### Descriptors (the `disc` chunk)

The contents are a disc record, then a session record, then a track record. Each starts with its
own length. How records are ordered when there are several sessions or tracks has not been
checked against a real disc.

**Disc record**, 16 bytes:

| Offset | Size | Value | |
|---|---|---|---|
| 0 | 2 | 16, the length of the record | known |
| 2 | 2 | 1 | seen |
| 4 | 2 | 1 | seen |
| 6 | 2 | 0 | seen |
| 8 | 2 | 16 | seen |
| 10 | 2 | 0 | seen |
| 12 | 2 | 1 | seen |
| 14 | 2 | 0 | seen |

**Session record**, 18 bytes:

| Offset | Size | Value | |
|---|---|---|---|
| 0 | 2 | 18, the length of the record | known |
| 2 | 2 | 1 | seen |
| 4 | 2 | 1 | seen |
| 6 | 2 | 1 | seen |
| 8 | 2 | 0 | seen |
| 10 | 2 | 3 | seen |
| 12 | 6 | 0 | seen |

Some of the ones are probably the number of sessions and of tracks, but a disc with one of each
can't show which. openCIF counts records instead.

**Track record**, 296 bytes:

| Offset | Size | Value | |
|---|---|---|---|
| 0x00 | 4 | 296 (0x128), the length of the record | known |
| 0x04 | 4 | Length of the track in sectors. Easy CD Creator 4 adds the 150 sectors of the pregap; libmirage only accepts the number of sectors stored | known |
| 0x08 | 2 | 3 | seen |
| 0x0A | 2 | 2, on a track of 2056-byte sectors: perhaps the sector mode | seen |
| 0x0C | 10 | 0 | seen |
| 0x16 | 2 | 2056, the stored size of a sector | known |
| 0x18 | 2 | 150, the pregap in sectors | known |
| 0x1A | 14 | 0 | seen |
| 0x28 | 64 | Palette of the track's icon: 16 colours of 4 bytes (blue, green, red, 0) | known |
| 0x68 | 128 | The icon: 16 × 16 pixels of 4 bits. openCIF writes zeros | known |
| 0xE8 | 32 | Its mask: 16 × 16 pixels of 1 bit, 1 for transparent. openCIF writes ones | known |
| 0x108 | 32 | 0 | seen |

openCIF reports what these records say (`opencif info`), but does not rely on them to find the
sectors.

### Sector modes (the `info` chunk)

Sectors are stored one after another, without sync patterns, headers or error correction. What
is stored depends on the program:

| Written by | Stored size | First sector at | What a sector holds |
|---|---|---|---|
| Easy CD Creator 4 (`ecc4`) | 2056 | 20 | 8-byte subheader, 2048 bytes of data |
| openCIF and SectorZero (`roxio`) | 2056 | 12 | 8-byte subheader, 2048 bytes of data |
| Roxio Easy CD Creator 5 | 2332 | 12 | 8-byte subheader, then 2324 bytes that start with the 2048 of data. The last sector is cut short |
| no known program | 2048 | 20 | 2048 bytes of data |
| no known program | 2336 | 20 | 8-byte subheader, 2048 bytes of data, 280 more |

"First sector at" is the offset in the `info` chunk. openCIF reads the last two rows in case
they turn up. With 2056-byte sectors the size field of the chunk is 12 + 2056 × sectors for
`ecc4`, and 4 + 2056 × sectors for `roxio`.

The subheader is the one CD-ROM XA defines for Mode 2 sectors: 4 bytes, stored twice.

| Offset | Size | Field | On a data disc |
|---|---|---|---|
| 0 | 1 | File number | 0 |
| 1 | 1 | Channel number | 0 |
| 2 | 1 | Submode, a set of flags | see below |
| 3 | 1 | Coding information | 0 |
| 4 | 4 | The same 4 bytes again | |

| Sectors | Submode | Flags |
|---|---|---|
| 0 to 15 (the system area) | 0x00 | none |
| 16 to the last but one | 0x08 | data |
| the last | 0x89 | data, end of record, end of file |

### Offsets (the `ofs ` chunk)

24 bytes, on a disc with one track:

| Offset | Size | Value | |
|---|---|---|---|
| 0 | 2 | 1: the number of `info` chunks, presumably | seen |
| 2 | 12 | A copy of the first 12 bytes of the `info` chunk: `RIFF`, its size, `info` | known |
| 14 | 4 | Offset in the file of the `info` chunk's type, which is its start + 8 | known |
| 18 | 6 | `00 00 00 00 00 10` | seen |

### Finding the data

Nothing reliable in the file says which sector mode it uses. Every data disc has a volume
descriptor in sector 16, so openCIF tries each mode on each `info` chunk until bytes 1 to 5 of
sector 16's data are `CD001` (ISO 9660) or a UDF identifier such as `BEA01`:

1. 2056 bytes, data at 28
2. 2056 bytes, data at 20
3. 2048 bytes, data at 20
4. 2332 bytes, data at 20
5. 2336 bytes, data at 28

For 1, 2 and 5 a match counts at once only if the two halves of the subheader before it are the
same. Otherwise it is kept in case nothing else matches. A chunk where nothing matches is
probably an audio track.

### Example

The images openCIF writes, for a disc of *n* sectors:

| Offset | `roxio` | `ecc4` |
|---|---|---|
| 0x000 | `imag` chunk, size 0x31 | the same |
| 0x03A | `disc` chunk, size 0x156 | the same |
| 0x04E | disc record | the same |
| 0x05E | session record | the same |
| 0x070 | track record, length *n* | track record, length *n* + 150 |
| 0x198 | `info` chunk, size 4 + 2056*n* | `info` chunk, size 12 + 2056*n* |
| 0x1A4 | first sector | 8 zero bytes |
| 0x1AC | (its data) | first sector |
| after the last sector | `ofs ` chunk, size 0x24 | the same |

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
