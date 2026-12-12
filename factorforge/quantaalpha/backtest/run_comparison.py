"""Compare saved Kelly backtests with a pinned benchmark run.

The benchmark is a Kelly-only run (see ``benchmark_pin``); the others are
"Kelly 153 + LLM" runs made with the same settings. For each pair this module
reads only the saved files and computes, on the months both runs cover:

- spanning alpha: OLS of the run's monthly long-short net return on the
  benchmark's, with a Newey-West t for alpha;
- the paired differences in long-short net return and in Rank IC;
- the Ledoit and Wolf (2008) test of the Sharpe ratio difference;
- each run's return, risk, turnover and cost profile and decile returns;
- attribution from the Lasso/PLS coefficients saved at every refit.

These are test-period results (2015 on), read only when the user opens the
comparison. No other module in the package may import this one
(``tests/test_test_period_wall.py``).
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from statistics import NormalDist
from typing import Any, Iterable, Optional

import numpy as np
import pandas as pd

from quantaalpha.backtest.benchmark_pin import (
    COEFFICIENTS_SUFFIX,
    METRICS_SUFFIX,
    PREDICTIONS_SUFFIX,
    benchmark_stem,
    pinned_stems,
)
from quantaalpha.backtest.jkp_r2 import default_nw_lags, newey_west_t

KELLY_PREFIX = "kelly_jkp_"
LLM_PREFIX = "llm_"
MIN_COMMON_MONTHS = 12
PERIODS_PER_YEAR = 12

FORMULAS = {
    "spanning_alpha": (
        "r^A_t = α + β·r^B_t + ε_t, OLS on monthly long-short net returns; annual α = 12α; "
        "t uses a Newey-West (Bartlett) sandwich covariance"
    ),
    "return_difference": "d_t = r^A_t − r^B_t; annual mean = 12·mean(d); t = Newey-West t of mean(d)",
    "rank_ic_difference": (
        "ΔIC_t = RankIC^A_t − RankIC^B_t, RankIC_t = Spearman(score, ret_exc_lead1m) across "
        "stocks in month t; t = Newey-West t of mean(ΔIC)"
    ),
    "sharpe_difference": (
        "Ledoit–Wolf (2008): Δ = μ_A/σ_A − μ_B/σ_B with σ² = E[r²] − μ² (1/T); SE by the delta "
        "method with a Newey-West covariance of (r_A, r_B, r_A², r_B²); annualised ×√12; "
        "two-sided normal p-value"
    ),
    "cumulative_difference": "Σ_{s≤t} d_s, the running sum of monthly long-short net return differences",
    "cumulative_return": "Π_{s≤t}(1 + r_s) − 1 over the common months",
    "llm_weight_share": (
        "Σ_{LLM j}|b_j| / Σ_j|b_j| at each refit; factors are ranks in [−1, 1], so coefficients share one scale"
    ),
    "selection_rate": "share of refits at which the factor's coefficient is non-zero (absent counts as zero)",
    "profile": "each run's own full test period; equal settings make these the same months",
}

SETTINGS = (
    "market", "model_type", "train_range", "valid_range", "test_range",
    "retrain_months", "min_train_years", "missing_threshold",
    "correlation_pruning", "correlation_threshold", "portfolio_optimization", "transaction_cost",
)

PROFILE_FIELDS = (
    "annualized_gross_return", "annualized_net_return", "annualized_volatility", "sharpe_ratio",
    "max_drawdown", "annualized_turnover", "total_transaction_cost",
)


class NoBenchmarkError(Exception):
    """No benchmark is pinned, or the pinned run's files are gone."""


@dataclass
class Run:
    folder: Path
    stem: str
    payload: dict

    @property
    def metrics(self) -> dict:
        return self.payload.get("metrics") or {}

    @property
    def config(self) -> dict:
        return self.payload.get("config") or {}

    def path(self, suffix: str) -> Path:
        return self.folder / f"{self.stem}{suffix}"

    @property
    def created_at(self) -> str:
        stamp = self.path(METRICS_SUFFIX).stat().st_mtime
        return datetime.fromtimestamp(stamp).isoformat(timespec="seconds")


def load_run(folder: str | Path, stem: str) -> Run:
    folder = Path(folder)
    if not stem or Path(stem).name != stem:
        raise FileNotFoundError(f"Invalid run name {stem!r}")
    path = folder / f"{stem}{METRICS_SUFFIX}"
    if not path.is_file():
        raise FileNotFoundError(f"No saved run {stem!r} in {folder}")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path} is not a backtest result")
    return Run(folder, stem, payload)


def kelly_runs(folder: str | Path) -> list[Run]:
    """Every readable saved Kelly run in ``folder``, newest first."""
    folder = Path(folder)
    paths = sorted(folder.glob(f"{KELLY_PREFIX}*{METRICS_SUFFIX}"),
                   key=lambda path: path.stat().st_mtime, reverse=True)
    runs = []
    for path in paths:
        try:
            runs.append(load_run(folder, path.name[:-len(METRICS_SUFFIX)]))
        except (OSError, ValueError):
            continue
    return runs


# --- Settings -----------------------------------------------------------------

def long_short_summary(run: Run) -> dict:
    analytics = run.metrics.get("portfolio_analytics") or {}
    # With MAXSER on, "long_short" is the optimised book; compare equal-weight books.
    return analytics.get("long_short_equal_weight") or analytics.get("long_short") or {}


def transaction_cost(run: Run) -> Optional[float]:
    """Cost per unit of turnover: recorded, or worked back from the saved totals."""
    recorded = run.config.get("transaction_cost")
    if recorded is not None:
        return float(recorded)
    summary = long_short_summary(run)
    turnover = float(summary.get("average_turnover_per_rebalance") or 0.0) * float(summary.get("rebalance_count") or 0)
    if turnover <= 0:
        return None
    return round(float(summary.get("total_transaction_cost") or 0.0) / turnover, 8)


def settings(run: Run) -> dict:
    config, metrics = run.config, run.metrics
    pruning = metrics.get("correlation_pruning") or {}
    pruned = bool(pruning.get("enabled"))
    return {
        "market": config.get("market"),
        "model_type": config.get("model_type") or metrics.get("model_type"),
        "train_range": config.get("train_range"),
        "valid_range": config.get("valid_range"),
        "test_range": config.get("test_range"),
        "retrain_months": config.get("retrain_months"),
        "min_train_years": config.get("min_train_years"),
        "missing_threshold": config.get("missing_threshold"),
        "correlation_pruning": pruned,
        "correlation_threshold": pruning.get("threshold") if pruned else None,
        "portfolio_optimization": bool((metrics.get("portfolio_optimization") or {}).get("enabled")),
        "transaction_cost": transaction_cost(run),
    }


def _same(left: Any, right: Any) -> bool:
    numbers = (int, float)
    if (isinstance(left, numbers) and isinstance(right, numbers)
            and not isinstance(left, bool) and not isinstance(right, bool)):
        return math.isclose(float(left), float(right), rel_tol=1e-9, abs_tol=1e-12)
    return left == right


def settings_differences(benchmark: Run, run: Run) -> list[dict]:
    base, other = settings(benchmark), settings(run)
    return [{"setting": key, "benchmark": base[key], "run": other[key]}
            for key in SETTINGS if not _same(base[key], other[key])]


# --- Series ---------------------------------------------------------------------

def monthly_series(points: Optional[Iterable[dict]]) -> pd.Series:
    frame = pd.DataFrame(list(points or []))
    if frame.empty:
        return pd.Series(dtype=float)
    index = pd.to_datetime(frame["date"]).dt.to_period("M")
    series = pd.Series(frame["value"].astype(float).to_numpy(), index=index)
    return series[~series.index.duplicated(keep="last")].sort_index()


def long_short_returns(run: Run) -> pd.Series:
    """Monthly long-short net returns (the engine stores them as ``daily_net_returns``)."""
    return monthly_series(long_short_summary(run).get("daily_net_returns"))


def monthly_rank_ic(predictions: pd.DataFrame) -> pd.Series:
    """Spearman correlation of score and next-month return, month by month."""
    frame = predictions.replace([np.inf, -np.inf], np.nan).dropna(subset=["score", "ret_exc_lead1m"])
    values = {}
    for eom, group in frame.groupby("eom", sort=True):
        if len(group) < 3 or group["score"].nunique() < 2 or group["ret_exc_lead1m"].nunique() < 2:
            continue
        values[pd.Timestamp(eom).to_period("M")] = group["score"].corr(group["ret_exc_lead1m"], method="spearman")
    return pd.Series(values, dtype=float).sort_index()


def rank_ic_series(run: Run) -> Optional[pd.Series]:
    path = run.path(PREDICTIONS_SUFFIX)
    if not path.is_file():
        return None
    return monthly_rank_ic(pd.read_parquet(path, columns=["eom", "score", "ret_exc_lead1m"]))


# --- Statistics -----------------------------------------------------------------

def newey_west_covariance(moments: np.ndarray, lags: int) -> np.ndarray:
    """Bartlett-kernel long-run covariance of the rows of ``moments`` (a sum over t, not a mean)."""
    values = np.asarray(moments, dtype=np.float64)
    if values.ndim == 1:
        values = values[:, None]
    total = values.T @ values
    for lag in range(1, min(lags, len(values) - 1) + 1):
        gamma = values[lag:].T @ values[:-lag]
        total = total + (1.0 - lag / (lags + 1.0)) * (gamma + gamma.T)
    return total


def _ratio(numerator: float, denominator: float) -> float:
    return float(numerator / denominator) if denominator > 0 and math.isfinite(denominator) else float("nan")


def spanning_regression(run_returns, benchmark_returns, lags: int) -> dict:
    """OLS of the run's returns on the benchmark's; alpha and beta with Newey-West t."""
    y = np.asarray(run_returns, dtype=np.float64)
    x = np.asarray(benchmark_returns, dtype=np.float64)
    design = np.column_stack([np.ones(len(y)), x])
    bread = np.linalg.pinv(design.T @ design)
    coef = bread @ design.T @ y
    residual = y - design @ coef
    covariance = bread @ newey_west_covariance(design * residual[:, None], lags) @ bread
    standard_errors = np.sqrt(np.clip(np.diag(covariance), 0.0, None))
    total = float(((y - y.mean()) ** 2).sum())
    residual_sd = float(residual.std(ddof=2)) if len(y) > 2 else float("nan")
    # When the benchmark spans the run exactly (e.g. a run against its own re-run),
    # the residuals are rounding noise and coefficient / SE is noise over noise.
    exact = float(np.abs(residual).max()) <= 1e-12 * max(float(np.abs(y).max()), 1e-300)
    undefined = float("nan")
    return {
        "alpha_monthly": float(coef[0]),
        "alpha_annual": float(coef[0] * PERIODS_PER_YEAR),
        "alpha_t": undefined if exact else _ratio(coef[0], standard_errors[0]),
        "beta": float(coef[1]),
        "beta_t": undefined if exact else _ratio(coef[1], standard_errors[1]),
        "r2": 1.0 - float(residual @ residual) / total if total > 0 else float("nan"),
        "appraisal_ratio": undefined if exact else _ratio(coef[0], residual_sd) * math.sqrt(PERIODS_PER_YEAR),
    }


def mean_difference(difference, lags: int) -> dict:
    values = np.asarray(difference, dtype=np.float64)
    return {
        "mean": float(values.mean()),
        "t": newey_west_t(values, lags),
        "positive_share": float((values > 0).mean()),
    }


def sharpe_difference(run_returns, benchmark_returns, lags: int) -> dict:
    """Ledoit and Wolf (2008) delta-method test of SR(run) − SR(benchmark)."""
    a = np.asarray(run_returns, dtype=np.float64)
    b = np.asarray(benchmark_returns, dtype=np.float64)
    count = len(a)
    mu_a, mu_b = a.mean(), b.mean()
    gamma_a, gamma_b = (a * a).mean(), (b * b).mean()
    var_a, var_b = gamma_a - mu_a ** 2, gamma_b - mu_b ** 2
    if count < 3 or var_a <= 0 or var_b <= 0:
        return {"available": False, "reason": "A return series has no variance"}
    sr_a, sr_b = mu_a / math.sqrt(var_a), mu_b / math.sqrt(var_b)
    gradient = np.array([
        gamma_a / var_a ** 1.5,
        -gamma_b / var_b ** 1.5,
        -mu_a / (2.0 * var_a ** 1.5),
        mu_b / (2.0 * var_b ** 1.5),
    ])
    moments = np.column_stack([a - mu_a, b - mu_b, a * a - gamma_a, b * b - gamma_b])
    psi = newey_west_covariance(moments, lags) / count
    se = math.sqrt(max(float(gradient @ psi @ gradient) / count, 0.0))
    scale = math.sqrt(PERIODS_PER_YEAR)
    difference = sr_a - sr_b
    tested = se > 1e-12
    z = difference / se if tested else None
    return {
        "available": True,
        "run_sharpe": sr_a * scale,
        "benchmark_sharpe": sr_b * scale,
        "difference": difference * scale,
        "se": se * scale,
        "z": z,
        "p_value": 2.0 * (1.0 - NormalDist().cdf(abs(z))) if tested else None,
    }


def rank_ic_difference(benchmark_ic: Optional[pd.Series], run_ic: Optional[pd.Series]) -> dict:
    if benchmark_ic is None or run_ic is None:
        return {"available": False, "reason": "A predictions file is missing, so monthly Rank IC cannot be recomputed"}
    common = benchmark_ic.index.intersection(run_ic.index).sort_values()
    if len(common) < MIN_COMMON_MONTHS:
        return {"available": False, "reason": f"Only {len(common)} common months with Rank IC"}
    difference = (run_ic.loc[common] - benchmark_ic.loc[common]).to_numpy()
    return {
        "available": True,
        "months": int(len(common)),
        "benchmark_mean": float(benchmark_ic.loc[common].mean()),
        "run_mean": float(run_ic.loc[common].mean()),
        **mean_difference(difference, default_nw_lags(len(common))),
    }


def profile(run: Run) -> dict:
    summary, metrics = long_short_summary(run), run.metrics
    result = {field: summary.get(field) for field in PROFILE_FIELDS}
    result.update({
        "rank_ic": metrics.get("Rank IC"),
        "rank_icir": metrics.get("Rank ICIR"),
        "ic": metrics.get("IC"),
        "factor_count_last": metrics.get("selected_factor_count_last"),
        "llm_factor_count_last": (metrics.get("llm_factors") or {}).get("selected_last"),
        "lasso_alpha": (metrics.get("validation_detail") or {}).get("best_alpha"),
    })
    return result


def decile_returns(run: Run) -> list[Optional[float]]:
    deciles = run.metrics.get("decile_analytics") or {}
    return [(deciles.get(f"group_{number}") or {}).get("annualized_net_return") for number in range(1, 11)]


# --- Attribution ----------------------------------------------------------------

def read_coefficients(run: Run) -> Optional[pd.DataFrame]:
    path = run.path(COEFFICIENTS_SUFFIX)
    if not path.is_file():
        return None
    frame = pd.read_parquet(path)
    frame["refit_date"] = pd.to_datetime(frame["refit_date"])
    return frame


def selection_table(coefficients: pd.DataFrame) -> pd.DataFrame:
    """Per factor over all refits; a factor absent from a refit counts as a zero coefficient."""
    refits = coefficients["refit_date"].nunique()
    frame = coefficients.assign(selected=coefficients["coef"] != 0, magnitude=coefficients["coef"].abs())
    grouped = frame.groupby("factor")
    table = pd.DataFrame({
        "selection_rate": grouped["selected"].sum() / refits,
        "mean_coef": grouped["coef"].sum() / refits,
        "mean_abs_coef": grouped["magnitude"].sum() / refits,
    })
    last = frame[frame["refit_date"] == frame["refit_date"].max()].set_index("factor")["coef"]
    table["last_coef"] = last.reindex(table.index).fillna(0.0)
    return table.astype(float)


def llm_weight_share(coefficients: pd.DataFrame) -> list[dict]:
    frame = coefficients.assign(magnitude=coefficients["coef"].abs())
    total = frame.groupby("refit_date")["magnitude"].sum()
    llm = (frame[frame["factor"].str.startswith(LLM_PREFIX)]
           .groupby("refit_date")["magnitude"].sum()
           .reindex(total.index, fill_value=0.0))
    share = (llm / total.where(total > 0)).fillna(0.0)
    return [{"date": date.strftime("%Y-%m-%d"), "value": float(value)} for date, value in share.items()]


def pruning_exchanges(run: Run) -> dict:
    """Pairs where correlation pruning kept one of a Kelly and an LLM factor over the other."""
    clusters = (run.metrics.get("correlation_pruning") or {}).get("clusters") or []
    kelly_replaced, llm_removed = [], []
    for cluster in clusters:
        kept = str(cluster.get("representative") or "")
        for removed in cluster.get("removed") or []:
            name = str(removed.get("factor") or "")
            row = {"kept": kept, "removed": name, "correlation": removed.get("correlation")}
            if kept.startswith(LLM_PREFIX) and not name.startswith(LLM_PREFIX):
                kelly_replaced.append(row)
            elif name.startswith(LLM_PREFIX) and not kept.startswith(LLM_PREFIX):
                llm_removed.append(row)
    return {"kelly_replaced_by_llm": kelly_replaced, "llm_removed_for_kelly": llm_removed}


def attribution(run: Run, benchmark: Run) -> dict:
    result: dict[str, Any] = {
        "pruning": pruning_exchanges(run),
        "llm_factors_computed": (run.metrics.get("llm_factors") or {}).get("computed"),
    }
    coefficients = read_coefficients(run)
    if coefficients is None or coefficients.empty:
        result.update(available=False, reason=(
            "This run saved no coefficients: it predates coefficient saving or used LightGBM."
        ))
        return result
    table = selection_table(coefficients)
    llm = table[table.index.str.startswith(LLM_PREFIX)].sort_values("mean_abs_coef", ascending=False)
    result.update(
        available=True,
        refits=int(coefficients["refit_date"].nunique()),
        llm_factors=[{"factor": name, **row} for name, row in llm.to_dict("index").items()],
        llm_weight_share=llm_weight_share(coefficients),
    )
    base = read_coefficients(benchmark)
    if base is not None and not base.empty:
        before = selection_table(base)["selection_rate"]
        after = table["selection_rate"].reindex(before.index, fill_value=0.0)
        change = (after - before).sort_values()
        result["kelly_selection_change"] = [
            {"factor": factor, "benchmark_rate": float(before[factor]), "run_rate": float(after[factor]),
             "change": float(value)}
            for factor, value in change.head(10).items() if value < 0
        ]
    return result


# --- Payloads -------------------------------------------------------------------

def clean(value: Any) -> Any:
    """JSON-safe copy: NaN and infinity become None, numpy scalars become Python ones."""
    if isinstance(value, dict):
        return {str(key): clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(item) for item in value]
    if isinstance(value, np.bool_):
        return bool(value)
    if isinstance(value, np.integer):
        return int(value)
    if isinstance(value, (float, np.floating)):
        return float(value) if math.isfinite(value) else None
    return value


def run_summary(run: Run, benchmark: Optional[Run] = None, pinned: frozenset | set = frozenset()) -> dict:
    summary_ls, metrics = long_short_summary(run), run.metrics
    llm = metrics.get("llm_factors") or {}
    run_settings = settings(run)
    summary = {
        "stem": run.stem,
        "run_id": run.payload.get("run_id"),
        "created_at": run.created_at,
        "factor_source": run.payload.get("factor_source"),
        "model_type": run_settings["model_type"],
        "market": run_settings["market"],
        "test_range": run_settings["test_range"],
        "correlation_threshold": run_settings["correlation_threshold"],
        "factor_count_last": metrics.get("selected_factor_count_last"),
        "llm_factor_count": llm.get("computed"),
        "llm_selected_last": llm.get("selected_last"),
        "llm_quality_filter": llm.get("quality_filter"),
        "annualized_net_return": summary_ls.get("annualized_net_return"),
        "sharpe_ratio": summary_ls.get("sharpe_ratio"),
        "max_drawdown": summary_ls.get("max_drawdown"),
        "rank_ic": metrics.get("Rank IC"),
        "has_predictions": run.path(PREDICTIONS_SUFFIX).is_file(),
        "has_coefficients": run.path(COEFFICIENTS_SUFFIX).is_file(),
        "pinned": run.stem in pinned,
    }
    if benchmark is not None and run.stem != benchmark.stem:
        differences = settings_differences(benchmark, run)
        summary.update(comparable=not differences, differences=differences)
    return summary


def list_runs(folder: str | Path) -> dict:
    runs = kelly_runs(folder)
    stem = benchmark_stem(folder)
    base = next((run for run in runs if run.stem == stem), None)
    pinned = pinned_stems(folder)
    return clean({
        "benchmark": base.stem if base else None,
        "benchmark_settings": settings(base) if base else None,
        "runs": [run_summary(run, base, pinned) for run in runs],
    })


def compare_pair(benchmark: Run, run: Run, benchmark_ic: Optional[pd.Series] = None) -> dict:
    differences = settings_differences(benchmark, run)
    result: dict[str, Any] = {
        "stem": run.stem,
        "run_id": run.payload.get("run_id"),
        "comparable": not differences,
        "differences": differences,
    }
    if differences:
        return result
    run_series, base_series = long_short_returns(run), long_short_returns(benchmark)
    common = run_series.index.intersection(base_series.index).sort_values()
    if len(common) < MIN_COMMON_MONTHS:
        result.update(comparable=False, reason=f"Only {len(common)} common months (need {MIN_COMMON_MONTHS})")
        return result
    a, b = run_series.loc[common].to_numpy(), base_series.loc[common].to_numpy()
    lags = default_nw_lags(len(common))
    difference = a - b
    if benchmark_ic is None:
        benchmark_ic = rank_ic_series(benchmark)
    run_wealth, base_wealth = np.cumprod(1.0 + a) - 1.0, np.cumprod(1.0 + b) - 1.0
    running = np.cumsum(difference)
    result.update({
        "months": int(len(common)),
        "first_month": str(common[0]),
        "last_month": str(common[-1]),
        "nw_lags": lags,
        "profile": {"benchmark": profile(benchmark), "run": profile(run)},
        "spanning": spanning_regression(a, b, lags),
        "return_difference": {
            **mean_difference(difference, lags),
            "mean_annual": float(difference.mean() * PERIODS_PER_YEAR),
        },
        "sharpe_difference": sharpe_difference(a, b, lags),
        "rank_ic_difference": rank_ic_difference(benchmark_ic, rank_ic_series(run)),
        "curves": [
            {"date": month.to_timestamp(how="end").strftime("%Y-%m-%d"),
             "benchmark": float(base_wealth[i]), "run": float(run_wealth[i]), "difference": float(running[i])}
            for i, month in enumerate(common)
        ],
        "deciles": {"benchmark": decile_returns(benchmark), "run": decile_returns(run)},
        "attribution": attribution(run, benchmark),
    })
    return result


def compare_runs(folder: str | Path, stems: Iterable[str], benchmark: Optional[str] = None) -> dict:
    stem = benchmark or benchmark_stem(folder)
    if not stem:
        raise NoBenchmarkError("No benchmark is pinned; pin a Kelly-only run first")
    try:
        base = load_run(folder, stem)
    except FileNotFoundError as error:
        raise NoBenchmarkError(f"The benchmark run {stem!r} is no longer saved") from error
    base_ic = rank_ic_series(base)
    comparisons = [compare_pair(base, load_run(folder, other), base_ic) for other in stems if other != stem]
    return clean({
        "benchmark": run_summary(base),
        "settings": settings(base),
        "formulas": FORMULAS,
        "comparisons": comparisons,
    })
