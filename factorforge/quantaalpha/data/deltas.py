"""Delta files: rows a later data release added, kept beside the base file.

A large export is downloaded once. When the source publishes a newer release,
only the rows the local copy lacks are downloaded, into
``<base stem>_delta_<YYYYMMDD>.<base suffix>`` beside the base file, in the
base's format and columns, with a JSON manifest of the same name. Readers
append the deltas to the base, oldest first. See ``jkp_refresh`` (JKP panel)
and ``crsp_refresh`` (CRSP exports).
"""
from __future__ import annotations

import glob
from pathlib import Path


def source_parts(source: str | Path) -> list[Path]:
    """The base file followed by its delta files, oldest first.

    Deltas have the base's suffix, so a manifest (``.json``) is never read as
    data, and their names start with the base's stem, so macOS AppleDouble
    companions (``._<name>``, written on exFAT drives) are skipped.
    """
    source = Path(source)
    pattern = f"{glob.escape(source.stem)}_delta_*{glob.escape(source.suffix)}"
    return [source, *sorted(source.parent.glob(pattern))]
