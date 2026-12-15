"""A factor's cached values are tied to the data store, universe and store build."""
import json
import os
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quantaalpha.factors import correlation, split_evaluation
from quantaalpha.factors.signal_cache import (
    cache_scope, h5_is_current, library_store_env, scope_from_env, scope_market,
    signal_cache_path, store_and_market,
)


def _store(path: Path, built_at: str) -> Path:
    (path / "calendars").mkdir(parents=True, exist_ok=True)
    (path / "calendars" / "day.txt").write_text("2025-12-31\n", encoding="utf-8")
    (path / "wrds_manifest.json").write_text(json.dumps({"built_at_utc": built_at}), encoding="utf-8")
    return path


def _signal(instruments, end="2025-12-31"):
    dates = pd.bdate_range("2025-12-01", end)
    index = pd.MultiIndex.from_product([dates, instruments], names=["datetime", "instrument"])
    return pd.Series(np.arange(len(index), dtype=float), index=index)


@pytest.fixture
def stores(tmp_path):
    sp500 = _store(tmp_path / "wrds_sp500", "2026-11-09T21:24:03+00:00")
    crsp = _store(tmp_path / "wrds_crsp_all", "2026-12-08T07:03:58+00:00")
    env = {"WRDS_QLIB_DATA_DIR": str(sp500), "WRDS_ALL_QLIB_DATA_DIR": str(crsp)}
    return sp500, crsp, env


def test_scope_separates_markets_stores_and_builds(stores):
    sp500, crsp, _ = stores
    a = cache_scope(sp500, "sp500")
    assert a == cache_scope(sp500, "sp500")
    assert scope_market(a) == "sp500"
    assert a != cache_scope(crsp, "sp500")
    assert cache_scope(crsp, "crsp_all_p5") != cache_scope(crsp, "crsp_all")
    _store(sp500, "2026-12-09T00:00:00+00:00")  # rebuilt
    assert cache_scope(sp500, "sp500") != a
    with pytest.raises(ValueError):
        cache_scope("", "sp500")


def test_library_env_points_each_market_at_its_store(stores, tmp_path):
    sp500, crsp, env = stores
    lib = tmp_path / "all_factors_library_x.json"
    crsp_env = library_store_env(lib, {"metadata": {"market_mode": "us", "market": "crsp_all_p5"}}, env, tmp_path)
    assert store_and_market(crsp_env) == (str(crsp), "crsp_all_p5")
    legacy_env = library_store_env(lib, {}, env, tmp_path)  # no metadata: S&P 500
    assert store_and_market(legacy_env) == (str(sp500), "sp500")


def test_crsp_evaluation_never_reads_an_sp500_cache(stores, tmp_path, monkeypatch):
    sp500, crsp, env = stores
    expression = "RANK($close)"
    sp_env = {**env, "MARKET_MODE": "us", "QLIB_MARKET": "sp500", "QLIB_DATA_DIR": str(sp500),
              "TEST_END_DATE": "2025-12-31"}
    crsp_env = {**sp_env, "QLIB_MARKET": "crsp_all_p5", "QLIB_DATA_DIR": str(crsp)}
    sp_values = _signal(["p14593", "p10107"])
    path = signal_cache_path(tmp_path / "data/results/factor_cache", scope_from_env(sp_env, tmp_path), expression)
    path.parent.mkdir(parents=True)
    sp_values.to_pickle(path)

    recomputed = _signal(["p14593", "p10107", "p99999"])
    calls = []
    monkeypatch.setattr(split_evaluation, "_calculate_signal_from_expression",
                        lambda factor, root, env: calls.append(env["QLIB_MARKET"]) or recomputed)
    factor = {"factor_expression": expression}

    got = split_evaluation._signal_from_factor(factor, tmp_path, crsp_env)
    assert calls == ["crsp_all_p5"]
    assert got.index.get_level_values("instrument").nunique() == 3

    got = split_evaluation._signal_from_factor(factor, tmp_path, sp_env)
    assert calls == ["crsp_all_p5"]  # served from the S&P 500 cache
    assert got.index.get_level_values("instrument").nunique() == 2


def test_mining_values_from_before_a_rebuild_are_ignored(stores, tmp_path):
    sp500, _, _ = stores
    h5 = tmp_path / "result.h5"
    h5.write_bytes(b"x")
    assert h5_is_current(h5, sp500)
    old = time.time() - 365 * 86400
    os.utime(h5, (old, old))
    assert not h5_is_current(h5, sp500)
    assert not h5_is_current(h5, None)
    assert not h5_is_current(tmp_path / "missing.h5", sp500)


def test_correlation_reads_only_the_record_scoped_cache(stores, tmp_path):
    sp500, _, _ = stores
    cached = tmp_path / "scoped.pkl"
    _signal(["p1"]).to_pickle(cached)
    assert correlation._signal_source({"signal_cache_path": str(cached)}) == cached
    old_h5 = tmp_path / "result.h5"
    old_h5.write_bytes(b"x")
    old = time.time() - 365 * 86400
    os.utime(old_h5, (old, old))
    record = {"cache_location": {"result_h5_path": str(old_h5)}, "store_dir": str(sp500)}
    assert correlation._signal_source(record) is None


def test_backtest_cache_key_changes_when_the_store_is_rebuilt(stores, monkeypatch):
    from quantaalpha.backtest.custom_factor_calculator import CustomFactorCalculator

    sp500, _, _ = stores
    monkeypatch.setenv("QLIB_DATA_DIR", str(sp500))
    calc = CustomFactorCalculator(auto_extract_cache=False, config={"data": {"market": "sp500"}})
    before = calc._get_cache_key("RANK($close)")
    assert before == calc._get_cache_key("RANK($close)")
    _store(sp500, "2026-12-09T00:00:00+00:00")
    assert calc._get_cache_key("RANK($close)") != before
