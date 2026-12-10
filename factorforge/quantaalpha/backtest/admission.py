"""Admission test for mined factors, and the same test run on the JKP 153.

A factor is admitted when the Newey-West t-statistic of its mean monthly Rank
IC clears a multiple-testing bar:

    |t| >= max(t_floor, z_{1 - alpha / (2 N)})

and its Fama-MacBeth slope, with all JKP characteristics as controls, keeps a
t of at least ``jkp_slope_t`` in the same direction (see :func:`decide`),

where N is the number of candidate factors tried so far on the same market,
universe and sample (``research.trial_ledger``). The bar follows the SEADS
admission gate (Pan, Ding and Giesecke 2026, arXiv 2609.00731).

The test, for a signal known at month end t:

1. take the signal on the last trading day of month t;
2. pair it with the JKP next-month excess return ``ret_exc_lead1m``;
3. compute the Spearman correlation across the stocks of the run's universe
   that have both (months with fewer than ``min_stocks`` pairs are skipped);
4. t = Newey-West t of the mean of that monthly series.

The sample runs from the training start to one month before the validation
end, so the last return used is realised inside the validation window and no
test-period return is read.

The JKP 153 characteristics go through exactly the same function
(:func:`jkp_benchmark`), over the same months and universe, so a mined
factor's t can be placed among theirs (:func:`jkp_score`).
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path
from statistics import NormalDist
from typing import Any, Mapping, Optional

import numpy as np
import pandas as pd
from scipy.stats import rankdata

from quantaalpha.backtest import jkp_r2

RETURN_COLUMN = "ret_exc_lead1m"
MIN_MONTHS = 60


def bonferroni_bar(n: int, alpha: float = 0.05, floor: float = 3.0) -> float:
    """Two-sided Bonferroni critical value over ``n`` trials, never below ``floor``."""
    n = max(1, int(n))
    return max(float(floor), NormalDist().inv_cdf(1.0 - alpha / (2.0 * n)))


def _month_end(value) -> pd.Timestamp:
    return pd.Timestamp(value).to_period("M").to_timestamp(how="end").normalize()


def sample_window(env: Mapping[str, str]) -> tuple[pd.Timestamp, pd.Timestamp]:
    """First and last signal month end of the admission sample.

    The last signal month is the latest one whose following month ends on or
    before the validation end.
    """
    start, end = env.get("TRAIN_START_DATE"), env.get("VALID_END_DATE")
    if not start or not end:
        raise ValueError("TRAIN_START_DATE and VALID_END_DATE are needed for the admission sample")
    end = pd.Timestamp(end).normalize()
    # The validation end closes its month when no business day follows it in that month.
    closes_month = (end + pd.offsets.BDay(1)).to_period("M") != end.to_period("M")
    last_return_month = end.to_period("M") if closes_month else end.to_period("M") - 1
    last = (last_return_month - 1).to_timestamp(how="end").normalize()
    first = _month_end(start)
    if last < first:
        raise ValueError(f"Admission sample {start} to {end} holds no complete month")
    return first, last


def universe_index(provider_uri: str | Path, market: str,
                   first_eom: pd.Timestamp, last_eom: pd.Timestamp) -> Optional[pd.MultiIndex]:
    """(eom, permno) pairs in the qlib universe on each month's last trading day.

    None when the store's calendar or instrument file cannot be read.
    """
    root = Path(os.path.expanduser(str(provider_uri)))
    try:
        days = pd.to_datetime((root / "calendars" / "day.txt").read_text().split())
        members = pd.read_csv(root / "instruments" / f"{market}.txt", sep="\t", header=None,
                              names=["instrument", "start", "end"], parse_dates=["start", "end"])
    except (OSError, ValueError):
        return None
    days = days[(days >= first_eom.to_period("M").to_timestamp()) & (days <= last_eom)]
    if days.empty or members.empty:
        return None
    last_days = pd.Series(days, index=days.to_period("M")).groupby(level=0).max()
    permno = jkp_r2._permno(pd.Index(members["instrument"]))
    start, end = members["start"].to_numpy(), members["end"].to_numpy()
    eoms, permnos = [], []
    for period, day in last_days.items():
        inside = (start <= day.to_datetime64()) & (end >= day.to_datetime64()) & np.isfinite(permno)
        eoms.append(np.full(int(inside.sum()), period.to_timestamp(how="end").normalize().to_datetime64()))
        permnos.append(permno[inside].astype(np.int64))
    index = pd.MultiIndex.from_arrays([np.concatenate(eoms), np.concatenate(permnos)], names=["eom", "permno"])
    return index.drop_duplicates()


def rank_ic_test(signals: pd.DataFrame, returns: pd.Series, min_stocks: int = 30) -> dict[str, dict]:
    """Monthly Rank IC of each signal column and the Newey-West t of its mean.

    ``signals`` and ``returns`` are indexed (eom, permno).
    """
    joined = signals.join(returns.rename("__ret__"), how="inner")
    names = list(signals.columns)
    series: dict[str, list[tuple[pd.Timestamp, float, int]]] = {name: [] for name in names}
    for eom, month in joined.groupby(level="eom", sort=True):
        y = month["__ret__"].to_numpy(dtype=np.float64)
        y_ok = np.isfinite(y)
        if int(y_ok.sum()) < min_stocks:
            continue
        values = month[names].to_numpy(dtype=np.float64)
        for position, name in enumerate(names):
            x = values[:, position]
            mask = y_ok & np.isfinite(x)
            n = int(mask.sum())
            if n < min_stocks:
                continue
            rx, ry = rankdata(x[mask]), rankdata(y[mask])
            if np.ptp(rx) == 0 or np.ptp(ry) == 0:
                continue
            series[name].append((eom, float(np.corrcoef(rx, ry)[0, 1]), n))
    results = {}
    for name, rows in series.items():
        if not rows:
            results[name] = {"months": 0, "t_stat": float("nan"), "rank_ic_mean": float("nan")}
            continue
        ics = np.array([row[1] for row in rows])
        lags = jkp_r2.default_nw_lags(len(ics))
        results[name] = {
            "months": int(len(ics)),
            "first_month": rows[0][0].strftime("%Y-%m"),
            "last_month": rows[-1][0].strftime("%Y-%m"),
            "average_stocks": float(np.mean([row[2] for row in rows])),
            "rank_ic_mean": float(ics.mean()),
            "ic_positive_share": float(np.mean(ics > 0)),
            "nw_lags": lags,
            "t_stat": jkp_r2.newey_west_t(ics, lags),
        }
    return results


@dataclass
class Sample:
    """The admission sample: JKP characteristics and next-month returns on the run's universe."""
    available: bool
    reason: str = ""
    jkp: Optional[pd.DataFrame] = None
    window: tuple = ()
    source: str = ""
    universe: str = ""
    signature: dict = field(default_factory=dict)

    @property
    def characteristics(self) -> list[str]:
        return [c for c in self.jkp.columns if c != RETURN_COLUMN] if self.jkp is not None else []


_samples: dict[str, Sample] = {}


def load_sample(env: Mapping[str, str], project_root: str | Path) -> Sample:
    """The sample for the scope in ``env``; ``available`` is False with a reason when it cannot be built."""
    mode = str(env.get("MARKET_MODE", "us")).lower()
    if mode != "us":
        return Sample(False, "The admission test uses JKP monthly returns, which cover US stocks only")
    try:
        first, last = sample_window(env)
    except ValueError as error:
        return Sample(False, str(error))
    source, cache_dir = jkp_r2.jkp_source_and_cache(env, project_root)
    if not source.exists():
        return Sample(False, f"JKP 153 file not found at {source} (is the DMASTER disk mounted?)")
    market = env.get("QLIB_MARKET") or "sp500"
    stat = source.stat()
    key = f"{market}|{first:%Y%m}|{last:%Y%m}|{source}|{stat.st_size}|{int(stat.st_mtime)}|{env.get('QLIB_DATA_DIR')}"
    if key in _samples:
        return _samples[key]
    jkp = jkp_r2.load_jkp_window(source, first, last, cache_dir)
    universe = universe_index(env.get("QLIB_DATA_DIR") or "", market, first, last)
    if universe is None:
        universe_note = "all JKP stocks (universe file unreadable)"
    else:
        jkp = jkp[jkp.index.isin(universe)]
        universe_note = market
    months = int(jkp.index.get_level_values("eom").nunique()) if len(jkp) else 0
    if months < MIN_MONTHS:
        sample = Sample(False, f"Only {months} months of JKP data in the sample; {MIN_MONTHS} are required")
    else:
        sample = Sample(
            True, jkp=jkp, window=(first, last), source=str(source), universe=universe_note,
            signature={"market": market, "first": f"{first:%Y-%m}", "last": f"{last:%Y-%m}",
                       "source_size": stat.st_size, "source_mtime": int(stat.st_mtime),
                       "universe": universe_note, "rows": int(len(jkp))},
        )
    _samples[key] = sample
    return sample


def _finite(value) -> Optional[float]:
    return float(value) if isinstance(value, (int, float, np.floating)) and math.isfinite(value) else None


def test_candidates(daily_panel: pd.DataFrame, sample: Sample, min_stocks: int = 30) -> dict[str, dict]:
    """Admission statistics for every column of a daily (datetime, instrument) signal panel."""
    first, last = sample.window
    snapshot = jkp_r2.month_end_snapshot(daily_panel, first.to_period("M").to_timestamp(), last)
    stats = rank_ic_test(snapshot, sample.jkp[RETURN_COLUMN], min_stocks=min_stocks)
    try:
        controls = jkp_r2.cross_sectional_r2(snapshot, sample.jkp)
    except Exception:  # the slope is a score; the test itself does not depend on it
        controls = {}
    results = {}
    for name in snapshot.columns:
        own = stats.get(name, {"months": 0})
        if own["months"] < MIN_MONTHS or _finite(own.get("t_stat")) is None:
            results[name] = {
                "available": False,
                "reason": f"Only {own['months']} usable months in the sample; {MIN_MONTHS} are required",
            }
            continue
        extra = controls.get(name) or {}
        results[name] = {
            "available": True,
            **{key: (_finite(value) if isinstance(value, float) else value) for key, value in own.items()},
            "slope_with_jkp_t": _finite(extra.get("slope_with_jkp_t")),
            "delta_adj_r2": _finite(extra.get("delta_adj_r2")),
            "sample": [f"{first:%Y-%m}", f"{last:%Y-%m}"],
        }
    return results

test_candidates.__test__ = False  # not a pytest test


def decide(t_stat: float, slope_with_jkp_t: Optional[float], n: int, alpha: float = 0.05,
           floor: float = 3.0, jkp_slope_t: float = 1.0, near_pass_t: float = 2.5) -> dict[str, Any]:
    """The admission decision for one factor at trial count ``n``.

    Two conditions, both required:

    1. |t| of the mean monthly Rank IC >= max(floor, Bonferroni bound over n);
    2. the Fama-MacBeth slope t with all JKP characteristics as controls is at
       least ``jkp_slope_t`` in the direction of the Rank IC, so the factor
       still predicts returns, with the same sign, once the published
       characteristics are in the regression. ``jkp_slope_t <= 0`` switches
       this condition off. A slope that could not be estimated fails it.

    A factor that is not admitted but has |t| >= ``near_pass_t`` is a near-pass.
    """
    bar = bonferroni_bar(n, alpha, floor)
    clears_bar = abs(t_stat) >= bar
    if jkp_slope_t <= 0:
        clears_slope = True
    elif slope_with_jkp_t is None or not math.isfinite(slope_with_jkp_t):
        clears_slope = False
    else:
        clears_slope = math.copysign(1.0, t_stat) * slope_with_jkp_t >= jkp_slope_t
    admitted = clears_bar and clears_slope
    return {
        "bar": bar, "alpha": float(alpha), "t_floor": float(floor),
        "jkp_slope_bar": float(jkp_slope_t) if jkp_slope_t > 0 else None,
        "clears_bar": clears_bar, "clears_jkp_slope": clears_slope,
        "admitted": admitted,
        "near_pass": not admitted and abs(t_stat) >= near_pass_t,
    }


def jkp_benchmark(sample: Sample, cache_path: str | Path, min_stocks: int = 30) -> dict[str, float]:
    """t-statistic of every JKP characteristic under :func:`rank_ic_test`, cached per sample."""
    cache_path = Path(cache_path)
    signature = {**sample.signature, "min_stocks": min_stocks, "characteristics": len(sample.characteristics)}
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        if cached.get("signature") == signature:
            return {str(k): float(v) for k, v in cached["t_stats"].items()}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    stats = rank_ic_test(sample.jkp[sample.characteristics], sample.jkp[RETURN_COLUMN], min_stocks=min_stocks)
    t_stats = {name: float(s["t_stat"]) for name, s in stats.items()
               if s["months"] >= MIN_MONTHS and math.isfinite(s["t_stat"])}
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    staged = cache_path.with_suffix(cache_path.suffix + f".tmp.{os.getpid()}")
    staged.write_text(json.dumps({"signature": signature, "t_stats": t_stats}, indent=1), encoding="utf-8")
    os.replace(staged, cache_path)
    return t_stats


def jkp_score(t_stat: float, bar: float, benchmark: Mapping[str, float]) -> dict[str, Any]:
    """Where |t| falls among the JKP characteristics, whose signs are arbitrary."""
    magnitudes = [abs(v) for v in benchmark.values()]
    if not magnitudes:
        return {"jkp_percentile": None, "jkp_clearing_bar": None, "jkp_count": 0}
    return {
        "jkp_percentile": sum(1 for m in magnitudes if m < abs(t_stat)) / len(magnitudes),
        "jkp_clearing_bar": sum(1 for m in magnitudes if m >= bar),
        "jkp_count": len(magnitudes),
    }


_VIEW_FIELDS = {
    "status": "status", "reason": "reason", "admitted": "admitted", "near_pass": "nearPass",
    "t_stat": "tStat", "rank_ic_mean": "rankIcMean", "ic_positive_share": "icPositiveShare",
    "months": "months", "sample": "sample", "average_stocks": "averageStocks", "nw_lags": "nwLags",
    "jkp_slope_bar": "jkpSlopeBar", "clears_bar": "clearsBar", "clears_jkp_slope": "clearsJkpSlope",
    "bar": "bar", "n": "trialCount", "alpha": "alpha", "t_floor": "tFloor",
    "jkp_percentile": "jkpPercentile", "jkp_clearing_bar": "jkpClearingBar", "jkp_count": "jkpCount",
    "slope_with_jkp_t": "slopeWithJkpT", "delta_adj_r2": "deltaAdjR2",
    "in_archive": "inArchive", "universe": "universe",
}


def admission_view(block: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """A stored admission block with the field names the web UI uses; None when there is none."""
    if not block:
        return None
    return {target: block.get(source) for source, target in _VIEW_FIELDS.items() if source in block}
