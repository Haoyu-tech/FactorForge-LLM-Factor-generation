"""All-market CRSP Qlib store with three universes.

Reads the CRSP v2 Daily Stock File (every security CRSP covers) and writes one
Qlib store whose instrument files define:

* ``crsp_all``      US common stocks on NYSE / NYSE American / NASDAQ, on each
                    day the security meets ``COMMON_STOCK_RULES``.
* ``crsp_all_p5``   ``crsp_all`` names whose unadjusted price was at least
                    ``MIN_PRICE`` at the previous month-end.
* ``crsp_top3000``  ``crsp_all`` names whose firm (PERMCO, all share classes
                    summed) ranked in the top ``TOP_N`` by market cap at the
                    previous month-end.

The monthly screens use only the prior month-end, so no future data decides
membership. Prices, returns, delisting returns, fundamentals and IBES are
built exactly as for the S&P 500 store (see ``wrds_adapter``).
"""
from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

DSF_REL = Path("CRSP/Stock - Version 2/Daily Stock File.zip")
MIN_PRICE = 5.0
TOP_N = 3000

# WRDS's mapping of legacy SHRCD 10/11 and EXCHCD 1/2/3 to CIZ (v2) fields.
COMMON_STOCK_RULES: dict[str, frozenset[str]] = {
    "ShareType": frozenset({"NS"}),
    "SecurityType": frozenset({"EQTY"}),
    "SecuritySubType": frozenset({"COM"}),
    "USIncFlg": frozenset({"Y"}),
    "IssuerType": frozenset({"ACOR", "CORP"}),
    "PrimaryExch": frozenset({"N", "A", "Q"}),
    "ConditionalType": frozenset({"RW"}),
    "TradingStatusFlg": frozenset({"A"}),
}
_STRING_COLUMNS = ["DlyCalDt", "DlyDelFlg", *COMMON_STOCK_RULES]
_NUMERIC_COLUMNS = [
    "PERMNO", "PERMCO", "DlyPrc", "DlyCap", "DlyRet", "DlyVol",
    "DlyClose", "DlyLow", "DlyHigh", "DlyOpen", "DlyFacPrc",
]
_RAW_COLUMNS = ["date", "prc", "open", "high", "low", "close", "vol", "ret", "facpr", "cap", "permco", "qualified"]


def common_stock_mask(frame: pd.DataFrame) -> np.ndarray:
    """True for rows that satisfy every rule in ``COMMON_STOCK_RULES``."""
    mask = np.ones(len(frame), dtype=bool)
    for column, allowed in COMMON_STOCK_RULES.items():
        mask &= frame[column].astype(str).str.strip().isin(allowed).to_numpy()
    return mask


def cumulative_price_factor(facpr: pd.Series | np.ndarray) -> np.ndarray:
    """Per-day divisor that puts prices on the scale of the last day in the sample.

    CRSP v2 (CIZ) ``DlyFacPrc`` is a ratio: 1.0 on ordinary days, 2.0 on the
    ex-date of a 2-for-1 split, 1.05 for a 5% stock dividend. (Legacy CRSP
    ``FACPR`` was ratio - 1, i.e. 0 on ordinary days; treating CIZ values that
    way doubled the divisor on every day and drove historical prices to 0.)
    Day t's divisor is the product of ``DlyFacPrc`` over all later days.
    Missing or non-positive values (e.g. 0 on liquidation) count as 1.
    Divide prices by it; multiply share volume by it.
    """
    step = pd.to_numeric(pd.Series(facpr), errors="coerce").to_numpy(dtype=float)
    step = np.where(np.isfinite(step) & (step > 0), step, 1.0)
    from_here = np.cumprod(step[::-1])[::-1]  # product over s >= t
    return np.append(from_here[1:], 1.0) if len(step) else step


def monthly_eligibility(snapshots: pd.DataFrame, min_price: float = MIN_PRICE,
                        top_n: int = TOP_N) -> pd.DataFrame:
    """Screen month-end snapshots and date each result for the following month.

    ``snapshots`` has one row per qualifying security and month: ``permno,
    permco, month`` (pandas monthly Period), ``price`` (unadjusted) and ``cap``.
    Returns ``permno, month, price_ok, top_ok`` where ``month`` is the month the
    screen applies to (snapshot month + 1).
    """
    frame = snapshots.copy()
    frame["price_ok"] = pd.to_numeric(frame["price"], errors="coerce").abs() >= min_price
    firm_cap = frame.groupby(["month", "permco"], sort=False)["cap"].sum(min_count=1).rename("firm_cap")
    ranks = firm_cap.groupby(level="month").rank(ascending=False, method="first")
    top_firms = ranks[ranks <= top_n].index
    frame["top_ok"] = pd.MultiIndex.from_arrays([frame["month"], frame["permco"]]).isin(top_firms)
    frame["month"] = frame["month"] + 1
    return frame[["permno", "month", "price_ok", "top_ok"]].reset_index(drop=True)


def membership_intervals(dates: pd.Series, mask: np.ndarray) -> list[tuple[str, str]]:
    """Collapse consecutive True rows (in date order) into (start, end) intervals."""
    mask = np.asarray(mask, dtype=bool)
    if not mask.any():
        return []
    padded = np.concatenate(([False], mask, [False])).astype(np.int8)
    edges = np.diff(padded)
    starts = np.flatnonzero(edges == 1)
    ends = np.flatnonzero(edges == -1) - 1
    days = pd.to_datetime(pd.Series(dates)).dt.strftime("%Y-%m-%d").to_numpy()
    return [(days[s], days[e]) for s, e in zip(starts, ends)]


def _stream_daily_stock_file(source: Path, raw_dir: Path, start_date: str, end_date: str,
                             block_size: int) -> tuple[pd.DataFrame, dict]:
    """Pass 1: split the Daily Stock File into one raw CSV per PERMNO and
    collect each qualifying security's month-end snapshot.

    The file is read with its delta files (rows of later WRDS releases, see
    ``deltas.source_parts``); every row goes to the same per-PERMNO CSV, so
    pass 2 adjusts a security's whole history at once."""
    import pyarrow as pa
    import pyarrow.csv as pacsv

    from .deltas import source_parts

    types = {name: pa.string() for name in _STRING_COLUMNS}
    types.update({name: pa.float64() for name in _NUMERIC_COLUMNS})
    convert = pacsv.ConvertOptions(include_columns=list(types), column_types=types)
    start, end = pd.Timestamp(start_date), pd.Timestamp(end_date)
    snapshots: list[pd.DataFrame] = []
    counts = {"rows_read": 0, "rows_in_window": 0, "delisting_rows_dropped": 0}
    for part in source_parts(source):
        with zipfile.ZipFile(part) as archive:
            member = next(info for info in archive.infolist() if not info.is_dir())
            with archive.open(member) as stream:
                reader = pacsv.open_csv(
                    stream, read_options=pacsv.ReadOptions(block_size=block_size), convert_options=convert,
                )
                snapshots += _split_batches(reader, raw_dir, start, end, counts)
    if not snapshots:
        return pd.DataFrame(columns=["permno", "permco", "date", "price", "cap", "month"]), counts
    frame = pd.concat(snapshots, ignore_index=True)
    frame = frame.sort_values("date").drop_duplicates(["permno", "month"], keep="last")
    return frame.reset_index(drop=True), counts


def _split_batches(reader, raw_dir: Path, start: pd.Timestamp, end: pd.Timestamp,
                   counts: dict) -> list[pd.DataFrame]:
    """Append one file's rows to the per-PERMNO raw CSVs; return its month-end snapshots."""
    snapshots: list[pd.DataFrame] = []
    for batch in reader:
        chunk = batch.to_pandas()
        counts["rows_read"] += len(chunk)
        chunk["date"] = pd.to_datetime(chunk["DlyCalDt"], format="%Y-%m-%d", errors="coerce")
        chunk = chunk[(chunk["date"] >= start) & (chunk["date"] <= end) & chunk["PERMNO"].notna()]
        # CIZ adds a row after the last trading day carrying the
        # delisting return; delisting returns are merged separately
        # (as in the S&P 500 store), so the extra row would double count.
        delisting_row = chunk["DlyDelFlg"].astype(str).str.strip().eq("Y")
        counts["delisting_rows_dropped"] += int(delisting_row.sum())
        chunk = chunk[~delisting_row]
        if chunk.empty:
            continue
        counts["rows_in_window"] += len(chunk)
        raw = pd.DataFrame({
            "date": chunk["date"].dt.strftime("%Y-%m-%d"),
            "prc": chunk["DlyPrc"].abs(),
            "open": chunk["DlyOpen"], "high": chunk["DlyHigh"], "low": chunk["DlyLow"],
            "close": chunk["DlyClose"], "vol": chunk["DlyVol"], "ret": chunk["DlyRet"],
            "facpr": chunk["DlyFacPrc"], "cap": chunk["DlyCap"], "permco": chunk["PERMCO"],
            "qualified": common_stock_mask(chunk).astype(np.int8),
        })
        permnos = chunk["PERMNO"].astype(np.int64)
        for permno, group in raw.groupby(permnos.to_numpy(), sort=False):
            path = raw_dir / f"{permno}.csv"
            group.to_csv(path, mode="a", header=not path.exists(), index=False)
        qualified = raw["qualified"].astype(bool).to_numpy()
        if qualified.any():
            snap = pd.DataFrame({
                "permno": permnos.to_numpy()[qualified],
                "permco": chunk["PERMCO"].to_numpy()[qualified],
                "date": chunk["date"].to_numpy()[qualified],
                "price": raw["prc"].to_numpy()[qualified],
                "cap": chunk["DlyCap"].to_numpy()[qualified],
            })
            snap["month"] = pd.DatetimeIndex(snap["date"]).to_period("M")
            snapshots.append(snap.sort_values("date").drop_duplicates(["permno", "month"], keep="last"))
    return snapshots


def _stage_security(raw_path: Path, permno: int, screens: pd.DataFrame | None,
                    delisting: pd.DataFrame | None, staging: Path) -> dict[str, list[tuple[str, str]]] | None:
    """Pass 2: adjust one security's prices, attach delisting returns, write the
    staged CSV that ``_finish_store`` expects and return its membership intervals.
    Returns None for a security that never qualifies."""
    from .delisting_returns import combine_return

    daily = pd.read_csv(raw_path, parse_dates=["date"]).sort_values("date", kind="stable")
    daily = daily.drop_duplicates("date", keep="first").reset_index(drop=True)
    qualified = daily["qualified"].fillna(0).astype(bool).to_numpy()
    if not qualified.any():
        return None
    divisor = cumulative_price_factor(daily["facpr"])
    raw_close = daily["close"].fillna(daily["prc"])
    staged = pd.DataFrame({
        "date": daily["date"], "symbol": f"P{permno}",
        "open": daily["open"].fillna(raw_close) / divisor,
        "high": daily["high"].fillna(raw_close) / divisor,
        "low": daily["low"].fillna(raw_close) / divisor,
        "close": raw_close / divisor,
        "volume": daily["vol"].fillna(0).abs() * divisor,
        "factor": 1.0,
        "change": pd.to_numeric(daily["ret"], errors="coerce"),
    })
    if delisting is not None and not delisting.empty:
        staged = staged.merge(delisting[["date", "delist_return"]], on="date", how="left")
    else:
        staged["delist_return"] = np.nan
    staged["ret_total"] = combine_return(staged["change"], staged["delist_return"])
    staged["raw_close"] = raw_close.to_numpy()
    staged = staged[["date", "symbol", "open", "high", "low", "close", "volume", "factor",
                     "change", "ret_total", "delist_return", "raw_close"]]
    staged.to_csv(staging / f"p{permno}.csv", index=False)

    month = pd.DatetimeIndex(daily["date"]).to_period("M")
    if screens is not None and not screens.empty:
        by_month = screens.set_index("month")
        price_ok = by_month["price_ok"].reindex(month, fill_value=False).to_numpy(dtype=bool)
        top_ok = by_month["top_ok"].reindex(month, fill_value=False).to_numpy(dtype=bool)
    else:
        price_ok = top_ok = np.zeros(len(daily), dtype=bool)
    return {
        "crsp_all": membership_intervals(daily["date"], qualified),
        "crsp_all_p5": membership_intervals(daily["date"], qualified & price_ok),
        "crsp_top3000": membership_intervals(daily["date"], qualified & top_ok),
    }


def build_crsp_all_qlib(
    wrds_root: str | Path,
    output_dir: str | Path,
    project_root: str | Path,
    start_date: str = "1980-01-01",
    end_date: str = "2025-12-31",
    ibes_root: str | Path | None = None,
    block_size: int = 64 << 20,
    min_price: float = MIN_PRICE,
    top_n: int = TOP_N,
    progress=None,
    work_dir: str | Path | None = None,
) -> dict:
    """Build the all-market CRSP Qlib store at ``output_dir``.

    ``work_dir`` holds the temporary per-stock CSVs (tens of GB; default: next to
    ``output_dir``). Keep it on an APFS/HFS disk: on exFAT or network drives
    macOS writes ``._*`` AppleDouble files beside each CSV.
    ``progress`` is an optional callable receiving short status strings.
    """
    from .deltas import source_parts
    from .delisting_returns import load_delisting_returns
    from .wrds_adapter import _finish_store

    def report(message: str) -> None:
        if progress is not None:
            progress(message)

    root, output = Path(wrds_root), Path(output_dir)
    source = root / DSF_REL
    if not source.exists():
        raise FileNotFoundError(source)
    output.parent.mkdir(parents=True, exist_ok=True)
    work = Path(work_dir) if work_dir else output.parent
    work.mkdir(parents=True, exist_ok=True)
    raw_dir = work / f"{output.name}_raw"
    staging = work / f"{output.name}_staging"
    binary_staging = output.parent / f"{output.name}_binary_staging"
    for temporary in (raw_dir, staging, binary_staging):
        if temporary.exists():
            shutil.rmtree(temporary)
    raw_dir.mkdir(parents=True)
    staging.mkdir(parents=True)

    report("Reading the CRSP Daily Stock File (pass 1 of 3)")
    snapshots, counts = _stream_daily_stock_file(source, raw_dir, start_date, end_date, block_size)
    screens = monthly_eligibility(snapshots, min_price=min_price, top_n=top_n)
    screens_by_permno = {int(k): g for k, g in screens.groupby("permno", sort=False)}
    delisting = load_delisting_returns(root)[["permno", "date", "delist_return"]]
    delisting_by_permno = {int(k): g for k, g in delisting.groupby("permno", sort=False)}

    report("Adjusting prices and screening universes (pass 2 of 3)")
    instrument_files: dict[str, list[str]] = {"crsp_all": [], "crsp_all_p5": [], "crsp_top3000": []}
    permnos: set[int] = set()
    # Only "<PERMNO>.csv"; skips macOS "._<PERMNO>.csv" AppleDouble files.
    raw_paths = sorted((path for path in raw_dir.glob("*.csv") if path.stem.isdigit()),
                       key=lambda path: int(path.stem))
    for raw_path in raw_paths:
        permno = int(raw_path.stem)
        intervals = _stage_security(
            raw_path, permno, screens_by_permno.get(permno), delisting_by_permno.get(permno), staging,
        )
        raw_path.unlink()
        if intervals is None:
            continue
        permnos.add(permno)
        for name, spans in intervals.items():
            instrument_files[name].extend(f"P{permno}\t{start}\t{end}" for start, end in spans)
    shutil.rmtree(raw_dir)
    if not permnos:
        raise ValueError(f"No common stocks found in {source} between {start_date} and {end_date}")

    report("Attaching fundamentals and IBES, writing Qlib binaries (pass 3 of 3)")
    return _finish_store(
        root, staging, binary_staging, output, project_root, permnos, start_date, end_date,
        ibes_root, instrument_files,
        {
            "source": str(source),
            # The base file, then the delta files of later releases read after it.
            "source_parts": [part.name for part in source_parts(source)],
            "universes": {
                "crsp_all": "Common stocks (ShareType NS, EQTY/COM, USIncFlg Y, ACOR/CORP) on NYSE/AMEX/NASDAQ, regular-way, active",
                "crsp_all_p5": f"crsp_all with unadjusted price >= ${min_price:g} at the previous month-end",
                "crsp_top3000": f"crsp_all firms (PERMCO) ranked in the top {top_n} by market cap at the previous month-end",
            },
            "min_price": min_price,
            "top_n": top_n,
            "securities": len(permnos),
            "membership_intervals": {name: len(lines) for name, lines in instrument_files.items()},
            **counts,
        },
    )


def main(argv: list[str] | None = None) -> None:
    import argparse
    import json

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--wrds-root", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--start", default="1980-01-01")
    parser.add_argument("--end", default="2025-12-31")
    parser.add_argument("--ibes-root", default=None)
    parser.add_argument("--work-dir", default=None,
                        help="Folder for temporary CSVs (default: next to --output); use a local APFS disk")
    args = parser.parse_args(argv)
    project_root = Path(__file__).resolve().parents[2]
    summary = build_crsp_all_qlib(
        args.wrds_root, args.output, project_root, args.start, args.end,
        ibes_root=args.ibes_root, progress=lambda message: print(message, flush=True),
        work_dir=args.work_dir,
    )
    print(json.dumps(summary, indent=2, default=str))


if __name__ == "__main__":
    main()
