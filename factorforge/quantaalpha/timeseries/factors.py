"""Formula factors on one asset's bars."""
from __future__ import annotations

import logging
import re
from contextlib import contextmanager

import numpy as np
import pandas as pd

from quantaalpha.timeseries import minute

FIELDS = ("$open", "$high", "$low", "$close", "$volume", "$return")
# These compare instruments on one date. With a single asset they are constant or undefined.
CROSS_SECTIONAL = ("RANK", "MEAN", "STD", "SKEW", "KURT", "MEDIAN", "ZSCORE", "SCALE")
_CROSS = re.compile(r"(?<![A-Za-z0-9_])(" + "|".join(CROSS_SECTIONAL) + r")\s*\(", re.IGNORECASE)
_FIELD = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*")
CHECK_BARS, CUT_BARS = 4000, 500


def formula_problem(expression: str) -> str | None:
    """Why a formula cannot run on a single asset's OHLCV bars, or None."""
    try:
        expression, calls = minute.extract(expression)
    except ValueError as exc:
        return str(exc)
    fields = [field for field in _FIELD.findall(expression) if not field.startswith(minute.PLACEHOLDER)]
    if not fields and not calls:
        return "no $field in the formula"
    unknown = sorted(set(fields) - set(FIELDS))
    if unknown:
        return f"fields not in the bar data: {', '.join(unknown)}"
    cross = sorted({name.upper() for name in _CROSS.findall(expression)})
    if cross:
        return f"cross-sectional functions need several assets: {', '.join(cross)}"
    return None


@contextmanager
def _calculator_errors():
    """Collect what the calculator logs; it returns None without saying why."""
    messages: list[str] = []
    handler = logging.Handler(logging.WARNING)
    handler.emit = lambda record: messages.append(record.getMessage())
    logger = logging.getLogger("quantaalpha.backtest.custom_factor_calculator")
    logger.addHandler(handler)
    try:
        yield messages
    finally:
        logger.removeHandler(handler)


def _evaluate(bars: pd.DataFrame, name: str, expression: str) -> pd.Series | None:
    from quantaalpha.backtest.custom_factor_calculator import CustomFactorCalculator

    frame = bars.rename(columns=lambda column: f"${column}")
    frame.index = pd.MultiIndex.from_arrays(
        [bars.index, np.full(len(bars), "ASSET")], names=["datetime", "instrument"],
    )
    # The parser rejects a negative first term of an argument, as in MAX(x, -4).
    expression = re.sub(r",\s*-", ",0-", expression)
    result = CustomFactorCalculator(data_df=frame).calculate_factor(name, expression)
    if result is None:
        return None
    values = pd.to_numeric(result.droplevel("instrument"), errors="coerce").reindex(bars.index)
    return values.astype(float).replace([np.inf, -np.inf], np.nan)


def uses_future_bars(bars: pd.DataFrame, name: str, expression: str) -> bool:
    """True when values before a cut change once the bars after the cut are removed."""
    sample = bars.iloc[-CHECK_BARS:]
    cut = len(sample) - min(CUT_BARS, len(sample) // 4)
    full, past = _evaluate(sample, name, expression), _evaluate(sample.iloc[:cut], name, expression)
    if full is None or past is None:
        return False
    return not np.allclose(full.iloc[:cut], past, rtol=1e-6, atol=1e-9, equal_nan=True)


def compute_factors(bars: pd.DataFrame, formulas: list[dict],
                    minutes: minute.Minutes | None = None) -> tuple[pd.DataFrame, list[dict]]:
    """Factor values (known at each bar's close) and the formulas that were skipped."""
    values, skipped = {}, []
    for item in formulas:
        name, expression = item["name"], item["expression"]
        problem, frame = formula_problem(expression), bars
        if problem is None:
            expression, calls = minute.extract(expression)
            if calls and minutes is None:
                problem = "minute functions need 1-minute data"
            elif calls:
                frame = minutes.add_fields(bars, calls)
        if problem is None and uses_future_bars(frame, name, expression):
            problem = "the formula uses future bars"
        if problem is None:
            with _calculator_errors() as errors:
                result = _evaluate(frame, name, expression)
            if result is None:
                detail = errors[-1].split("]: ", 1)[-1].strip()[:150] if errors else ""
                problem = "the formula could not be computed" + (f": {detail}" if detail else "")
            elif result.notna().mean() < 0.5 or result.nunique() < 2:
                problem = "mostly empty or constant"
            else:
                values[name] = result
        if problem is not None:
            skipped.append({"name": name, "expression": item["expression"], "reason": problem})
        print(f"factor {name}: {problem or 'ok'}", flush=True)
    return pd.DataFrame(values, index=bars.index), skipped
