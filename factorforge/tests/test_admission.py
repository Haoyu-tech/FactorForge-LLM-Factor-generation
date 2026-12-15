"""Admission test: monthly Rank IC, Newey-West t, Bonferroni bar, JKP benchmark."""
from fractions import Fraction
from statistics import NormalDist

import numpy as np
import pandas as pd
import pytest

from quantaalpha.backtest import admission, jkp_r2


def _index(months, stocks):
    eoms = pd.period_range("2000-01", periods=months, freq="M").to_timestamp(how="end").normalize()
    return pd.MultiIndex.from_product([eoms, range(1, stocks + 1)], names=["eom", "permno"])


def test_bar_is_three_until_bonferroni_exceeds_it():
    for n in (1, 5, 18):
        assert admission.bonferroni_bar(n) == 3.0
    for n in (19, 100, 300):
        expected = NormalDist().inv_cdf(1 - 0.05 / (2 * n))
        assert expected > 3.0
        assert admission.bonferroni_bar(n) == pytest.approx(expected, rel=1e-12)
    assert admission.bonferroni_bar(100) == pytest.approx(3.4808, abs=5e-5)
    assert admission.bonferroni_bar(300) == pytest.approx(3.7648, abs=5e-5)
    assert admission.bonferroni_bar(100, alpha=0.05, floor=4.0) == 4.0


def test_rank_ic_matches_hand_computed_spearman():
    # rho = 1 - 6 * sum(d^2) / (n (n^2 - 1)), n = 5 -> denominator 120
    rhos = [1 - Fraction(6 * 4, 120), 1 - Fraction(6 * 40, 120), 1 - Fraction(6 * 2, 120)]
    assert rhos == [Fraction(4, 5), Fraction(-1), Fraction(9, 10)]
    index = _index(3, 5)
    signal = pd.DataFrame({"f": [1., 2, 3, 4, 5] * 3}, index=index)
    returns = pd.Series([2., 1, 4, 3, 5,  5, 4, 3, 2, 1,  1, 2, 3, 5, 4], index=index)
    stats = admission.rank_ic_test(signal, returns, min_stocks=3)["f"]
    assert stats["months"] == 3
    assert stats["rank_ic_mean"] == pytest.approx(float(sum(rhos) / 3), rel=1e-12)
    assert stats["rank_ic_mean"] == pytest.approx(0.233333, abs=1e-6)
    series = np.array([float(r) for r in rhos])
    assert stats["nw_lags"] == jkp_r2.default_nw_lags(3)
    assert stats["t_stat"] == pytest.approx(jkp_r2.newey_west_t(series, stats["nw_lags"]), rel=1e-12)
    assert stats["ic_positive_share"] == pytest.approx(2 / 3)
    assert (stats["first_month"], stats["last_month"]) == ("2000-01", "2000-03")


def test_planted_signal_is_strong_and_noise_is_not():
    rng = np.random.default_rng(7)
    index = _index(120, 200)
    noise = pd.Series(rng.normal(size=len(index)), index=index)
    signal = pd.DataFrame({
        "planted": rng.normal(size=len(index)),
        "noise": rng.normal(size=len(index)),
    }, index=index)
    returns = 0.05 * signal["planted"] + noise
    stats = admission.rank_ic_test(signal, returns)
    assert stats["planted"]["t_stat"] > 3.0
    assert abs(stats["noise"]["t_stat"]) < 3.0
    assert stats["planted"]["average_stocks"] == 200


def test_thin_months_and_missing_values_are_skipped():
    index = _index(4, 40)
    rng = np.random.default_rng(1)
    values = rng.normal(size=len(index))
    signal = pd.DataFrame({"f": values}, index=index)
    months = index.get_level_values("eom")
    signal.loc[(months == months[0]) & (index.get_level_values("permno") > 20), "f"] = np.nan
    returns = pd.Series(rng.normal(size=len(index)), index=index)
    stats = admission.rank_ic_test(signal, returns, min_stocks=30)["f"]
    assert stats["months"] == 3 and stats["first_month"] == "2000-02"


def test_sample_window_stops_one_month_before_validation_end():
    env = {"TRAIN_START_DATE": "1987-01-01", "VALID_END_DATE": "2014-12-31"}
    first, last = admission.sample_window(env)
    assert (first, last) == (pd.Timestamp("1987-01-31"), pd.Timestamp("2014-11-30"))
    # A validation end inside a month: that month's return is not fully in the sample.
    _, last = admission.sample_window({**env, "VALID_END_DATE": "2014-12-15"})
    assert last == pd.Timestamp("2014-10-31")
    with pytest.raises(ValueError):
        admission.sample_window({"TRAIN_START_DATE": None, "VALID_END_DATE": "2014-12-31"})


def test_universe_uses_membership_on_the_last_trading_day(tmp_path):
    (tmp_path / "calendars").mkdir()
    (tmp_path / "instruments").mkdir()
    days = pd.bdate_range("2000-01-03", "2000-03-31")
    (tmp_path / "calendars" / "day.txt").write_text("\n".join(d.strftime("%Y-%m-%d") for d in days))
    (tmp_path / "instruments" / "mkt.txt").write_text(
        "P10001\t2000-01-03\t2000-03-31\n"
        "P10002\t2000-01-03\t2000-02-15\n"     # gone before February's last day
        "P10002\t2000-03-20\t2000-03-31\n"     # back in March
        "P10003\t2000-02-01\t2000-02-29\n"
    )
    universe = admission.universe_index(tmp_path, "mkt", pd.Timestamp("2000-01-31"), pd.Timestamp("2000-03-31"))
    members = {eom.strftime("%Y-%m"): sorted(p for e, p in universe if e == eom)
               for eom in universe.get_level_values(0).unique()}
    assert members == {"2000-01": [10001, 10002], "2000-02": [10001, 10003], "2000-03": [10001, 10002]}
    assert admission.universe_index(tmp_path, "missing", pd.Timestamp("2000-01-31"), pd.Timestamp("2000-03-31")) is None


def _sample(months=72, stocks=120, seed=3):
    rng = np.random.default_rng(seed)
    index = _index(months, stocks)
    jkp = pd.DataFrame({
        "char_a": rng.normal(size=len(index)),
        "char_b": rng.normal(size=len(index)),
        "char_c": rng.normal(size=len(index)),
    }, index=index)
    jkp["ret_exc_lead1m"] = 0.08 * jkp["char_a"] + rng.normal(size=len(index))
    eoms = index.get_level_values("eom")
    return admission.Sample(available=True, jkp=jkp, window=(eoms.min(), eoms.max()), source="synthetic")


def test_jkp_benchmark_runs_the_same_test_and_caches(tmp_path, monkeypatch):
    sample = _sample()
    cache = tmp_path / "bench.json"
    benchmark = admission.jkp_benchmark(sample, cache)
    direct = admission.rank_ic_test(sample.jkp[["char_a", "char_b", "char_c"]], sample.jkp["ret_exc_lead1m"])
    assert benchmark == {name: pytest.approx(stats["t_stat"]) for name, stats in direct.items()}
    assert benchmark["char_a"] > 3.0

    def fail(*args, **kwargs):
        raise AssertionError("benchmark was recomputed instead of read from its cache")

    monkeypatch.setattr(admission, "rank_ic_test", fail)
    assert admission.jkp_benchmark(sample, cache) == benchmark


def test_jkp_score_compares_absolute_t():
    benchmark = {"a": 4.0, "b": -3.5, "c": 1.0, "d": -0.5}
    score = admission.jkp_score(-3.2, 3.0, benchmark)
    assert score == {"jkp_percentile": 0.5, "jkp_clearing_bar": 2, "jkp_count": 4}
    assert admission.jkp_score(2.0, 3.0, {}) == {"jkp_percentile": None, "jkp_clearing_bar": None, "jkp_count": 0}


def _daily_panel(sample, column, name):
    """A daily panel whose month-end value is the given monthly column."""
    frame = sample.jkp[[column]].reset_index()
    frame["datetime"] = frame["eom"].map(lambda d: pd.bdate_range(end=d, periods=1)[0])
    frame["instrument"] = "P" + frame["permno"].astype(str)
    return frame.set_index(["datetime", "instrument"])[[column]].rename(columns={column: name})


def test_candidates_get_rank_ic_and_slope_with_jkp_controls():
    sample = _sample()
    panel = _daily_panel(sample, "char_a", "my_factor")
    result = admission.test_candidates(panel, sample)["my_factor"]
    direct = admission.rank_ic_test(sample.jkp[["char_a"]], sample.jkp["ret_exc_lead1m"])["char_a"]
    assert result["available"] is True
    assert result["t_stat"] == pytest.approx(direct["t_stat"], rel=1e-9)
    assert result["months"] == 72
    assert result["sample"] == ["2000-01", "2005-12"]

    # A factor unrelated to returns has no slope once the JKP controls are in;
    # one that carries return information the controls lack keeps its slope.
    rng = np.random.default_rng(11)
    extra = sample.jkp[[]].copy()
    extra["unrelated"] = rng.normal(size=len(extra))
    extra["informative"] = sample.jkp["ret_exc_lead1m"] - 0.08 * sample.jkp["char_a"] + rng.normal(size=len(extra))
    full = admission.Sample(available=True, jkp=sample.jkp.join(extra), window=sample.window)
    panel = pd.concat([_daily_panel(full, "unrelated", "unrelated"),
                       _daily_panel(full, "informative", "informative")], axis=1)
    scored = admission.test_candidates(panel, sample)
    assert abs(scored["unrelated"]["slope_with_jkp_t"]) < 3.0
    assert scored["informative"]["slope_with_jkp_t"] > 3.0


def test_short_sample_is_unavailable():
    sample = _sample(months=24)
    panel = _daily_panel(sample, "char_a", "short")
    result = admission.test_candidates(panel, sample)["short"]
    assert result["available"] is False and "24" in result["reason"]


def test_load_sample_reports_why_it_is_unavailable(tmp_path):
    env = {"MARKET_MODE": "cn", "TRAIN_START_DATE": "2010-01-01", "VALID_END_DATE": "2020-12-31"}
    sample = admission.load_sample(env, tmp_path)
    assert sample.available is False and "US" in sample.reason
    env = {"MARKET_MODE": "us", "QLIB_MARKET": "sp500", "TRAIN_START_DATE": "1987-01-01",
           "VALID_END_DATE": "2014-12-31", "KELLY_SOURCE_PATH": str(tmp_path / "nope.parquet")}
    sample = admission.load_sample(env, tmp_path)
    assert sample.available is False and "not found" in sample.reason


def test_decision_needs_both_the_bar_and_the_slope_with_jkp_controls():
    assert admission.decide(3.5, 1.2, n=10)["admitted"] is True
    weak_slope = admission.decide(3.5, 0.6, n=10)
    assert weak_slope["admitted"] is False and weak_slope["clears_bar"] is True
    assert weak_slope["clears_jkp_slope"] is False and weak_slope["near_pass"] is True
    assert weak_slope["jkp_slope_bar"] == 1.0
    # The slope must point the same way as the Rank IC.
    assert admission.decide(-3.5, -1.2, n=10)["admitted"] is True
    assert admission.decide(-3.5, 1.2, n=10)["admitted"] is False
    assert admission.decide(3.5, -4.0, n=10)["admitted"] is False
    # Exactly on either threshold passes.
    assert admission.decide(3.0, 1.0, n=18)["admitted"] is True
    # A slope that could not be estimated fails; switching the condition off ignores it.
    assert admission.decide(3.5, None, n=10)["admitted"] is False
    off = admission.decide(3.5, None, n=10, jkp_slope_t=0)
    assert off["admitted"] is True and off["jkp_slope_bar"] is None
    # Below the bar: near-pass from 2.5, nothing under it.
    low = admission.decide(2.6, 5.0, n=10)
    assert (low["admitted"], low["clears_bar"], low["near_pass"]) == (False, False, True)
    assert admission.decide(2.4, 5.0, n=10)["near_pass"] is False
    assert admission.decide(3.2, 5.0, n=100)["bar"] == admission.bonferroni_bar(100)
