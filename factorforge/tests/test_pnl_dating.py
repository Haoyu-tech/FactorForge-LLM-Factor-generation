"""Portfolio P&L is dated on the session its return is earned.

The daily label at signal date t, ``Ref($ret_total, -2)`` or
``Ref($close, -2) / Ref($close, -1) - 1``, is the return from the close of
t+1 to the close of t+2. CRSP, the Fama-French files and the China factor
proxies date that return t+2. Booking it at t regressed each day's P&L on the
factor returns of two sessions earlier, so a book's market beta and R^2 both
came out near zero.
"""
import numpy as np
import pandas as pd
import pytest

from quantaalpha.backtest import long_short_analytics as lsa
from quantaalpha.backtest.asset_pricing import regress_with_factor_frame
from quantaalpha.market.profile import CLOSE_RETURN_LABEL, TOTAL_RETURN_LABEL

# Jan 1 and Jan 15 are holidays: the P&L date is two sessions on, not two days.
SESSIONS = pd.DatetimeIndex([
    "2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08",
    "2024-01-09", "2024-01-10", "2024-01-11", "2024-01-12", "2024-01-16",
])


def _panel(dates, values):
    index = pd.MultiIndex.from_product([pd.DatetimeIndex(dates), list(values)],
                                       names=["datetime", "instrument"])
    return pd.Series(np.tile(list(values.values()), len(dates)), index=index, dtype=float)


@pytest.mark.parametrize("label, horizon", [
    (TOTAL_RETURN_LABEL, 2),
    (CLOSE_RETURN_LABEL, 2),
    ("Ref($close, -2)/Ref($close, -1) - 1", 2),
    ("Ref($ret_total, -1)", 1),
])
def test_label_horizon_reads_the_label(label, horizon):
    assert lsa.label_horizon(label) == horizon


def test_pnl_is_dated_on_the_session_the_label_return_is_earned():
    # Labels exist for the first eight sessions; the last two have none yet.
    signal = _panel(SESSIONS[:8], {"A": 4.0, "B": 3.0, "C": 2.0, "D": 1.0})
    realized = _panel(SESSIONS[:8], {"A": 0.02, "B": 0.01, "C": 0.0, "D": -0.01})
    result = lsa.calculate_multi_frequency_analytics(
        signal, realized, ("day",), quantile=0.5, min_positions=1,
        label_horizon=2, calendar=SESSIONS,
    )
    earned = [day.strftime("%Y-%m-%d") for day in SESSIONS[2:]]
    for leg in ("long", "short", "long_short"):
        summary = result["day"]["portfolio_analytics"][leg]
        assert [point["date"] for point in summary["daily_net_returns"]] == earned
        assert [point["date"] for point in summary["curve"]] == earned
        assert [point["date"] for point in summary["cost_sensitivity"]["levels"][0]["curve"]] == earned
    decile = result["day"]["decile_analytics"]["group_1"]
    assert [point["date"] for point in decile["daily_net_returns"]] == earned


def test_a_label_horizon_without_a_calendar_is_refused():
    signal = _panel(SESSIONS[:3], {"A": 2.0, "B": 1.0})
    with pytest.raises(ValueError, match="calendar"):
        lsa.calculate_multi_frequency_analytics(
            signal, signal * 0.01, ("day",), quantile=0.5, min_positions=1, label_horizon=2,
        )


def test_a_calendar_that_ends_before_the_return_is_earned_is_refused():
    signal = _panel(SESSIONS[:8], {"A": 2.0, "B": 1.0})
    with pytest.raises(ValueError, match="calendar"):
        lsa.calculate_multi_frequency_analytics(
            signal, signal * 0.01, ("day",), quantile=0.5, min_positions=1,
            label_horizon=2, calendar=SESSIONS[:8],
        )


def test_fama_french_regression_recovers_the_market_beta_of_the_book():
    rng = np.random.default_rng(7)
    sessions = pd.bdate_range("2021-01-04", periods=320)
    names = [f"S{i:02d}" for i in range(60)]
    betas = np.linspace(-0.5, 2.5, len(names))
    market = rng.normal(0.0004, 0.01, len(sessions))
    factors = pd.DataFrame(
        np.column_stack([market, rng.normal(0.0, 0.005, (len(sessions), 5))]),
        index=sessions, columns=["mktrf", "smb", "hml", "rmw", "cma", "umd"],
    )
    # Return of each name dated on the session it is earned, as CRSP dates it.
    earned = market[:, None] * betas + rng.normal(0.0, 0.004, (len(sessions), len(names)))
    label = np.full_like(earned, np.nan)
    label[:-2] = earned[2:]  # Ref($ret_total, -2)
    index = pd.MultiIndex.from_product([sessions, names], names=["datetime", "instrument"])
    realized = pd.Series(label.ravel(), index=index)
    signal = pd.Series(np.tile(betas, len(sessions)), index=index)

    result = lsa.calculate_multi_frequency_analytics(
        signal, realized, ("day",), quantile=0.1, min_positions=6, transaction_cost=0.0,
        label_horizon=lsa.label_horizon(TOTAL_RETURN_LABEL), calendar=sessions,
    )
    daily = result["day"]["portfolio_analytics"]["long_short"]["daily_net_returns"]
    ff5_mom = regress_with_factor_frame(daily, factors)["ff5_mom"]

    # 50% long the six highest betas, 50% short the six lowest.
    book_beta = 0.5 * (betas[-6:].mean() - betas[:6].mean())
    assert ff5_mom["beta_mktrf"] == pytest.approx(book_beta, abs=0.02)
    assert ff5_mom["r_squared"] > 0.95
    assert ff5_mom["observations"] == len(sessions) - 2


class _FakeD:
    """The qlib data calls the equal-weight backtest makes, on a fixed calendar."""

    def __init__(self, realized):
        self.realized = realized

    def calendar(self, start_time=None, end_time=None, freq="day"):
        days = SESSIONS
        if start_time is not None:
            days = days[days >= pd.Timestamp(start_time)]
        if end_time is not None:
            days = days[days <= pd.Timestamp(end_time)]
        return days.to_numpy()

    def instruments(self, market):
        return {"market": market}

    def list_instruments(self, instruments, start_time=None, end_time=None, as_list=False):
        return sorted(self.realized.index.get_level_values("instrument").unique())

    def features(self, instruments, fields, start_time=None, end_time=None, freq="day"):
        dates = self.realized.index.get_level_values("datetime")
        rows = self.realized[(dates >= pd.Timestamp(start_time)) & (dates <= pd.Timestamp(end_time))]
        return rows.swaplevel().sort_index().to_frame(fields[0])


def test_equal_weight_backtest_dates_pnl_by_its_label(monkeypatch):
    import qlib.data
    from quantaalpha.backtest import runner as R

    realized = _panel(SESSIONS[:8], {"A": 0.02, "B": 0.01, "C": 0.0, "D": -0.01})
    monkeypatch.setattr(qlib.data, "D", _FakeD(realized))
    backtest = object.__new__(R.BacktestRunner)
    backtest.config = {
        "data": {"market": "sp500"},
        "dataset": {"label": TOTAL_RETURN_LABEL},
        "backtest": {
            "backtest": {"start_time": "2024-01-02", "end_time": "2024-01-11"},
            "long_short": {"quantile": 0.5, "min_positions": 1, "transaction_cost": 0.0},
        },
    }
    signal = _panel(SESSIONS[:8], {"A": 4.0, "B": 3.0, "C": 2.0, "D": 1.0})
    analytics = backtest._calculate_long_short_analytics(signal)
    dates = [point["date"] for point in analytics["long_short"]["daily_net_returns"]]
    assert dates == [day.strftime("%Y-%m-%d") for day in SESSIONS[2:]]
