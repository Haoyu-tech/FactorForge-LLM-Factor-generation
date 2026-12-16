"""The $fields a mined factor can be computed from.

Mining evaluates a candidate with factor.py on daily_pv.h5 in the factor data
folder (factors/data_template/generate.py builds it). Its columns, not the
Qlib store's, decide which fields an expression may use: the store can hold
fields (IBES, $ret_total, $change) that the mining file does not.
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import pandas as pd

PRICE_FIELDS = ("$open", "$close", "$high", "$low", "$volume", "$return")
"""Fields every mining file has; what a prompt lists when the file cannot be read."""

BOOKKEEPING_FIELDS = frozenset({"$factor"})
"""Columns of the mining file that are not signals ($factor is Qlib's price-adjustment factor)."""


def _default_folders() -> list[Path]:
    from quantaalpha.factors.coder.config import FACTOR_COSTEER_SETTINGS

    return [Path(FACTOR_COSTEER_SETTINGS.data_folder_debug), Path(FACTOR_COSTEER_SETTINGS.data_folder)]


@lru_cache(maxsize=8)
def _columns(path: str, modified: float) -> tuple[str, ...]:
    # Read the column axis alone. read_hdf(start=0, stop=1) slices the MultiIndex
    # levels with the rows, and pandas rejects the result unless the first row's
    # instrument is the first one in the level.
    with pd.HDFStore(path, mode="r") as store:
        storer = store.get_storer("data")
        columns = store.select("data", stop=0).columns if storer.is_table else storer.read_index("axis0")
    return tuple(str(c) for c in columns)


def mining_fields(folder: str | os.PathLike | None = None) -> tuple[str, ...]:
    """Columns of the mining data file (daily_pv.h5); the price fields when there is none."""
    folders = [Path(folder)] if folder is not None else _default_folders()
    for candidate in folders:
        path = candidate / "daily_pv.h5"
        if path.is_file():
            return _columns(str(path.resolve()), path.stat().st_mtime)
    return PRICE_FIELDS


def expression_fields_text(fields) -> str:
    """One line per usable field, `$name: description`, for a prompt."""
    from quantaalpha.research.data_feasibility import field_catalog_text

    names = [f[1:] if f.startswith("$") else f for f in fields if f not in BOOKKEEPING_FIELDS]
    return field_catalog_text(names)
