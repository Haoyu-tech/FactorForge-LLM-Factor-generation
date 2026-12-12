"""Net returns at other cost levels are recomputed exactly from gross returns and turnover.

Turnover does not depend on the cost charged (weights drift with gross
returns), so the net return at cost c is gross - turnover * c - borrow on
every day, and the cost-sensitivity curves need no second backtest.
"""
import numpy as np
import pandas as pd
import pytest

from quantaalpha.backtest import long_short_analytics as lsa


def _panel(seed=11, n_dates=160, n_names=80):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2013-01-02", periods=n_dates)
    names = [f"s{i:03d}" for i in range(n_names)]
    index = pd.MultiIndex.from_product([dates, names], names=["datetime", "instrument"])
    # A persistent signal with a small edge, so the portfolio is profitable before costs.
    base = rng.normal(size=n_names)
    score = pd.Series(np.tile(base, n_dates) + rng.normal(0, 0.6, len(index)), index=index)
    ret = pd.Series(0.0004 * np.tile(base, n_dates) + rng.normal(0, 0.015, len(index)), index=index)
    return score, ret


def _analytics(transaction_cost=0.0005, frequencies=("day", "month"), **kwargs):
    score, ret = _panel()
    return lsa.calculate_multi_frequency_analytics(
        score, ret, frequencies=frequencies, transaction_cost=transaction_cost, **kwargs
    )


def test_portfolio_legs_carry_cost_sensitivity_and_deciles_do_not():
    output = _analytics()
    for payload in output.values():
        for leg in ("long", "short", "long_short"):
            sensitivity = payload["portfolio_analytics"][leg]["cost_sensitivity"]
            assert [level["bps"] for level in sensitivity["levels"]] == list(lsa.COST_SENSITIVITY_BPS)
        for decile in payload["decile_analytics"].values():
            assert "cost_sensitivity" not in decile


@pytest.mark.parametrize("cost", [0.0003, 0.0005, 0.001])
def test_the_configured_cost_level_reproduces_the_backtest(cost):
    output = _analytics(transaction_cost=cost, short_borrow_rate=0.02)
    bps = round(cost * 1e4)
    for payload in output.values():
        for leg in ("long", "short", "long_short"):
            summary = payload["portfolio_analytics"][leg]
            level = next(item for item in summary["cost_sensitivity"]["levels"] if item["bps"] == bps)
            np.testing.assert_allclose(level["annualized_net_return"], summary["annualized_net_return"], rtol=1e-12)
            np.testing.assert_allclose(level["sharpe_ratio"], summary["sharpe_ratio"], rtol=1e-12)
            np.testing.assert_allclose(level["max_drawdown"], summary["max_drawdown"], rtol=1e-12, atol=1e-15)
            assert [p["date"] for p in level["curve"]] == [p["date"] for p in summary["curve"]]
            np.testing.assert_allclose([p["value"] for p in level["curve"]],
                                       [p["value"] for p in summary["curve"]], rtol=1e-12, atol=1e-15)


def test_higher_costs_never_raise_the_return():
    output = _analytics()
    for payload in output.values():
        for leg in ("long", "short", "long_short"):
            levels = payload["portfolio_analytics"][leg]["cost_sensitivity"]["levels"]
            returns = [level["annualized_net_return"] for level in levels]
            assert returns == sorted(returns, reverse=True)
            finals = [level["total_net_return"] for level in levels]
            assert finals == sorted(finals, reverse=True)


def test_break_even_cost_leaves_zero_total_return():
    rows = [
        {"date": pd.Timestamp("2020-01-01") + pd.Timedelta(days=i), "gross_return": g,
         "net_return": g - t * 0.0005, "turnover": t, "transaction_cost": t * 0.0005,
         "borrow_cost": 0.0, "positions": 10, "is_rebalance": t > 0}
        for i, (g, t) in enumerate([(0.01, 1.0), (0.002, 0.0), (-0.004, 0.5), (0.006, 0.0)] * 30)
    ]
    sensitivity = lsa.cost_sensitivity(rows, 252.0)
    breakeven = sensitivity["break_even_bps"]
    assert breakeven is not None and breakeven > 0
    gross = np.array([row["gross_return"] for row in rows])
    turnover = np.array([row["turnover"] for row in rows])
    wealth = np.prod(1 + gross - turnover * breakeven / 1e4)
    assert wealth == pytest.approx(1.0, abs=1e-9)
    # Annual drag of 10 bp: annualized turnover x 0.001.
    assert sensitivity["annual_drag_per_10bps"] == pytest.approx(turnover.mean() * 252.0 * 0.001)


def test_no_break_even_when_the_portfolio_loses_before_costs():
    rows = [
        {"date": pd.Timestamp("2020-01-01") + pd.Timedelta(days=i), "gross_return": -0.001,
         "net_return": -0.001, "turnover": 0.2, "transaction_cost": 0.0, "borrow_cost": 0.0,
         "positions": 10, "is_rebalance": True}
        for i in range(40)
    ]
    assert lsa.cost_sensitivity(rows, 252.0)["break_even_bps"] is None


def test_compact_form_keeps_every_level_and_the_last_point():
    output = _analytics()
    compact = lsa.compact_cost_sensitivity(output, max_points=25, base_cost=0.0005)
    assert compact["levelsBps"] == list(lsa.COST_SENSITIVITY_BPS)
    assert compact["baseBps"] == 5
    for frequency, legs in compact["frequencies"].items():
        assert set(legs) == {"long", "short", "long_short"}
        for leg, block in legs.items():
            full = output[frequency]["portfolio_analytics"][leg]["cost_sensitivity"]
            assert len(block["dates"]) <= 26
            assert block["dates"][-1] == full["levels"][0]["curve"][-1]["date"]
            for level, stats in zip(full["levels"], block["levels"]):
                assert stats["bps"] == level["bps"]
                assert stats["annualizedNetReturn"] == pytest.approx(level["annualized_net_return"], abs=1e-8)
                values = block["curves"][str(level["bps"])]
                assert len(values) == len(block["dates"])
                # Stored curve points are rounded to 6 decimals.
                assert values[-1] == pytest.approx(level["curve"][-1]["value"], abs=5e-7)
