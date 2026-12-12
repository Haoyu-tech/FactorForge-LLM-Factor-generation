"""Split evaluation reuses what does not change between evaluations, with identical results.

* A factor's cached signal is reused when the store's data ends before the
  split's configured end (it used to be rebuilt on every evaluation).
* The universe fields and held returns of a split window are read from the
  store once per store build and window, not once per factor.
* The analytics normalize each input once; already-normalized inputs are not
  rebuilt, and the results are the same as through the rebuilding path.
"""
import json
import os
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quantaalpha.backtest import long_short_analytics as lsa
from quantaalpha.factors import split_evaluation
from quantaalpha.factors.signal_cache import cache_scope
from quantaalpha.market.profile import apply_market_eligibility
from quantaalpha.utils.cache_cleanup import cleanup_mining_artifacts


def _store(path: Path, built_at: str, universe_end: str | None = "2025-09-30") -> Path:
    (path / "calendars").mkdir(parents=True, exist_ok=True)
    (path / "calendars" / "day.txt").write_text("2025-12-30\n", encoding="utf-8")
    (path / "wrds_manifest.json").write_text(json.dumps({"built_at_utc": built_at}), encoding="utf-8")
    if universe_end:
        (path / "instruments").mkdir(exist_ok=True)
        (path / "instruments" / "crsp_all_p5.txt").write_text(
            f"P10001\t1987-02-02\t2017-08-03\nP10002\t1991-09-03\t{universe_end}\n", encoding="utf-8")
    return path


def _env(store: Path) -> dict:
    return {"MARKET_MODE": "us", "QLIB_MARKET": "crsp_all_p5", "QLIB_DATA_DIR": str(store),
            "TEST_START_DATE": "2015-01-01", "TEST_END_DATE": "2025-12-31"}


def _signal(end: str) -> pd.Series:
    dates = pd.bdate_range("2025-09-01", end)
    index = pd.MultiIndex.from_product([dates, ["P10001", "P10002"]], names=["datetime", "instrument"])
    return pd.Series(np.arange(len(index), dtype=float), index=index)


@pytest.mark.parametrize("universe_end, cache_end, rebuilt", [
    ("2025-09-30", "2025-09-30", False),  # the store stops early: the cache is complete
    ("2025-12-31", "2025-09-30", True),   # the store goes on: the cache is short
    (None, "2025-09-30", True),           # no universe file: the configured end applies
])
def test_cached_signal_is_complete_at_the_store_end(tmp_path, monkeypatch, universe_end, cache_end, rebuilt):
    store = _store(tmp_path / "wrds_crsp_all", "2026-12-08T07:03:58+00:00", universe_end)
    env = _env(store)
    expression = "RANK($close)"
    cached = _signal(cache_end)
    path = split_evaluation._stable_cache_path(expression, tmp_path, env)
    path.parent.mkdir(parents=True)
    cached.to_pickle(path)
    calls = []
    fresh = _signal("2025-12-31")
    monkeypatch.setattr(split_evaluation, "_calculate_signal_from_expression",
                        lambda factor, root, environment: calls.append(1) or fresh)

    got = split_evaluation._signal_from_factor({"factor_expression": expression}, tmp_path, env)

    assert bool(calls) is rebuilt
    pd.testing.assert_series_equal(got, fresh if rebuilt else cached, check_exact=True)


def _qlib_frame(start: str, end: str) -> pd.DataFrame:
    dates = pd.bdate_range(start, end)
    index = pd.MultiIndex.from_product([["P10001", "P10002"], dates], names=["instrument", "datetime"])
    rng = np.random.default_rng(0)
    return pd.DataFrame({"Ref($ret_total, -2)": rng.normal(size=len(index)),
                         "$gsector": 45.0}, index=index)


def test_split_inputs_are_read_from_the_store_once_per_window(tmp_path):
    store = _store(tmp_path / "wrds_crsp_all", "2026-12-08T07:03:58+00:00")
    env = _env(store)
    fields = ["Ref($ret_total, -2)", "$gsector"]
    reads = []

    def read(start, end):
        def load():
            reads.append((start, end))
            frame = _qlib_frame(start, end)
            return frame, frame[["Ref($ret_total, -2)"]]
        return load

    first = split_evaluation._split_inputs(read("2015-01-01", "2015-03-31"), tmp_path, env,
                                           fields, "2015-01-01", "2015-03-31")
    again = split_evaluation._split_inputs(read("2015-01-01", "2015-03-31"), tmp_path, env,
                                           fields, "2015-01-01", "2015-03-31")
    assert reads == [("2015-01-01", "2015-03-31")]
    for kept, read_back in zip(first, again):
        pd.testing.assert_frame_equal(kept, read_back, check_exact=True)

    split_evaluation._split_inputs(read("2011-01-01", "2011-03-31"), tmp_path, env,
                                   fields, "2011-01-01", "2011-03-31")
    assert len(reads) == 2  # another window is another entry

    path = split_evaluation._split_inputs_path(tmp_path, env, fields, "2015-01-01", "2015-03-31")
    assert path.parent.name == cache_scope(store, "crsp_all_p5")
    path.write_bytes(b"not a pickle")
    split_evaluation._split_inputs(read("2015-01-01", "2015-03-31"), tmp_path, env,
                                   fields, "2015-01-01", "2015-03-31")
    assert len(reads) == 3  # an unreadable entry is read from the store again
    assert pd.read_pickle(path)["frame"].shape == first[0].shape


def test_split_inputs_are_not_kept_when_the_store_read_fails(tmp_path):
    env = _env(_store(tmp_path / "wrds_crsp_all", "2026-12-08T07:03:58+00:00"))

    def fail():
        raise ValueError("no data")

    with pytest.raises(ValueError, match="no data"):
        split_evaluation._split_inputs(fail, tmp_path, env, ["$close"], "2015-01-01", "2015-03-31")
    assert not (tmp_path / split_evaluation.SPLIT_INPUTS_DIR).exists() or not any(
        (tmp_path / split_evaluation.SPLIT_INPUTS_DIR).rglob("*.pkl"))


def _analytics_inputs(seed=1, n_dates=70, n_names=40):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2020-01-01", periods=n_dates)
    names = [f"P{10000 + i}" for i in range(n_names)]
    # Qlib order: (instrument, datetime), with gaps, ties and infinities.
    index = pd.MultiIndex.from_product([names, dates], names=["instrument", "datetime"])
    signal = pd.Series(rng.integers(0, 15, len(index)).astype(float), index=index)
    signal[rng.random(len(index)) < .1] = np.nan
    signal.iloc[3] = np.inf
    realized = pd.Series(rng.normal(0, .02, len(index)), index=index)
    realized[rng.random(len(index)) < .05] = np.nan
    sector = np.repeat(rng.integers(1, 5, n_names) * 10.0, n_dates)
    classifications = pd.DataFrame({"gsector": sector, "ggroup": sector * 100 + np.tile([1.0, 2.0], len(index) // 2)},
                                   index=index)
    calendar = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2020-01-01", periods=n_dates + 5)]
    return signal, realized, classifications, calendar


def _same(a, b, path="$"):
    if isinstance(a, pd.Series):
        pd.testing.assert_series_equal(a, b, check_exact=True)
    elif isinstance(a, pd.DataFrame):
        pd.testing.assert_frame_equal(a, b, check_exact=True)
    elif isinstance(a, dict):
        assert a.keys() == b.keys(), path
        for key in a:
            _same(a[key], b[key], f"{path}.{key}")
    elif isinstance(a, (list, tuple)):
        assert len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b)):
            _same(x, y, f"{path}[{i}]")
    elif isinstance(a, float) and np.isnan(a):
        assert isinstance(b, float) and np.isnan(b), path
    else:
        assert a == b, path


@pytest.mark.parametrize("seed", [1, 2])
def test_normalizing_once_gives_the_rebuilding_results(monkeypatch, seed):
    signal, realized, classifications, calendar = _analytics_inputs(seed)
    kwargs = dict(frequencies=("day", "week", "month"), classification_levels=("gsector", "ggroup"),
                  primary_level="gsector", robustness_level="ggroup", min_positions=3,
                  label_horizon=2, calendar=calendar)
    fast = lsa.calculate_industry_aware_analytics(signal, realized, classifications, **kwargs)
    # The rebuilding path for every input, as before normalization was shared.
    monkeypatch.setattr(lsa, "_is_normalized", lambda index: False)
    slow = lsa.calculate_industry_aware_analytics(signal, realized, classifications, **kwargs)
    _same(fast, slow)


def test_only_a_normalized_index_skips_the_rebuild():
    index = pd.MultiIndex.from_product([pd.bdate_range("2020-01-01", periods=3), ["A", "B"]],
                                       names=["datetime", "instrument"])
    assert lsa._is_normalized(index)
    assert not lsa._is_normalized(index.swaplevel())
    assert not lsa._is_normalized(index[::-1])
    assert not lsa._is_normalized(index.append(index[:1]))  # duplicate row
    assert not lsa._is_normalized(index.set_levels([1, 2], level=1))  # names not strings
    assert not lsa._is_normalized(index.set_names(["date", "instrument"]))
    missing = pd.MultiIndex.from_arrays([[pd.Timestamp("2020-01-01"), pd.NaT], ["A", "B"]],
                                        names=["datetime", "instrument"])
    assert not lsa._is_normalized(missing)
    series = pd.Series([1.0] * len(index), index=index)
    copy = lsa._series(series, "signal")
    assert copy is not series and not np.shares_memory(copy.to_numpy(), series.to_numpy())


def test_us_eligibility_does_not_depend_on_the_frame():
    signal, _, classifications, _ = _analytics_inputs()
    env = {"MARKET_MODE": "us"}
    with_frame = apply_market_eligibility(signal, classifications, env)
    expected = lsa._series(signal, "signal")  # canonical order, names unchanged (already upper case)
    pd.testing.assert_series_equal(with_frame, expected, check_exact=True)


def _age(path: Path, hours: float = 48) -> None:
    old = time.time() - hours * 3600
    os.utime(path, (old, old))


def test_cleanup_drops_split_inputs_of_an_old_store_build(tmp_path):
    project = tmp_path / "project"
    factorlib = project / "data/factorlib"
    factorlib.mkdir(parents=True)
    sp500 = _store(tmp_path / "wrds_sp500", "2026-11-09T21:24:03+00:00")
    crsp = _store(tmp_path / "wrds_crsp_all", "2026-12-01T11:20:00+00:00")
    for market in ("sp500", "crsp_all_p5"):
        factorlib.joinpath(f"all_factors_library_{market}.json").write_text(json.dumps({
            "metadata": {"market_mode": "us", "market": market},
            "factors": {"1": {"factor_expression": "RANK($close)"}},
        }), encoding="utf-8")
    env = {"WRDS_QLIB_DATA_DIR": str(sp500), "WRDS_ALL_QLIB_DATA_DIR": str(crsp)}
    inputs = project / split_evaluation.SPLIT_INPUTS_DIR
    old_sp500 = inputs / cache_scope(sp500, "sp500")
    crsp_folder = inputs / cache_scope(crsp, "crsp_all_p5")
    for folder in (old_sp500, crsp_folder):
        folder.mkdir(parents=True)
        (folder / "window.pkl").write_bytes(b"x")
        _age(folder)

    _store(sp500, "2026-12-08T07:03:58+00:00")  # rebuilt: the old folder is stale
    current_sp500 = inputs / cache_scope(sp500, "sp500")
    current_sp500.mkdir()
    (current_sp500 / "window.pkl").write_bytes(b"x")
    _age(current_sp500)
    for path in crsp.rglob("*"):  # the CRSP volume is unmounted: keep its inputs
        if path.is_file():
            path.unlink()

    result = cleanup_mining_artifacts(project, orphan_factor_cache_hours=1, environment=env)
    assert not old_sp500.exists()
    assert current_sp500.exists()
    assert crsp_folder.exists()
    assert any(item["category"] == "orphan_split_inputs" for item in result["items"])
