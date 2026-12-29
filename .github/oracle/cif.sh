#!/usr/bin/env bash
# Black-box checks of openCIF against other programs:
#   - libmirage (CDEmu's image library) must read the data track of each CIF back as the disc
#     it was made from, and libmagic must recognise the file;
#   - bsdtar must extract the discs openCIF builds;
#   - openCIF must extract the discs genisoimage builds.
#
#   cif.sh <work dir>
set -u
HERE=$(realpath "$(dirname "$0")")
PYTHONPATH=$(realpath "$HERE/../../src")
export PYTHONPATH
mkdir -p "$1/log"
cd "$1" || exit 1
pass=0
fail=0
ok() { echo "ok   $1"; pass=$((pass + 1)); }
bad() { echo "FAIL $1"; fail=$((fail + 1)); }
opencif() { python3 -m opencif "$@"; }

# try NAME COMMAND...: the command must succeed; its output goes to log/NAME.
try() {
  local name=$1
  shift
  if "$@" > "log/$name" 2>&1; then
    ok "$name"
  else
    bad "$name: $(tail -5 "log/$name" | tr '\n' ' ' | cut -c1-1000)"
    return 1
  fi
}

# mirage NAME: NAME.iso, wrapped as NAME.cif, reads back through libmirage as NAME.iso.
mirage() {
  try "$1-from-iso" opencif from-iso "$1.iso" "$1.cif" || return
  case $(file -b "$1.cif") in
    *"Easy CD Creator"*) ok "$1-magic" ;;
    *) bad "$1-magic: $(file -b "$1.cif")" ;;
  esac
  try "$1-mirage" env G_MESSAGES_DEBUG=all \
    python3 "$HERE/mirage_read.py" "$1.cif" "$1.back" || return
  try "$1-mirage-same" cmp "$1.iso" "$1.back"
}

mkdir -p src/sub/deeper "src/empty folder"
echo hello > src/README.TXT
: > src/empty.dat
head -c 2048 /dev/urandom > src/exact.bin
head -c 3000001 /dev/urandom > src/big.bin
echo long > "src/a rather long file name.document"
echo leaf > src/sub/deeper/leaf.txt
for i in $(seq 1 120); do echo "$i" > "src/sub/IMG_000$i.JPG"; done

# 1. A disc openCIF builds.
try create opencif create src direct.cif -l "OPENCIF 1"
try to-iso opencif to-iso direct.cif built.iso
mirage built
try same-cif cmp direct.cif built.cif
mkdir -p bsdtar
try bsdtar bsdtar -xf built.iso -C bsdtar
try bsdtar-same diff -r src bsdtar

# 2. Discs genisoimage builds: Joliet, Rock Ridge alone, and a UDF bridge disc.
genisoimage -quiet -J -o joliet.iso src 2> log/genisoimage
genisoimage -quiet -R -o rock.iso src 2>> log/genisoimage
genisoimage -quiet -udf -J -R -o bridge.iso src 2>> log/genisoimage
for name in joliet rock bridge; do
  mirage "$name"
  try "$name-extract" opencif extract "$name.cif" -o "$name"
  try "$name-same" diff -r src "$name"
done

# 3. A UDF-only volume.
truncate -s 64M udf.iso
mkudffs --media-type=hd --blocksize=2048 udf.iso > log/mkudffs 2>&1
mirage udf

echo "$pass passed, $fail failed"
[ "$fail" -eq 0 ]
