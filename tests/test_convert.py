"""Whole-file conversions, round trips, and the command line."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys

import pytest
from conftest import snapshot

from opencif import (
    CifError,
    CifImage,
    IsoBuilder,
    Layout,
    UnsupportedError,
    __version__,
    cif_to_iso,
    extract,
    folder_to_cif,
    is_cif,
    iso_to_cif,
)
from opencif.cli import main

LAYOUTS = [x.value for x in Layout]


@pytest.mark.parametrize("layout", LAYOUTS)
def test_folder_round_trip(tree, tmp_path, layout):
    cif, out = tmp_path / "disc.cif", tmp_path / "out"
    before = snapshot(tree)
    report = folder_to_cif(tree, cif, layout=layout)
    assert report.image_size == cif.stat().st_size
    assert report.renamed == ()
    assert is_cif(cif)
    with CifImage(cif) as image:
        extract(image.filesystem(), out)
    assert snapshot(out) == before
    assert report.files == sum(data is not None for data, _ in before.values())


@pytest.mark.parametrize("layout", LAYOUTS)
def test_iso_round_trip(iso, tmp_path, layout):
    src, cif, back = tmp_path / "a.iso", tmp_path / "a.cif", tmp_path / "b.iso"
    src.write_bytes(iso)
    assert iso_to_cif(src, cif, layout=layout) == cif.stat().st_size
    assert cif_to_iso(cif, back) == len(iso)
    assert back.read_bytes() == iso


def test_udf_disc(tmp_path):
    # Only its recognition sequence: enough to wrap and unwrap, but there is nothing to list.
    udf = bytearray(20 * 2048)
    for i, ident in enumerate((b"BEA01", b"NSR02", b"TEA01")):
        udf[(16 + i) * 2048 + 1 :][:5] = ident
        udf[(16 + i) * 2048 + 1 : (16 + i) * 2048 + 6] = ident
    src, cif, back = tmp_path / "u.img", tmp_path / "u.cif", tmp_path / "back.img"
    src.write_bytes(udf)
    iso_to_cif(src, cif)
    cif_to_iso(cif, back)
    assert back.read_bytes() == udf
    with CifImage(cif) as image:
        assert image.data_track is not None
        assert image.data_track.filesystem == "UDF"
        with pytest.raises(CifError, match="UDF"):
            image.filesystem()


def test_failures_leave_nothing_behind(iso, tmp_path):
    floppy = tmp_path / "floppy.ima"
    floppy.write_bytes(bytes(1_474_560))
    with pytest.raises(UnsupportedError):
        iso_to_cif(floppy, tmp_path / "floppy.cif")
    src, cif = tmp_path / "a.iso", tmp_path / "a.cif"
    src.write_bytes(iso)
    cif.write_bytes(b"mine")
    with pytest.raises(CifError, match="already exists"):
        iso_to_cif(src, cif)
    assert cif.read_bytes() == b"mine"
    iso_to_cif(src, cif, overwrite=True)
    with pytest.raises(CifError, match="being read"):
        cif_to_iso(cif, cif, overwrite=True)
    with open(cif, "r+b") as f:
        f.truncate(cif.stat().st_size // 2)
    with pytest.raises(CifError, match="cut short"):
        cif_to_iso(cif, tmp_path / "half.iso")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a.cif", "a.iso", "floppy.ima", "tree"]


def test_image_inside_its_own_folder(tree):
    cif = tree / "inside.cif"
    first = folder_to_cif(tree, cif)
    again = folder_to_cif(tree, cif, overwrite=True)
    assert again.files == first.files
    with CifImage(cif) as image:
        assert "inside.cif" not in {e.name for e in image.filesystem().listdir()}


# --- Command line -------------------------------------------------------------------------


def test_cli(tree, tmp_path, capsys):
    cif, iso, again = (str(tmp_path / n) for n in ("d.cif", "d.iso", "again.cif"))
    out = tmp_path / "out"
    before = snapshot(tree)

    assert main(["create", str(tree), cif, "--label", "My Disc", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["renamed"] == []

    assert main(["info", cif]) == 0
    text = capsys.readouterr().out
    assert "My Disc" in text
    assert "MODE2/2056" in text
    assert main(["info", cif, "--json"]) == 0
    info = json.loads(capsys.readouterr().out)
    assert info["volume"]["label"] == "My Disc"
    assert info["tracks"][0]["layout"] == "roxio"
    assert info["disc"]["sessions"] == 1

    assert main(["ls", cif, "--json"]) == 0
    listed = {e["path"]: e for e in json.loads(capsys.readouterr().out)}
    assert set(listed) == set(before)
    assert listed["over.bin"]["size"] == 2049
    assert main(["ls", cif, "sub"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 5
    assert lines[-1].endswith("sub/deeper/and/deeper/still/leaf.txt")

    assert main(["extract", cif, "-o", str(out)]) == 0
    assert snapshot(out) == before
    assert main(["extract", cif, "-o", str(out)]) == 1
    assert "already exists" in capsys.readouterr().err
    assert main(["extract", cif, "-o", str(out), "--force"]) == 0

    assert main(["to-iso", cif, iso]) == 0
    assert main(["from-iso", iso, again]) == 0
    with open(cif, "rb") as a, open(again, "rb") as b:
        assert a.read() == b.read()
    assert main(["from-iso", iso, again, "--layout", "ecc4", "--force"]) == 0
    with CifImage(again) as image:
        assert image.data_track is not None
        assert image.data_track.layout == "ecc4"


def test_cli_errors(tmp_path, capsys):
    junk = tmp_path / "junk.cif"
    junk.write_bytes(b"junk")
    for argv in (["info", str(junk)], ["ls", str(tmp_path / "none.cif")]):
        assert main(argv) == 1
        assert capsys.readouterr().err.startswith("opencif: ")
    with pytest.raises(SystemExit) as e:
        main([])
    assert e.value.code == 2


def test_names_are_printed_safely(tmp_path, capsys, tree):
    data = b"".join(IsoBuilder(tree).blocks())
    evil = data.replace("README.TXT".encode("utf-16-be"), "R\x1b[2J.TXT\u202e".encode("utf-16-be"))
    assert evil != data
    (tmp_path / "e.iso").write_bytes(evil)
    iso_to_cif(tmp_path / "e.iso", tmp_path / "e.cif")
    assert main(["ls", str(tmp_path / "e.cif")]) == 0
    text = capsys.readouterr().out
    assert "\x1b" not in text
    assert r"R\x1b[2J.TXT\u202e" in text


def test_module_runs():
    env = {**os.environ, "PYTHONIOENCODING": "ascii"}
    r = subprocess.run(
        [sys.executable, "-m", "opencif", "--version"], capture_output=True, text=True, env=env
    )
    assert r.stdout.strip() == f"opencif {__version__}"


# --- SectorZero ---------------------------------------------------------------------------

S0 = shutil.which(os.environ.get("OPENCIF_S0", "s0"))


@pytest.mark.needs_s0
@pytest.mark.skipif(S0 is None, reason="set OPENCIF_S0 to SectorZero's s0 to cross-check")
@pytest.mark.parametrize("layout", LAYOUTS)
def test_against_sectorzero(tree, tmp_path, layout):
    def s0(*args: object) -> str:
        cmd = [str(S0), *map(str, args)]
        return subprocess.run(cmd, capture_output=True, check=True, encoding="utf-8").stdout

    before = {k: v[0] for k, v in snapshot(tree).items()}
    ours, theirs = tmp_path / "ours.cif", tmp_path / "theirs.cif"
    folder_to_cif(tree, ours, volume_id="CDTEST", layout=layout)
    assert "CDTEST" in s0("info", ours)
    assert "README.TXT" in s0("ls", ours)
    s0("extract", ours, "-o", tmp_path / "s0-out")
    assert {k: v[0] for k, v in snapshot(tmp_path / "s0-out").items()} == before

    # Theirs reads here, and wrapping the same disc gives the same file.
    s0("iso", tree, theirs, "--label", "CDTEST")
    with CifImage(theirs) as image:
        extract(image.filesystem(), tmp_path / "our-out")
    assert snapshot(tmp_path / "our-out") == snapshot(tree)
    cif_to_iso(theirs, tmp_path / "t.iso")
    iso_to_cif(tmp_path / "t.iso", tmp_path / "again.cif")
    assert (tmp_path / "again.cif").read_bytes() == theirs.read_bytes()
