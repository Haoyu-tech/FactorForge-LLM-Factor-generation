"""Cross-sectional R^2 of a signal alone and on top of JKP characteristics."""
from fractions import Fraction

import numpy as np
import pandas as pd
import pytest

from quantaalpha.backtest import jkp_r2


def test_ols_matches_closed_forms():
    rng = np.random.default_rng(0)
    n = 200
    f = rng.normal(size=n)
    y = 0.3 * f + rng.normal(size=n)
    r2, adj, coef = jkp_r2._ols(y, f[:, None])
    assert r2 == pytest.approx(np.corrcoef(f, y)[0, 1] ** 2, rel=1e-12)
    assert adj == pytest.approx(1 - (1 - r2) * (n - 1) / (n - 2), rel=1e-12)
    assert coef[1] == pytest.approx(np.cov(f, y)[0, 1] / np.var(f, ddof=1), rel=1e-10)

    x = rng.normal(size=(n, 5))
    y = x @ np.array([.2, -.1, 0, .4, .05]) + rng.normal(size=n)
    r2, _, coef = jkp_r2._ols(y, np.column_stack([x, np.zeros(n)]))  # constant column dropped
    design = np.column_stack([np.ones(n), x])
    beta = np.linalg.solve(design.T @ design, design.T @ y)
    np.testing.assert_allclose(coef, beta, rtol=1e-10)
    resid = y - design @ beta
    assert r2 == pytest.approx(1 - resid @ resid / ((y - y.mean()) @ (y - y.mean())), rel=1e-12)


def test_adjusted_r2_exact_example():
    # n = 10, k = 2, R^2 = 0.4  ->  1 - 0.6 * 9 / 7 = 0.228571...
    exact = 1 - (1 - Fraction(2, 5)) * Fraction(9, 7)
    assert exact == Fraction(8, 35)
    y = np.array([1., 2, 3, 4, 5, 6, 7, 8, 9, 10])
    # Any data with R^2 = 0.4 gives the same adjustment; check the formula path.
    n, k, r2 = 10, 2, 0.4
    assert 1 - (1 - r2) * (n - 1) / (n - k - 1) == pytest.approx(float(exact), abs=1e-15)
    assert len(y) == n


def test_newey_west_t_exact_example():
    x = [Fraction(v) for v in (1, 3, 2, 5, 4)]
    t = len(x)
    mean = sum(x) / t                        # 3
    e = [v - mean for v in x]                # -2, 0, -1, 2, 1
    gamma0 = sum(v * v for v in e) / t       # 10/5 = 2
    gamma1 = sum(e[i] * e[i - 1] for i in range(1, t)) / t  # (0 + 0 - 2 + 2)/5 = 0
    gamma2 = sum(e[i] * e[i - 2] for i in range(2, t)) / t  # (2 + 0 - 1)/5 = 1/5
    lags = 2
    variance = gamma0 + 2 * (1 - Fraction(1, 3)) * gamma1 + 2 * (1 - Fraction(2, 3)) * gamma2
    assert variance == Fraction(32, 15)
    expected = float(mean) / (float(variance) / t) ** 0.5   # 3 / sqrt(32/75) = 4.592793...
    assert jkp_r2.newey_west_t(np.array([1., 3, 2, 5, 4]), lags) == pytest.approx(expected, rel=1e-12)
    assert expected == pytest.approx(4.592793, abs=1e-6)


def test_month_end_snapshot_uses_last_trading_day():
    dates = pd.to_datetime(["2015-01-29", "2015-01-30", "2015-02-26", "2015-02-27"])
    index = pd.MultiIndex.from_product([dates, ["P10001", "P20002"]], names=["datetime", "instrument"])
    panel = pd.DataFrame({"f": np.arange(8, dtype=float)}, index=index)
    snap = jkp_r2.month_end_snapshot(panel, "2015-01-01", "2015-12-31")
    assert list(snap.index) == [
        (pd.Timestamp("2015-01-31"), 10001), (pd.Timestamp("2015-01-31"), 20002),
        (pd.Timestamp("2015-02-28"), 10001), (pd.Timestamp("2015-02-28"), 20002),
    ]
    assert snap["f"].tolist() == [2.0, 3.0, 6.0, 7.0]
    # (instrument, datetime) order works too
    swapped = jkp_r2.month_end_snapshot(panel.swaplevel(), "2015-01-01", "2015-12-31")
    pd.testing.assert_frame_equal(swapped, snap)


def _synthetic(months=24, n=400, k=12, seed=1):
    rng = np.random.default_rng(seed)
    eoms = pd.date_range("2015-01-31", periods=months, freq="ME")
    rows, sig = [], []
    for eom in eoms:
        z = rng.normal(size=(n, k))
        informative = rng.normal(size=n)               # carries return information
        redundant = z[:, 0] + 0.05 * rng.normal(size=n)  # a copy of a JKP characteristic
        y = 0.02 * z[:, 0] + 0.02 * informative + 0.05 * rng.normal(size=n)
        # Missing characteristics, except c0: a missing c0 would let the
        # "redundant" copy add real information for those stocks.
        z[:, 1:][rng.random((n, k - 1)) < 0.1] = np.nan
        frame = pd.DataFrame(z, columns=[f"c{j}" for j in range(k)])
        frame["ret_exc_lead1m"] = y
        frame["eom"], frame["permno"] = eom, np.arange(n) + 10000
        rows.append(frame)
        sig.append(pd.DataFrame({"eom": eom, "permno": np.arange(n) + 10000,
                                 "informative": informative, "redundant": redundant}))
    jkp = pd.concat(rows).set_index(["eom", "permno"])
    signals = pd.concat(sig).set_index(["eom", "permno"])
    return signals, jkp


def test_incremental_r2_separates_new_and_redundant_signals():
    signals, jkp = _synthetic()
    out = jkp_r2.cross_sectional_r2(signals, jkp)
    new, dup = out["informative"], out["redundant"]
    assert new["months"] == dup["months"] == 24
    assert new["adj_r2_combined"] > new["adj_r2_jkp"]
    assert new["delta_adj_r2"] > 0.05 and new["delta_adj_r2_t"] > 5
    assert new["slope_with_jkp_t"] > 5
    # The redundant signal explains returns alone but adds ~nothing to JKP.
    assert dup["adj_r2_signal"] > 0.05
    assert abs(dup["delta_adj_r2"]) < 0.01
    # Same sample for both signals -> identical JKP-only R^2.
    assert new["adj_r2_jkp"] == pytest.approx(dup["adj_r2_jkp"])


def test_universe_and_missing_signal_shrink_the_sample():
    signals, jkp = _synthetic(months=3)
    signals.loc[signals.index.get_level_values("permno") < 10100, "informative"] = np.nan
    universe = signals.index[signals.index.get_level_values("permno") < 10350]
    out = jkp_r2.cross_sectional_r2(signals, jkp, universe=universe)
    assert out["informative"]["average_stocks"] == 250
    assert out["redundant"]["average_stocks"] == 350


def test_too_few_stocks_reports_zero_months():
    signals, jkp = _synthetic(months=2, n=40)
    out = jkp_r2.cross_sectional_r2(signals, jkp)
    assert out["informative"] == {"months": 0}
