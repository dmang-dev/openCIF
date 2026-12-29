"""The container: chunk parsing, sector framings, and the bytes the writer produces."""

from __future__ import annotations

import io
import os
import struct

import pytest

from opencif import (
    CifFormatError,
    CifImage,
    Layout,
    UnsupportedError,
    looks_like_cif,
    write_cif,
)

PLACEHOLDER = b"%\0\x02\0Placeholder for the image header\0"


def chunk(form: bytes, data: bytes, filler: int = 0) -> bytes:
    c = b"RIFF" + struct.pack("<I", 12 + len(data)) + form + bytes([filler]) * 8 + data
    return c + b"\0" * (len(c) % 2)


def wrap(iso: bytes, layout: Layout | str = Layout.ROXIO) -> bytes:
    out = io.BytesIO()
    size = write_cif(out, [iso], (len(iso) + 2047) // 2048, layout)
    assert size == len(out.getvalue())
    return out.getvalue()


def read_back(cif: bytes) -> bytes:
    return CifImage(io.BytesIO(cif)).open_data().read()


@pytest.mark.parametrize(
    ("stride", "user", "cut", "filler", "ofs", "mode"),
    [
        (2056, 8, 0, 0x00, True, "MODE2/2056"),  # Easy CD Creator 4
        (2056, 8, 0, 0xCD, False, "MODE2/2056"),  # leftover memory in the headers
        (2332, 0, 8, 0x00, True, "MODE2/2332"),  # Roxio 5, the last sector cut short
        (2048, 0, 0, 0x00, False, "MODE1/2048"),
        (2336, 8, 0, 0x00, False, "MODE2/2336"),
    ],
)
def test_reads_every_framing(fake_iso, stride, user, cut, filler, ofs, mode):
    records = b"".join(
        ((bytes([0, 0, 9, 0] * 2) if user else b"") + fake_iso[i : i + 2048]).ljust(stride, b"\0")
        for i in range(0, len(fake_iso), 2048)
    )
    img = chunk(b"imag", PLACEHOLDER, filler) + chunk(b"disc", b"\x5a" * 66, filler)
    img += chunk(b"info", records[: len(records) - cut], filler)
    if ofs:
        img += chunk(b"ofs ", b"\1\0", filler)
    assert looks_like_cif(img)
    image = CifImage(io.BytesIO(img))
    assert image.disc is None  # junk in the disc chunk is not fatal
    assert image.data_track is not None
    assert image.data_track.mode == mode
    assert image.data_track.sectors == 40
    assert read_back(img) == fake_iso


def test_skips_an_audio_track(fake_iso):
    data = b"".join(
        bytes([0, 0, 9, 0] * 2) + fake_iso[i : i + 2048] for i in range(0, len(fake_iso), 2048)
    )
    img = chunk(b"imag", bytes(37)) + chunk(b"info", b"\x33" * 300 * 2352) + chunk(b"info", data)
    image = CifImage(io.BytesIO(img))
    assert [t.is_data for t in image.tracks] == [False, True]
    assert image.tracks[0].mode is None
    assert image.data_track is image.tracks[1]
    assert read_back(img) == fake_iso
    with pytest.raises(UnsupportedError):
        image.open_data(image.tracks[0])


def test_refuses_other_files():
    assert not looks_like_cif(b"RIFF\x24\0\0\0WAVEfmt ")
    for bad in (b"", b"RIFF", b"RIFF\x24\0\0\0WAVEfmt " + bytes(64), bytes(4096)):
        with pytest.raises(CifFormatError):
            CifImage(io.BytesIO(bad))
    with pytest.raises(CifFormatError, match="info chunk"):
        CifImage(io.BytesIO(chunk(b"imag", bytes(37))))
    audio_only = chunk(b"imag", bytes(37)) + chunk(b"info", bytes(100 * 2352))
    with pytest.raises(UnsupportedError):
        CifImage(io.BytesIO(audio_only)).open_data()


@pytest.mark.parametrize("layout", list(Layout))
def test_written_bytes(fake_iso, layout):
    f = wrap(fake_iso, layout)
    ecc4 = layout is Layout.ECC4
    image = CifImage(io.BytesIO(f))
    assert [c.form for c in image.chunks] == ["imag", "disc", "info", "ofs "]
    imag, disc, info, ofs = image.chunks
    assert ofs.offset + 8 + ofs.size == len(f)
    assert (imag.size, disc.size) == (0x31, 0x156)
    assert info.offset == 0x198
    assert info.size == 40 * 2056 + (12 if ecc4 else 4)
    # The track record: length (with the pregap, for Easy CD Creator 4), then 2056 and 150.
    assert struct.unpack_from("<II", f, 0x70) == (0x128, 190 if ecc4 else 40)
    assert struct.unpack_from("<H", f, 0x7A) == (2,)
    assert image.disc is not None
    assert image.disc.sessions == 1
    (record,) = image.disc.tracks
    assert (record.session, record.sector_size, record.pregap) == (1, 2056, 150)
    # "ofs " points at the info chunk's form type.
    at = ofs.offset + 20
    assert f[at : at + 2] == b"\1\0"
    assert f[at + 2 : at + 14] == f[info.offset : info.offset + 12]
    assert struct.unpack_from("<I", f, at + 14) == (info.offset + 8,)
    # Subheaders: none in the system area, data after it, end of file on the last.
    first = info.offset + (20 if ecc4 else 12)
    subheaders = [f[first + i * 2056 :][:8] for i in range(40)]
    assert subheaders[:16] == [bytes(8)] * 16
    assert subheaders[16:39] == [bytes([0, 0, 8, 0] * 2)] * 23
    assert subheaders[39] == bytes([0, 0, 0x89, 0] * 2)

    track = image.data_track
    assert track is not None
    assert (track.layout, track.mode, track.sectors) == (layout.value, "MODE2/2056", 40)
    assert read_back(f) == fake_iso


@pytest.mark.parametrize("layout", list(Layout))
def test_smallest_disc(fake_iso, layout):
    small = fake_iso[: 17 * 2048]
    assert read_back(wrap(small, layout)) == small
    with pytest.raises(UnsupportedError):
        wrap(fake_iso[: 16 * 2048], layout)


def test_stray_identifier_does_not_pick_the_wrong_layout(fake_iso):
    odd = bytearray(fake_iso)
    odd[16 * 2048 + 8 : 16 * 2048 + 14] = b" CD001"
    assert read_back(wrap(bytes(odd))) == odd


def test_writer_checks_its_input(fake_iso):
    whole = wrap(fake_iso)
    out = io.BytesIO()
    write_cif(out, (fake_iso[i : i + 1000] for i in range(0, len(fake_iso), 1000)), 40)
    assert out.getvalue() == whole
    # A partial last sector is padded.
    assert read_back(wrap(fake_iso[:-100])) == fake_iso[:-100] + bytes(100)
    for sectors in (39, 41):
        with pytest.raises(ValueError, match="sectors"):
            write_cif(io.BytesIO(), [fake_iso], sectors)
    with pytest.raises(UnsupportedError):
        write_cif(io.BytesIO(), [], 2**20)
    with pytest.raises(ValueError):
        write_cif(io.BytesIO(), [fake_iso], 40, "nero")


@pytest.mark.parametrize("layout", list(Layout))
def test_data_is_a_seekable_file(fake_iso, layout):
    data = CifImage(io.BytesIO(wrap(fake_iso, layout))).open_data()
    assert data.seek(0, os.SEEK_END) == len(fake_iso)
    assert data.read(1) == b""
    for at, n in ((0, 1), (2047, 2), (5000, 10_000), (16 * 2048, 6), (len(fake_iso) - 3, 99)):
        data.seek(at)
        assert data.read(n) == fake_iso[at : at + n]
    raw = data.raw  # the unbuffered file underneath
    raw.seek(3000)
    assert raw.read(70_000) == fake_iso[3000:73_000]
    raw.seek(len(fake_iso) + 5)
    assert raw.read(10) == b""
    with pytest.raises(ValueError):
        raw.seek(-1)


def test_truncated_file(fake_iso):
    f = wrap(fake_iso)
    image = CifImage(io.BytesIO(f[: 0x1A4 + 30 * 2056 + 100]))
    assert image.chunks[-1].truncated
    assert image.data_track is not None
    assert image.data_track.sectors == 30
