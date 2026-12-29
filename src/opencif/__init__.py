"""openCIF: read, extract, convert and create Easy CD Creator (CIF) disc images."""

from .cif import (
    Chunk,
    CifImage,
    DataTrack,
    DiscRecord,
    Layout,
    Track,
    TrackRecord,
    is_cif,
    looks_like_cif,
    write_cif,
)
from .convert import CreateReport, cif_to_iso, folder_to_cif, iso_to_cif
from .errors import CifError, CifFormatError, IsoError, UnsafePathError, UnsupportedError
from .extract import ExtractReport, extract
from .iso9660 import IsoEntry, IsoImage
from .isobuild import IsoBuilder

__version__ = "0.1.0"

__all__ = [
    "Chunk",
    "CifError",
    "CifFormatError",
    "CifImage",
    "CreateReport",
    "DataTrack",
    "DiscRecord",
    "ExtractReport",
    "IsoBuilder",
    "IsoEntry",
    "IsoError",
    "IsoImage",
    "Layout",
    "Track",
    "TrackRecord",
    "UnsafePathError",
    "UnsupportedError",
    "__version__",
    "cif_to_iso",
    "extract",
    "folder_to_cif",
    "is_cif",
    "iso_to_cif",
    "looks_like_cif",
    "write_cif",
]
