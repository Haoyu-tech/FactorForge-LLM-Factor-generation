"""Regression coverage for the natural logarithm and its cached signals."""

import hashlib

import numpy as np
import pandas as pd
import pytest

from quantaalpha.factors.coder.function_lib import LOG
from quantaalpha.factors.signal_cache import expression_key, formula_revision, h5_is_current
from quantaalpha.factors.split_evaluation import _signal_from_factor


def test_log_is_natural_log_for_prices_and_scalars():
    series = pd.Series([0.8, 1.0, 1.25, np.nan], name="price_ratio")
    expected = np.log(series)
    pd.testing.assert_series_equal(LOG(series), expected)
    pd.testing.assert_frame_equal(LOG(series.to_frame()), expected.to_frame())
    np.testing.assert_allclose(LOG(series.to_numpy())[0], expected, equal_nan=True)
    assert LOG(0.8) == pytest.approx(expected.iloc[0])
    assert LOG(1) == 0.0


def test_only_log_expressions_get_a_new_cache_key():
    affected = "DELAY(LOG ($close), 21)"
    unaffected = "DELAY($close, 21)"
    assert expression_key(affected) != hashlib.md5(affected.encode()).hexdigest()
    assert expression_key(unaffected) == hashlib.md5(unaffected.encode()).hexdigest()


def test_legacy_log_signal_is_recomputed(tmp_path, monkeypatch):
    store = tmp_path / "store"
    calendar = store / "calendars" / "day.txt"
    calendar.parent.mkdir(parents=True)
    calendar.touch()
    h5_path = tmp_path / "result.h5"
    h5_path.touch()
    expression = "LOG($close)"
    revision = formula_revision(expression)
    assert h5_is_current(h5_path, store)
    assert not h5_is_current(h5_path, store, expression=expression)
    assert h5_is_current(h5_path, store, expression=expression, cached_revision=revision)

    factor = {"factor_expression": expression, "cache_location": {"result_h5_path": str(h5_path)}}
    expected = pd.Series([np.log(0.8)])
    monkeypatch.setattr(
        "quantaalpha.factors.split_evaluation._calculate_signal_from_expression",
        lambda *_: expected,
    )

    result = _signal_from_factor(factor, tmp_path, {"QLIB_DATA_DIR": str(store), "MARKET_MODE": "us"})
    assert result is expected
