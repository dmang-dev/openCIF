"""Write the first data track of an image, as libmirage reads it, to a file.

    python3 mirage_read.py IMAGE OUTPUT

libmirage is used only as a program, through its GObject bindings.
"""

import sys

import gi

gi.require_version("Mirage", "3.2")
from gi.repository import Mirage  # noqa: E402

Mirage.initialize()
context = Mirage.Context()
context.set_debug_mask(0x7FFFFFFF)  # its own messages, to see why a file is refused
disc = context.load_image([sys.argv[1]])
tracks = [disc.get_track_by_index(i) for i in range(disc.get_number_of_tracks())]
for i, t in enumerate(tracks):
    print("track", i, "mode", t.get_sector_type(), "length", t.layout_get_length())
track = next(t for t in tracks if t.get_sector_type() != Mirage.SectorType.AUDIO)
# Track-relative addresses count the pregap libmirage puts before the data.
start = track.get_track_start()
with open(sys.argv[2], "wb") as out:
    for n in range(start, track.layout_get_length()):
        out.write(bytes(track.get_sector(n, False).get_data()[1])[:2048])
