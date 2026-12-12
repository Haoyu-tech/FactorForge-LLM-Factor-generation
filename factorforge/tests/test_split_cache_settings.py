"""Cached split metrics are reused only when every input that shaped them is unchanged."""

import json
import os

import pytest

from quantaalpha.factors import held_out_results, split_evaluation
from quantaalpha.factors.signal_cache import formula_revision
from quantaalpha.factors.split_evaluation import evaluate_factor_split, split_settings, split_settings_key

EXPRESSION = "RANK($close)"


class Recomputed(Exception):
    """Raised by the fake qlib once evaluation goes past the cache check."""


class FakeD:
    def instruments(self, *_args, **_kwargs):
        raise Recomputed


def _store(tmp_path, built_at="2026-12-01T00:00:00Z"):
    store = tmp_path / "store"
    (store / "calendars").mkdir(parents=True, exist_ok=True)
    (store / "calendars" / "day.txt").write_text("2015-01-02\n")
    (store / "wrds_manifest.json").write_text(json.dumps({"built_at_utc": built_at}))
    return store


def _env(store, **overrides):
    env = {
        "MARKET_MODE": "us",
        "QLIB_MARKET": "crsp_all_p5",
        "QLIB_DATA_DIR": str(store),
        "TEST_START_DATE": "2015-01-01",
        "TEST_END_DATE": "2025-12-31",
        "LONG_SHORT_TRANSACTION_COST": "0.0005",
        "WRDS_ROOT": "",
    }
    env.update(overrides)
    return env


BENCHMARK = [{"date": "2015-01-02", "value": 0.0}]


def _library(tmp_path, cached_result, benchmark_scope=None):
    path = tmp_path / "all_factors_library_test.json"
    benchmark = {"startDate": "2015-01-01", "endDate": "2025-12-31",
                 "label": "S&P 500", "curve": BENCHMARK}
    if benchmark_scope:
        benchmark["scope"] = benchmark_scope
    payload = {
        "metadata": {"benchmark_curves": {"test": benchmark}},
        "factors": {"f1": {"factor_expression": EXPRESSION, "split_results": {}}},
    }
    path.write_text(json.dumps(payload))
    if cached_result:
        # A test result is kept in the held-out store, never in the library.
        held_out_results.write(tmp_path, path, "f1", cached_result)
    return path


def _cached(env, tmp_path, **changes):
    result = {
        "split": "test", "startDate": "2015-01-01", "endDate": "2025-12-31",
        "metrics": {"day.long_short.sharpe_ratio": 1.0},
        "formulaRevision": formula_revision(EXPRESSION),
        # Evaluation reads the process environment under the given settings.
        "settingsKey": split_settings_key({**os.environ, **env}, tmp_path),
        # A current result carries cost-sensitivity curves; one without them is recomputed.
        "costSensitivity": {},
    }
    result.update(changes)
    return result


SETTING_KEYS = (
    "LONG_SHORT_QUANTILE", "LONG_SHORT_MIN_POSITIONS", "LONG_SHORT_TRANSACTION_COST",
    "LONG_SHORT_BORROW_RATE", "MINING_EVALUATION_FREQUENCIES", "CRYPTO_MIN_LISTING_DAYS",
    "CN_EXCLUDE_ST", "CN_EXCLUDE_NEW_STOCKS", "CN_NEW_STOCK_MIN_TRADING_DAYS",
    "CN_EXCLUDE_CHINEXT", "CN_EXCLUDE_STAR", "CN_EXCLUDE_BSE",
)


@pytest.fixture(autouse=True)
def fake_qlib(monkeypatch):
    import qlib
    import qlib.data

    monkeypatch.setattr(qlib, "init", lambda **_kwargs: None)
    monkeypatch.setattr(qlib.data, "D", FakeD())
    # Other tests can leave these in the process environment, which
    # evaluation reads under the given settings; start from the defaults.
    for key in SETTING_KEYS:
        monkeypatch.delenv(key, raising=False)


def _evaluate(library, env, tmp_path):
    return evaluate_factor_split(library, "f1", "test", tmp_path, environment=env)


def test_unchanged_settings_reuse_the_cached_metrics(tmp_path):
    env = _env(_store(tmp_path))
    scope = split_settings({**os.environ, **env}, tmp_path)["scope"]
    library = _library(tmp_path, _cached(env, tmp_path), benchmark_scope=scope)
    result = _evaluate(library, env, tmp_path)
    assert result["metrics"] == {"day.long_short.sharpe_ratio": 1.0}
    assert result["benchmarkCurve"] == BENCHMARK


def test_a_benchmark_from_an_unknown_store_build_is_refreshed(tmp_path):
    env = _env(_store(tmp_path))
    library = _library(tmp_path, _cached(env, tmp_path))  # record has no scope
    result = _evaluate(library, env, tmp_path)
    assert result["metrics"] == {"day.long_short.sharpe_ratio": 1.0}
    assert result["benchmarkCurve"] != BENCHMARK  # re-read from the (fake) store
    saved = json.loads(library.read_text())["metadata"]["benchmark_curves"]["test"]
    assert saved["scope"] == split_settings({**os.environ, **env}, tmp_path)["scope"]


@pytest.mark.parametrize("key, value", [
    ("LONG_SHORT_TRANSACTION_COST", "0.002"),
    ("LONG_SHORT_QUANTILE", "0.2"),
    ("LONG_SHORT_MIN_POSITIONS", "50"),
    ("LONG_SHORT_BORROW_RATE", "0.01"),
    ("MINING_EVALUATION_FREQUENCIES", "month"),
    ("QLIB_MARKET", "crsp_top3000"),
])
def test_a_changed_setting_recomputes(tmp_path, key, value):
    env = _env(_store(tmp_path))
    library = _library(tmp_path, _cached(env, tmp_path))
    with pytest.raises(Recomputed):
        _evaluate(library, {**env, key: value}, tmp_path)


def test_a_rebuilt_store_recomputes(tmp_path):
    env = _env(_store(tmp_path))
    library = _library(tmp_path, _cached(env, tmp_path))
    _store(tmp_path, built_at="2026-12-09T00:00:00Z")
    with pytest.raises(Recomputed):
        _evaluate(library, env, tmp_path)


def test_a_result_saved_before_settings_keys_recomputes(tmp_path):
    env = _env(_store(tmp_path))
    legacy = _cached(env, tmp_path)
    legacy.pop("settingsKey")
    library = _library(tmp_path, legacy)
    with pytest.raises(Recomputed):
        _evaluate(library, env, tmp_path)


def test_settings_key_ignores_dates_and_unrelated_keys(tmp_path):
    env = _env(_store(tmp_path))
    same = {**env, "TEST_START_DATE": "2016-01-01", "OPENAI_API_KEY": "x"}
    assert split_settings_key(env, tmp_path) == split_settings_key(same, tmp_path)


def test_settings_key_matches_default_and_explicit_values(tmp_path):
    env = _env(_store(tmp_path))
    explicit = {**env, "LONG_SHORT_QUANTILE": "0.10", "LONG_SHORT_BORROW_RATE": "0"}
    assert split_settings_key(env, tmp_path) == split_settings_key(explicit, tmp_path)


def test_settings_key_tracks_china_filters(tmp_path):
    env = _env(_store(tmp_path), MARKET_MODE="cn", QLIB_MARKET="csi300")
    changed = {**env, "CN_EXCLUDE_ST": "false"}
    assert split_settings_key(env, tmp_path) != split_settings_key(changed, tmp_path)


def test_evaluation_version_is_part_of_the_key(tmp_path, monkeypatch):
    env = _env(_store(tmp_path))
    before = split_settings_key(env, tmp_path)
    monkeypatch.setattr(split_evaluation, "SPLIT_EVALUATION_VERSION", "next")
    assert split_settings_key(env, tmp_path) != before


def test_a_result_saved_before_cost_curves_is_recomputed(tmp_path):
    env = _env(_store(tmp_path))
    cached = _cached(env, tmp_path)
    cached.pop("costSensitivity")
    library = _library(tmp_path, cached)
    with pytest.raises(Recomputed):
        _evaluate(library, env, tmp_path)
