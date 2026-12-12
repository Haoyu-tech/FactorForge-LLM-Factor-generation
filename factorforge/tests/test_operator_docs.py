"""The operators the LLM is told about are the operators factor.py computes.

Four operator lists reach the LLM: the construction prompt's and three copies
in the coder prompts. Every documented call must compute a value for every
stock-day when evaluated the way the generated factor.py evaluates it, a
description must say what the code computes, and the copies must agree.
"""

import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import yaml

import quantaalpha.factors.coder.function_lib as function_lib
from quantaalpha.factors.coder.expr_parser import (
    bind_factor_columns,
    parse_expression,
    parse_symbol,
    validate_factor_symbols,
)

FACTORS = Path(function_lib.__file__).resolve().parents[1]
PROMPTS = FACTORS / "prompts" / "prompts.yaml"
QA_PROMPTS = FACTORS / "coder" / "qa_prompts.yaml"
OPERATOR_LIST_KEYS = {
    PROMPTS: ("function_lib_description",),
    QA_PROMPTS: (
        "function_lib_description",
        "evaluator_code_feedback_v1_system",
        "evolving_strategy_factor_implementation_v1_system",
    ),
}
ENTRY = re.compile(r"^\s*- \*\*(.+?)\*\*:\s*(.*?)\s*$", re.M)


def _operator_lists() -> dict[str, dict[str, str]]:
    lists = {}
    for path, keys in OPERATOR_LIST_KEYS.items():
        prompts = yaml.safe_load(path.read_text(encoding="utf-8"))
        for key in keys:
            entries = ENTRY.findall(prompts[key])
            lists[f"{path.name}:{key}"] = {sig: text for sig, text in entries if "(" in sig}
    return lists


OPERATOR_LISTS = _operator_lists()
SIGNATURES = sorted(set().union(*OPERATOR_LISTS.values()))

# What each documented argument stands for in a test call.
ARGUMENTS = {
    "A": "$close",
    "B": "$volume",
    "C": "($close > $open)",
    "C1": "($close > $open)",
    "C2": "($volume > DELAY($volume, 1))",
    "n": "5",
    "p": "5",
    "d": "5",
    "q": "0.5",
    "m": "2",
    "short_window": "3",
    "long_window": "6",
    "target_sum": "1",
}
ARGUMENT = re.compile(r"\b(" + "|".join(sorted(ARGUMENTS, key=len, reverse=True)) + r")\b")


def _call(signature: str) -> str:
    """A concrete expression for a documented signature."""
    if signature == "SEQUENCE(n)":
        # The docs allow SEQUENCE only as REGBETA's or REGRESI's second argument.
        return "REGBETA($close, SEQUENCE(5), 5)"
    return ARGUMENT.sub(lambda match: ARGUMENTS[match.group(1)], signature)


def _factor_values(expression: str, df: pd.DataFrame) -> pd.Series:
    """The column factor.py writes for an expression (see coder/template.jinjia2)."""
    validate_factor_symbols(expression, df.columns)
    parsed = parse_expression(parse_symbol(expression, df.columns))
    parsed = bind_factor_columns(parsed, df.columns)
    namespace = {name: getattr(function_lib, name) for name in dir(function_lib) if not name.startswith("_")}
    namespace.update({"df": df, "np": np, "pd": pd})
    out = df.copy()
    out["factor"] = eval(parsed, namespace)
    return out["factor"].astype(np.float64)


def _descriptions(signature: str) -> dict[str, str]:
    return {source: ops[signature] for source, ops in OPERATOR_LISTS.items() if signature in ops}


def _assert_described(signature: str, *phrases: str) -> None:
    descriptions = _descriptions(signature)
    assert descriptions, f"{signature} is not documented"
    for source, text in descriptions.items():
        for phrase in phrases:
            assert phrase in text, f"{source}: {signature} should say {phrase!r}; it says {text!r}"


def _construction_prompt() -> str:
    return yaml.safe_load(PROMPTS.read_text(encoding="utf-8"))["hypothesis2experiment"]["system_prompt"]


@pytest.fixture(scope="module")
def panel() -> pd.DataFrame:
    rng = np.random.default_rng(7)
    dates = pd.bdate_range("2014-01-02", periods=40)
    stocks = ["S1", "S2", "S3", "S4", "S5"]
    index = pd.MultiIndex.from_product([dates, stocks], names=["datetime", "instrument"])
    growth = pd.Series(np.exp(rng.normal(0.0, 0.02, len(index))), index=index)
    close = 20 * growth.groupby(level="instrument").cumprod()
    open_ = close * (1 + rng.normal(0.0, 0.01, len(index)))
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0.0, 0.005, len(index))))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0.0, 0.005, len(index))))
    volume = pd.Series(rng.lognormal(10.0, 0.5, len(index)), index=index)
    df = pd.DataFrame({"$open": open_, "$close": close, "$high": high, "$low": low, "$volume": volume})
    # factor.py derives $return the same way when the data file lacks it.
    df["$return"] = df["$close"].groupby(level="instrument").pct_change(fill_method=None)
    return df


def _one_stock(closes) -> pd.DataFrame:
    index = pd.MultiIndex.from_product(
        [pd.bdate_range("2014-01-02", periods=len(closes)), ["S1"]], names=["datetime", "instrument"]
    )
    return pd.DataFrame({"$close": np.asarray(closes, dtype=float)}, index=index)


def test_all_four_operator_lists_are_read():
    assert len(OPERATOR_LISTS) == 4
    assert all(len(ops) > 50 for ops in OPERATOR_LISTS.values())


@pytest.mark.parametrize("signature", SIGNATURES)
def test_every_documented_operator_computes_a_value_for_every_stock_day(signature, panel):
    values = _factor_values(_call(signature), panel)
    assert values.index.equals(panel.index)
    assert np.isfinite(values).mean() > 0.8, f"{_call(signature)} is mostly missing"


def test_every_operator_list_describes_each_operator_the_same_way():
    differing = {
        signature: descriptions
        for signature in SIGNATURES
        if len(set((descriptions := _descriptions(signature)).values())) > 1
    }
    assert not differing, differing


def test_one_argument_max_and_min_are_the_cross_sectional_extremes(panel):
    close = panel["$close"]
    by_day = close.groupby(level="datetime")
    np.testing.assert_allclose(_factor_values("MAX($close)", panel), by_day.transform("max"))
    np.testing.assert_allclose(_factor_values("MIN($close)", panel), by_day.transform("min"))
    # Two or three arguments, or a number, stay element-wise.
    np.testing.assert_allclose(_factor_values("MAX($close, $open)", panel), np.maximum(close, panel["$open"]))
    np.testing.assert_allclose(
        _factor_values("MIN($close, $open, $low)", panel),
        np.minimum(np.minimum(close, panel["$open"]), panel["$low"]),
    )
    np.testing.assert_allclose(
        _factor_values("MAX(MIN($return, 0.01), -0.01)", panel), panel["$return"].clip(-0.01, 0.01)
    )
    _assert_described("MAX(A, B)", "Element-wise maximum of A and B")
    _assert_described("MIN(A, B)", "Element-wise minimum of A and B")


def test_ts_argmax_counts_today_as_zero_and_highday_counts_it_as_one(panel):
    # The high (3) was three days before the last day; the last day is the low.
    stock = _one_stock([1, 3, 2, 2, 0.5])
    assert _factor_values("TS_ARGMAX($close, 5)", stock).iloc[-1] == 3
    assert _factor_values("HIGHDAY($close, 5)", stock).iloc[-1] == 4
    assert _factor_values("TS_ARGMIN($close, 5)", stock).iloc[-1] == 0
    assert _factor_values("LOWDAY($close, 5)", stock).iloc[-1] == 1

    argmax = _factor_values("TS_ARGMAX($close, 5)", panel)
    argmin = _factor_values("TS_ARGMIN($close, 5)", panel)
    pd.testing.assert_series_equal(_factor_values("HIGHDAY($close, 5)", panel), argmax + 1)
    pd.testing.assert_series_equal(_factor_values("LOWDAY($close, 5)", panel), argmin + 1)
    _assert_described("TS_ARGMAX(A, n)", "0 when today is the highest")
    _assert_described("TS_ARGMIN(A, n)", "0 when today is the lowest")
    _assert_described("HIGHDAY(A, n)", "1 when today is the highest")
    _assert_described("LOWDAY(A, n)", "1 when today is the lowest")


def test_sma_with_three_arguments_is_an_exponential_average_weighting_today_by_m_over_n(panel):
    by_stock = panel["$close"].groupby(level="instrument")
    np.testing.assert_allclose(
        _factor_values("SMA($close, 5, 2)", panel), by_stock.transform(lambda x: x.ewm(alpha=2 / 5).mean())
    )
    np.testing.assert_allclose(_factor_values("SMA($close, 5)", panel), _factor_values("TS_MEAN($close, 5)", panel))
    _assert_described("SMA(A, n, m)", "weight m/n on today", "SMA(A, n)")


def test_ema_weights_today_by_two_over_n_plus_one(panel):
    by_stock = panel["$close"].groupby(level="instrument")
    np.testing.assert_allclose(
        _factor_values("EMA($close, 5)", panel), by_stock.transform(lambda x: x.ewm(alpha=2 / 6).mean())
    )
    _assert_described("EMA(A, n)", "weight 2/(n+1) on today")


def test_wma_weights_the_value_k_days_ago_by_0_9_to_the_k(panel):
    closes = [10.0, 11.0, 12.0, 13.0, 14.0, 15.0]
    weights = 0.9 ** np.arange(5)  # today, 1 day ago, ..., 4 days ago
    expected = (weights * np.array(closes[::-1][:5])).sum() / weights.sum()
    assert _factor_values("WMA($close, 5)", _one_stock(closes)).iloc[-1] == pytest.approx(expected)
    _assert_described("WMA(A, n)", "0.9^k")


def test_filter_sets_a_to_zero_where_the_condition_fails(panel):
    up = panel["$close"] > panel["$open"]
    np.testing.assert_allclose(
        _factor_values("FILTER($close, $close > $open)", panel), panel["$close"].where(up, 0.0)
    )
    _assert_described("FILTER(A, C)", "0 where C is false")
    # Zeroing is not outlier handling.
    assert "FILTER() for outlier" not in _construction_prompt()


def test_sumac_is_the_rolling_sum(panel):
    pd.testing.assert_series_equal(
        _factor_values("SUMAC($close, 5)", panel), _factor_values("TS_SUM($close, 5)", panel)
    )
    _assert_described("SUMAC(A, n)", "same as TS_SUM")


def test_bollinger_bands_are_one_standard_deviation_from_the_middle(panel):
    middle = _factor_values("TS_MEAN($close, 5)", panel)
    std = _factor_values("TS_STD($close, 5)", panel)
    np.testing.assert_allclose(_factor_values("BB_UPPER($close, 5)", panel), middle + std)
    np.testing.assert_allclose(_factor_values("BB_LOWER($close, 5)", panel), middle - std)
    _assert_described("BB_UPPER(A, n)", "one standard deviation")
    _assert_described("BB_LOWER(A, n)", "one standard deviation")


def test_percentile_without_p_uses_the_values_up_to_today(panel):
    by_stock = panel["$close"].groupby(level="instrument")
    np.testing.assert_allclose(
        _factor_values("PERCENTILE($close, 0.5)", panel),
        by_stock.transform(lambda x: x.expanding().quantile(0.5)),
    )
    _assert_described("PERCENTILE(A, q, p)", "up to today")


def test_the_return_examples_in_the_construction_prompt_compute_returns(panel):
    text = _construction_prompt()
    price = re.search(r"Convert prices to returns, e\.g\. `([^`]+)`", text).group(1)
    volume = re.search(r"Transform volume into relative changes, e\.g\. `([^`]+)`", text).group(1)
    by_stock = panel.groupby(level="instrument")
    np.testing.assert_allclose(_factor_values(price, panel), panel["$return"])
    np.testing.assert_allclose(_factor_values(volume, panel), by_stock["$volume"].pct_change(fill_method=None))
