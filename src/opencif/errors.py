"""Exceptions raised by openCIF. All of them derive from :class:`CifError`."""

from __future__ import annotations


class CifError(Exception):
    """Base class: something is wrong with an image, or with what was asked of it."""


class CifFormatError(CifError):
    """The file is not a CIF image, or it is damaged."""


class UnsupportedError(CifError):
    """The image is valid, but uses something openCIF does not handle."""


class IsoError(CifError):
    """The ISO 9660 file system on the disc is missing or damaged."""


class UnsafePathError(CifError):
    """A name on the disc would be written outside the folder being extracted to."""
