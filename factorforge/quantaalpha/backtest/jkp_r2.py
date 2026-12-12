"""Cross-sectional explanatory power of a signal alone and on top of the JKP 153.

For every month t in the test period we run three cross-sectional OLS
regressions of the next-month excess return r_{i,t+1} (JKP ``ret_exc_lead1m``)
on month-end values known at t:

    (a) signal alone                r = a + b f + e
    (b) JKP 153 characteristics     r = a + Z c + e
    (c) JKP 153 + signal            r = a + Z c + b f + e

and average the adjusted R^2 over months (Fama-MacBeth style). The
incremental R^2 is adj R^2(c) - adj R^2(b); the signal's Fama-MacBeth slope in
(c) says whether it predicts returns after controlling for the JKP set.

All regressors are cross-sectional ranks mapped to [-0.5, 0.5] with missing
values set to 0 (the cross-sectional median), the JKP convention. Every model
in a month uses the same stock sample: stocks in the backtest universe with a
non-missing signal and a non-missing next-month return. Characteristics are
ranked once per month over all stocks in the universe with a next-month return;
each signal is ranked over the stocks where it is available.
"""
from __future__ import annotations

import math
import os
import re
import tempfile
from pathlib import Path
from typing import Mapping

import numpy as np
import pandas as pd

MIN_EXTRA_OBSERVATIONS = 30  # stocks required beyond the regressor count


def _levels(index: pd.MultiIndex) -> tuple[int, int]:
    """Positions of the (datetime, instrument) levels."""
    names = [str(name).lower() if name is not None else "" for name in index.names]
    if "datetime" in names and "instrument" in names:
        return names.index("datetime"), names.index("instrument")
    first_is_date = pd.api.types.is_datetime64_any_dtype(index.levels[0])
    return (0, 1) if first_is_date else (1, 0)


def _permno(instruments: pd.Index) -> np.ndarray:
    """CRSP instrument codes such as ``P10001`` -> 10001 (NaN when unparsable)."""
    digits = instruments.astype(str).str.replace(r"^\D+", "", regex=True)
    return pd.to_numeric(digits, errors="coerce").to_numpy()


def month_end_snapshot(panel: pd.DataFrame | pd.Series, start, end) -> pd.DataFrame:
    """Signal values on the last trading day of each month, indexed (eom, permno).

    The last trading day is the panel's own last date in each calendar month, so
    a value is only used once the month's final close is known.
    """
    frame = panel.to_frame() if isinstance(panel, pd.Series) else panel
    if not isinstance(frame.index, pd.MultiIndex):
        raise ValueError("Signal panel must have a (datetime, instrument) MultiIndex")
    date_level, inst_level = _levels(frame.index)
    dates = pd.DatetimeIndex(frame.index.get_level_values(date_level))
    in_window = (dates >= pd.Timestamp(start)) & (dates <= pd.Timestamp(end))
    frame, dates = frame[in_window], dates[in_window]
    unique = pd.DatetimeIndex(np.unique(dates.values))
    if unique.empty:
        return pd.DataFrame(columns=frame.columns)
    month_ends = pd.Series(unique, index=unique.to_period("M")).groupby(level=0).max()
    keep = dates.isin(pd.DatetimeIndex(month_ends.values))
    frame, dates = frame[keep], dates[keep]
    permno = _permno(frame.index.get_level_values(inst_level))
    eom = dates.to_period("M").to_timestamp(how="end").normalize()
    out = pd.DataFrame(frame.to_numpy(dtype=np.float64), columns=frame.columns)
    out["eom"], out["permno"] = eom, permno
    out = out.dropna(subset=["permno"])
    out["permno"] = out["permno"].astype(np.int64)
    out = out.drop_duplicates(["eom", "permno"], keep="last").set_index(["eom", "permno"]).sort_index()
    return out.replace([np.inf, -np.inf], np.nan)


# --- JKP 153 panel --------------------------------------------------------

def jkp_source_and_cache(env: Mapping[str, str], project_root: str | Path) -> tuple[Path, Path]:
    from quantaalpha.data.kelly_adapter import resolve_kelly_paths

    paths = resolve_kelly_paths(dict(env), project_root)
    return Path(paths["source"]), Path(paths["panel"]).parent / "jkp153_windows"


def load_jkp_window(source: str | Path, start, end, cache_dir: str | Path) -> pd.DataFrame:
    """JKP 153 characteristics and next-month excess return for eom in [start, end].

    The raw file is ~7 GB and not sorted by date, so the first request for a
    window scans it once and caches a float32 extract keyed by the window and
    the source file's size and mtime.
    """
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    from quantaalpha.data.kelly_adapter import factor_columns

    source = Path(source)
    start_eom = pd.Timestamp(start).to_period("M").to_timestamp(how="end").normalize()
    end_eom = pd.Timestamp(end).to_period("M").to_timestamp(how="end").normalize()
    stat = source.stat()
    cache_dir = Path(cache_dir)
    cache = cache_dir / (
        f"jkp153_{start_eom:%Y%m}_{end_eom:%Y%m}_{stat.st_size}_{int(stat.st_mtime)}.parquet"
    )
    if cache.exists():
        return pd.read_parquet(cache).set_index(["eom", "permno"]).sort_index()

    parquet = pq.ParquetFile(source)
    characteristics = factor_columns(parquet)
    names = parquet.schema_arrow.names
    flags = [name for name in ("obs_main", "primary_sec") if name in names]
    columns = list(dict.fromkeys(["permno", "eom", "ret_exc_lead1m", *flags, *characteristics]))
    eom_position = names.index("eom")
    lo, hi = pa.scalar(start_eom.date()), pa.scalar(end_eom.date())

    def as_float(array):
        if pa.types.is_decimal(array.type) or pa.types.is_integer(array.type):
            array = pc.cast(array, pa.float64())
        return pc.cast(array, pa.float32()).to_numpy(zero_copy_only=False)

    parts = []
    for group in range(parquet.metadata.num_row_groups):
        stats = parquet.metadata.row_group(group).column(eom_position).statistics
        if stats is not None and stats.has_min_max and (stats.max < lo.as_py() or stats.min > hi.as_py()):
            continue
        table = parquet.read_row_group(group, columns=columns)
        eom = pc.cast(table["eom"], pa.date32())
        mask = pc.and_(pc.greater_equal(eom, lo), pc.less_equal(eom, hi))
        for flag in flags:  # one main row per security-month
            mask = pc.and_(mask, pc.equal(pc.cast(table[flag], pa.float64()), 1.0))
        table = table.filter(mask)
        if table.num_rows == 0:
            continue
        part = {"eom": pd.to_datetime(table["eom"].to_numpy(zero_copy_only=False)),
                "permno": pc.cast(table["permno"], pa.float64()).to_numpy(zero_copy_only=False)}
        part["ret_exc_lead1m"] = as_float(table["ret_exc_lead1m"])
        for name in characteristics:
            part[name] = as_float(table[name])
        parts.append(pd.DataFrame(part))
    if not parts:
        raise ValueError(f"No JKP rows between {start_eom:%Y-%m} and {end_eom:%Y-%m} in {source}")
    frame = pd.concat(parts, ignore_index=True).dropna(subset=["permno"])
    frame["permno"] = frame["permno"].astype(np.int64)
    frame = frame.drop_duplicates(["eom", "permno"], keep="first").sort_values(["eom", "permno"])

    cache_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=cache_dir, suffix=".partial", delete=False) as handle:
        staged = Path(handle.name)
    try:
        frame.to_parquet(staged, index=False)
        os.replace(staged, cache)  # atomic publish
    finally:
        staged.unlink(missing_ok=True)
    return frame.set_index(["eom", "permno"])


# --- Regressions ------------------------------------------------------------

def _rank_center(values: np.ndarray) -> np.ndarray:
    """Column-wise cross-sectional rank in [-0.5, 0.5]; missing -> 0."""
    frame = pd.DataFrame(values)
    ranked = frame.rank(method="average", pct=True) - 0.5
    return ranked.fillna(0.0).to_numpy(dtype=np.float64)


def _ols(y: np.ndarray, x: np.ndarray) -> tuple[float, float, np.ndarray]:
    """R^2, adjusted R^2 and coefficients of y on [1, x] (constant columns dropped).

    Solved on the (k+1)x(k+1) Gram matrix rather than by SVD of the n x (k+1)
    design: the regressors are bounded ranks, so the normal equations are well
    conditioned, and this is ~50x faster for 3,000 stocks x 154 regressors.
    The coefficient rank (after dropping exactly collinear columns) sets k.
    """
    if x.shape[1]:
        x = x[:, np.ptp(x, axis=0) > 0]
    design = np.column_stack([np.ones(len(y)), x])
    gram = design.T @ design
    moment = design.T @ y
    coef, _, rank, _ = np.linalg.lstsq(gram, moment, rcond=1e-12)
    ssr = float(y @ y - 2.0 * coef @ moment + coef @ gram @ coef)
    tss = float(((y - y.mean()) ** 2).sum())
    r2 = 1.0 - max(ssr, 0.0) / tss if tss > 0 else 0.0
    n, k = len(y), int(rank) - 1
    adj = 1.0 - (1.0 - r2) * (n - 1) / (n - k - 1) if n - k - 1 > 0 else float("nan")
    return r2, adj, coef


def newey_west_t(series: np.ndarray, lags: int) -> float:
    """t-stat of the mean with a Bartlett-kernel HAC standard error."""
    x = np.asarray(series, dtype=np.float64)
    x = x[np.isfinite(x)]
    t = len(x)
    if t < 3:
        return float("nan")
    e = x - x.mean()
    variance = float(e @ e) / t
    for lag in range(1, min(lags, t - 1) + 1):
        variance += 2.0 * (1.0 - lag / (lags + 1)) * float(e[lag:] @ e[:-lag]) / t
    if variance <= 0:
        return float("nan")
    return float(x.mean() / math.sqrt(variance / t))


def default_nw_lags(months: int) -> int:
    return max(1, int(math.floor(4 * (months / 100.0) ** (2.0 / 9.0))))


def cross_sectional_r2(signals: pd.DataFrame, jkp: pd.DataFrame,
                       universe: pd.Index | None = None) -> dict[str, dict]:
    """Average monthly R^2 of each signal column alone, JKP alone and JKP + signal.

    ``signals`` and ``jkp`` are indexed (eom, permno); ``jkp`` holds the
    characteristics plus ``ret_exc_lead1m``. ``universe`` (an (eom, permno)
    index) restricts the sample, e.g. to stocks the backtest could trade.
    """
    characteristics = [c for c in jkp.columns if c != "ret_exc_lead1m"]
    joined = signals.join(jkp, how="inner")
    if universe is not None:
        joined = joined[joined.index.isin(universe)]
    joined = joined[np.isfinite(joined["ret_exc_lead1m"].to_numpy(dtype=np.float64))]
    k_full = len(characteristics) + 1
    per_signal: dict[str, list[dict]] = {name: [] for name in signals.columns}
    # Thousands of small (155 x 155) solves: multithreaded BLAS spends far more
    # time synchronising than computing, ~15x slower on a busy machine.
    try:
        from threadpoolctl import threadpool_limits
        limit = threadpool_limits(1)
    except ImportError:  # pragma: no cover - optional dependency
        limit = None
    try:
        _monthly_regressions(joined, signals.columns, characteristics, k_full, per_signal)
    finally:
        if limit is not None:
            limit.restore_original_limits()
    return _summarise(per_signal)


def _monthly_regressions(joined, names, characteristics, k_full, per_signal) -> None:
    for eom, month in joined.groupby(level="eom", sort=True):
        y_all = month["ret_exc_lead1m"].to_numpy(dtype=np.float64)
        # Characteristics are ranked once per month over the whole sample, so
        # every signal is compared against the same JKP regressors.
        z_all = _rank_center(month[characteristics].to_numpy(dtype=np.float64))
        jkp_cache: dict[bytes, tuple[float, float]] = {}
        for name in names:
            raw = month[name].to_numpy(dtype=np.float64)
            mask = np.isfinite(raw)
            n = int(mask.sum())
            if n < k_full + 1 + MIN_EXTRA_OBSERVATIONS:
                continue
            y = y_all[mask]
            f = _rank_center(raw[mask][:, None])
            z = z_all[mask]
            r2_f, adj_f, coef_f = _ols(y, f)
            key = np.packbits(mask).tobytes()
            if key not in jkp_cache:
                jkp_cache[key] = _ols(y, z)[:2]
            r2_z, adj_z = jkp_cache[key]
            r2_c, adj_c, coef_c = _ols(y, np.column_stack([z, f]))
            slope_with_jkp = float(coef_c[-1]) if np.ptp(f) > 0 else float("nan")
            per_signal[name].append({
                "eom": eom, "n": n,
                "r2_signal": r2_f, "adj_r2_signal": adj_f,
                "r2_jkp": r2_z, "adj_r2_jkp": adj_z,
                "r2_combined": r2_c, "adj_r2_combined": adj_c,
                "slope_alone": float(coef_f[-1]) if len(coef_f) > 1 else float("nan"),
                "slope_with_jkp": slope_with_jkp,
            })


def _summarise(per_signal: dict[str, list[dict]]) -> dict[str, dict]:
    results: dict[str, dict] = {}
    for name, rows in per_signal.items():
        if not rows:
            results[name] = {"months": 0}
            continue
        frame = pd.DataFrame(rows)
        lags = default_nw_lags(len(frame))
        delta = (frame["adj_r2_combined"] - frame["adj_r2_jkp"]).to_numpy()
        results[name] = {
            "months": int(len(frame)),
            "first_month": frame["eom"].min().strftime("%Y-%m"),
            "last_month": frame["eom"].max().strftime("%Y-%m"),
            "average_stocks": float(frame["n"].mean()),
            "r2_signal": float(frame["r2_signal"].mean()),
            "adj_r2_signal": float(frame["adj_r2_signal"].mean()),
            "r2_jkp": float(frame["r2_jkp"].mean()),
            "adj_r2_jkp": float(frame["adj_r2_jkp"].mean()),
            "r2_combined": float(frame["r2_combined"].mean()),
            "adj_r2_combined": float(frame["adj_r2_combined"].mean()),
            "delta_adj_r2": float(np.nanmean(delta)),
            "delta_adj_r2_t": newey_west_t(delta, lags),
            "delta_adj_r2_positive_share": float(np.nanmean(delta > 0)),
            "slope_alone": float(frame["slope_alone"].mean()),
            "slope_alone_t": newey_west_t(frame["slope_alone"].to_numpy(), lags),
            "slope_with_jkp": float(frame["slope_with_jkp"].mean()),
            "slope_with_jkp_t": newey_west_t(frame["slope_with_jkp"].to_numpy(), lags),
            "nw_lags": lags,
        }
    return results


def jkp_r2_report(signals: pd.DataFrame, kinds: Mapping[str, str], start, end,
                  env: Mapping[str, str], project_root: str | Path,
                  universe: pd.Index | None = None,
                  kept: set[str] | None = None) -> dict:
    """Run :func:`cross_sectional_r2` against the JKP panel and describe the method."""
    source, cache_dir = jkp_source_and_cache(env, project_root)
    if not source.exists():
        return {"available": False,
                "reason": f"JKP 153 file not found at {source} (is the DMASTER disk mounted?)"}
    jkp = load_jkp_window(source, start, end, cache_dir)
    results = cross_sectional_r2(signals, jkp, universe=universe)
    rows = []
    for name, stats in results.items():
        rows.append({"name": name, "kind": kinds.get(name, "factor"),
                     "in_model": kept is None or kinds.get(name) == "model" or name in kept,
                     **stats})
    # NaN (e.g. a t-stat with too few months) is not valid JSON for the UI.
    rows = [{key: (None if isinstance(value, float) and not math.isfinite(value) else value)
             for key, value in row.items()} for row in rows]
    rows.sort(key=lambda row: (row["kind"] != "model", -(row.get("delta_adj_r2") or -1e9)))
    return {
        "available": True,
        "method": "monthly_cross_sectional_ols_fama_macbeth",
        "dependent": "ret_exc_lead1m (JKP next-month excess return)",
        "regressors": "cross-sectional ranks in [-0.5, 0.5], missing = 0",
        "characteristics": int(jkp.shape[1] - 1),
        "signal_timing": "value on the last trading day of month t",
        "test_period": [str(start), str(end)],
        "source": str(source),
        "signals": rows,
    }
