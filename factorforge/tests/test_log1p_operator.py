"""LOG1P is ln(1 + x); LOG stays the natural logarithm ln(x)."""

import numpy as np
import pandas as pd
import pytest

import quantaalpha.factors.coder.function_lib as function_lib
from quantaalpha.factors.coder.expr_parser import (
    bind_factor_columns,
    parse_expression,
    parse_symbol,
    validate_factor_symbols,
)
from quantaalpha.factors.signal_cache import formula_revision


def _evaluate(expression: str, df: pd.DataFrame) -> pd.Series:
    """Evaluate an expression the way generated factor.py files do."""
    validate_factor_symbols(expression, df.columns)
    parsed = parse_expression(parse_symbol(expression, df.columns))
    parsed = bind_factor_columns(parsed, df.columns)
    namespace = {name: getattr(function_lib, name) for name in dir(function_lib) if not name.startswith("_")}
    namespace.update({"df": df, "np": np, "pd": pd})
    return eval(parsed, namespace)


def test_log1p_is_log_of_one_plus_x():
    values = pd.Series([-0.5, 0.0, 0.25, np.nan], name="daily_return")
    expected = np.log1p(values)
    pd.testing.assert_series_equal(function_lib.LOG1P(values), expected)
    pd.testing.assert_frame_equal(function_lib.LOG1P(values.to_frame()), expected.to_frame())
    assert function_lib.LOG1P(0.25) == pytest.approx(np.log1p(0.25))
    assert function_lib.LOG1P(0) == 0.0


def test_log1p_and_log_differ_inside_an_expression():
    index = pd.MultiIndex.from_product(
        [pd.to_datetime(["2014-12-30", "2014-12-31"]), ["A", "B"]],
        names=["datetime", "instrument"],
    )
    df = pd.DataFrame({"$return": [-0.5, 0.25, 0.1, -0.2]}, index=index)
    log1p = _evaluate("LOG1P($return)", df)
    np.testing.assert_allclose(log1p.to_numpy(), np.log1p(df["$return"]).to_numpy())
    # A negative return gives a negative log return, unlike LOG's domain.
    assert (log1p[df["$return"] < 0] < 0).all()


def test_log1p_does_not_trigger_the_log_cache_revision():
    # LOG1P($return) carries the $return revision, never the LOG one.
    assert "log-natural-v1" not in formula_revision("LOG1P($return)")
    assert formula_revision("LOG1P($close)") == ""
    assert formula_revision("LOG($close)") != ""
