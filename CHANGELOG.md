# Changelog

All notable changes to openCIF. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and
[Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-29

### Added

- `CifImage`: chunks, sessions and tracks of a CIF image, and the user data of its data track
  as a file. Reads 2048, 2056, 2332 and 2336-byte sectors.
- `IsoImage` and `extract`: list and extract ISO 9660 discs with Joliet or Rock Ridge names,
  with dates, refusing names that lead out of the target folder.
- `cif_to_iso`, `iso_to_cif` and `folder_to_cif`. CIF images are written in the layout that
  libmirage reads, or in Easy CD Creator 4's own.
- The `opencif` command: `info`, `ls`, `extract`, `to-iso`, `from-iso` and `create`.
