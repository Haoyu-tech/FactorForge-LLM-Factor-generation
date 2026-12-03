"""Add LLM-mined factors to the monthly JKP/Kelly 153 panel.

LLM factors are Qlib formulas evaluated on the daily WRDS S&P 500 data. The
Kelly panel has one row per (permno, month end), and its characteristics are
measured on the stock's last trading day of that month. Each LLM factor is
therefore reduced to its last valid daily value inside the same calendar month,
so a month's row only uses information available by that month end and the
target (next month's excess return) stays strictly in the future.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

LLM_PREFIX = "llm_"
MIN_COVERAGE_WARNING = 0.5


def _level(index: pd.MultiIndex, name: str, fallback_is_datetime: bool) -> pd.Index:
    if name in index.names:
        return index.get_level_values(name)
    for position in range(index.nlevels):
        values = index.get_level_values(position)
        if pd.api.types.is_datetime64_any_dtype(values) == fallback_is_datetime:
            return values
    raise ValueError(f"Daily factor index has no {name!r} level: {index.names}")


def to_monthly(daily: pd.DataFrame) -> pd.DataFrame:
    """Last valid value per (permno, calendar month) of a daily factor frame.

    ``daily`` is indexed by (datetime, instrument) in either order, with Qlib
    WRDS instruments named ``P<permno>``. Instruments without a PERMNO (for
    example index tickers) are dropped.
    """
    if not isinstance(daily.index, pd.MultiIndex):
        raise ValueError("Daily LLM factors must be indexed by (datetime, instrument)")
    dates = pd.to_datetime(_level(daily.index, "datetime", True))
    instruments = pd.Series(_level(daily.index, "instrument", False).astype(str))
    permno = pd.to_numeric(
        instruments.str.extract(r"^[Pp](\d+)$", expand=False), errors="coerce"
    ).to_numpy()
    keep = ~np.isnan(permno)
    frame = daily.loc[keep].reset_index(drop=True)
    frame.insert(0, "eom", dates[keep].to_period("M").to_timestamp(how="end").normalize())
    frame.insert(0, "permno", permno[keep].astype("int64"))
    order = np.argsort(dates[keep].to_numpy(), kind="stable")
    # groupby.last() skips NaN per column, so a missing month-end value falls
    # back to the latest valid one earlier in the same month, never later.
    monthly = frame.iloc[order].groupby(["permno", "eom"], sort=True).last().reset_index()
    monthly["permno"] = monthly["permno"].astype("Int64")
    return monthly


def merge_llm_factors(
    panel: pd.DataFrame, monthly: pd.DataFrame, prefix: str = LLM_PREFIX
) -> tuple[pd.DataFrame, list[str], float]:
    """Left-join monthly LLM factors onto the Kelly panel on (permno, eom).

    Returns the merged panel (Kelly rows unchanged and in order), the new
    column names and the share of Kelly rows with at least one LLM value.
    """
    factor_columns = [column for column in monthly.columns if column not in ("permno", "eom")]
    renamed = {column: f"{prefix}{column}" for column in factor_columns}
    right = monthly.rename(columns=renamed)
    right["permno"] = pd.to_numeric(right["permno"], errors="coerce").astype("Int64")
    right["eom"] = pd.to_datetime(right["eom"])
    llm_columns = list(renamed.values())
    right[llm_columns] = right[llm_columns].astype("float32")
    left = panel.copy()
    left["permno"] = pd.to_numeric(left["permno"], errors="coerce").astype("Int64")
    left["eom"] = pd.to_datetime(left["eom"])
    merged = left.merge(right, on=["permno", "eom"], how="left", validate="many_to_one")
    coverage = float(merged[llm_columns].notna().any(axis=1).mean()) if len(merged) else 0.0
    if coverage == 0.0:
        raise ValueError(
            "LLM factors do not overlap the Kelly panel on (permno, month end); "
            "check that both use the WRDS S&P 500 universe"
        )
    return merged, llm_columns, coverage


def compute_llm_daily_factors(
    config_path: str | Path, factor_json: str | Path, quality_filter: str = "all"
) -> tuple[pd.DataFrame, list[dict]]:
    """Evaluate the LLM factor library on daily Qlib data (cache-backed)."""
    from quantaalpha.backtest.runner import BacktestRunner

    runner = BacktestRunner(str(config_path))
    runner._init_qlib()
    factor_config = runner.config.setdefault("factor_source", {})
    factor_config["type"] = "custom"
    factor_config.setdefault("custom", {})["json_files"] = [str(factor_json)]
    factor_config["custom"]["quality_filter"] = (
        quality_filter if quality_filter in ("high", "medium", "low") else None
    )
    _, custom_factors = runner._load_factors()
    if not custom_factors:
        raise ValueError(f"No LLM factors matched quality filter '{quality_filter}'")
    daily = runner._compute_custom_factors(custom_factors)
    if daily is None or daily.empty:
        raise ValueError("LLM factor computation returned no values")
    return daily.astype(np.float32), custom_factors


def add_llm_factors(
    panel: pd.DataFrame,
    config_path: str | Path,
    factor_json: str | Path,
    quality_filter: str = "all",
) -> tuple[pd.DataFrame, list[str], dict]:
    """Compute, align and merge LLM factors; returns (panel, columns, report)."""
    daily, requested = compute_llm_daily_factors(config_path, factor_json, quality_filter)
    monthly = to_monthly(daily)
    del daily
    merged, columns, coverage = merge_llm_factors(panel, monthly)
    if coverage < MIN_COVERAGE_WARNING:
        logger.warning("LLM factors cover only %.1f%% of Kelly rows", coverage * 100)
    report = {
        "requested": len(requested),
        "computed": len(columns),
        "quality_filter": quality_filter,
        "row_coverage": coverage,
        "alignment": "last_valid_daily_value_within_calendar_month",
        "columns": columns,
    }
    return merged, columns, report
