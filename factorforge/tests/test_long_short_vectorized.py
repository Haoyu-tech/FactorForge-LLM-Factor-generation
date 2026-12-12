"""The array-based long/short engine must reproduce the original per-day pandas loop."""
import numpy as np
import pandas as pd
import pytest

from quantaalpha.backtest import long_short_analytics as lsa


def _reference(signal, realized, frequencies=("day",), *, quantile=.1, min_positions=20,
               transaction_cost=.0005, short_borrow_rate=0.0, periods_per_year=None,
               missing_return=0.0):
    """Verbatim copy of the pandas implementation this module replaced."""
    score = lsa._series(signal, "signal").replace([np.inf, -np.inf], np.nan).dropna()
    returns = lsa._series(realized, "return").replace([np.inf, -np.inf], np.nan).dropna()
    if score.empty or returns.empty:
        raise ValueError("No prediction/return overlap for long-short analytics")
    score_dates = score.index.get_level_values("datetime")
    return_dates = returns.index.get_level_values("datetime")
    returns = returns[(return_dates >= score_dates.min()) & (return_dates <= score_dates.max())]
    if score.index.intersection(returns.index).empty:
        raise ValueError("No prediction/return overlap for long-short analytics")
    frequencies = list(dict.fromkeys(str(f).strip().lower() for f in frequencies)) or ["day"]
    scores_by_date = {pd.Timestamp(d): g.droplevel("datetime").to_frame("score")
                      for d, g in score.groupby(level="datetime", sort=True)}
    returns_by_date = {pd.Timestamp(d): g.droplevel("datetime")
                       for d, g in returns.groupby(level="datetime", sort=True)}
    dates = pd.DatetimeIndex(sorted(returns_by_date))
    signal_dates = pd.DatetimeIndex(sorted(set(scores_by_date) & set(returns_by_date)))
    names = ["long", "short", "long_short", *[f"group_{i}" for i in range(1, 11)]]
    ppy = float(periods_per_year) if periods_per_year else lsa.default_periods_per_year()
    output = {}
    for frequency in frequencies:
        rebalance_dates = lsa._rebalance_dates(signal_dates, frequency)
        current = {n: pd.Series(dtype=float) for n in names}
        records = {n: [] for n in names}
        count = 0
        for date in dates:
            target = {}
            if date in rebalance_dates and date in scores_by_date:
                target = lsa._weights(scores_by_date[date], quantile, min_positions)
                if target:
                    count += 1
            day = returns_by_date.get(date)
            for name in names:
                turnover, rebalanced = 0.0, name in target
                if rebalanced:
                    turnover = float(target[name].subtract(current[name], fill_value=0).abs().sum())
                    current[name] = target[name]
                weight = current[name]
                if weight.empty:
                    continue
                r, missing = lsa.held_returns(weight, day, missing_return)
                gross = float((weight * r).sum())
                cost = turnover * transaction_cost
                exposure = float(weight.abs().sum())
                borrow = short_borrow_rate / ppy * float(weight[weight < 0].abs().sum())
                records[name].append({"date": date, "gross_return": gross,
                    "net_return": gross - cost - borrow, "turnover": turnover,
                    "transaction_cost": cost, "borrow_cost": borrow,
                    "positions": len(weight), "is_rebalance": rebalanced,
                    "missing_return_exposure": missing / exposure if exposure > 0 else 0.0})
                current[name] = lsa.drift_weights(weight, r, gross)
        portfolios = {n: lsa._summary(records[n], count, ppy) for n in ("long", "short", "long_short") if records[n]}
        deciles = {n: lsa._summary(records[n], count, ppy) for n in (f"group_{i}" for i in range(1, 11)) if records[n]}
        dr = pd.Series({int(n.split("_")[1]): v["annualized_net_return"] for n, v in deciles.items()})
        output[frequency] = {"portfolio_analytics": portfolios, "decile_analytics": deciles,
            "decile_monotonicity": float(dr.index.to_series().corr(dr, method="spearman")) if len(dr) > 1 else 0.0,
            "top_minus_bottom_annualized_return": float(dr.get(10, 0) - dr.get(1, 0))}
    return output


def _panel(seed, n_dates=90, n_names=60, *, dtype=np.float64, ties=False, small_days=False,
           wipeout=False):
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2012-01-02", periods=n_dates)
    names = [f"p{1000 + i}" for i in range(n_names)]
    index = pd.MultiIndex.from_product([dates, names], names=["datetime", "instrument"])
    score = rng.normal(size=len(index))
    if ties:
        score = np.round(score, 1)  # many equal scores per day
    score = pd.Series(score.astype(dtype), index=index)
    ret = pd.Series(rng.normal(0, 0.02, size=len(index)), index=index)
    # Membership gaps: names leave the signal for stretches but keep returns.
    in_gap = rng.random(len(index)) < 0.15
    score[in_gap] = np.nan
    score.iloc[::97] = np.inf
    # Missing realized returns for held names.
    ret[rng.random(len(index)) < 0.05] = np.nan
    if small_days:
        # A few dates with fewer than 10 (and fewer than 2) scored names.
        for k, keep in ((10, 7), (11, 1), (12, 3)):
            day = dates[k]
            drop = names[keep:]
            score.loc[(day, drop)] = np.nan
    if wipeout:
        ret.loc[dates[30]] = -1.0  # every position loses 100% -> NAV hits zero
    # Returns cover extra names the signal never scores.
    extra = pd.MultiIndex.from_product([dates, ["z9999"]], names=["datetime", "instrument"])
    ret = pd.concat([ret, pd.Series(rng.normal(0, .02, len(extra)), index=extra)])
    return score.dropna(), ret.sample(frac=1.0, random_state=seed)  # unsorted on purpose


def _assert_same(new, old):
    assert new.keys() == old.keys()
    for freq in old:
        a, b = new[freq], old[freq]
        assert a.keys() == b.keys()
        for group in ("portfolio_analytics", "decile_analytics"):
            assert a[group].keys() == b[group].keys(), (freq, group)
            for name in b[group]:
                x, y = a[group][name], b[group][name]
                # The reference predates cost sensitivity (tests/test_cost_sensitivity.py).
                assert set(x) - {"cost_sensitivity"} == set(y)
                for key in y:
                    if key in ("curve", "daily_net_returns"):
                        assert [p["date"] for p in x[key]] == [p["date"] for p in y[key]]
                        np.testing.assert_allclose([p["value"] for p in x[key]],
                                                   [p["value"] for p in y[key]], rtol=1e-10, atol=1e-13)
                    else:
                        np.testing.assert_allclose(x[key], y[key], rtol=1e-10, atol=1e-13,
                                                   err_msg=f"{freq}/{name}/{key}")
        np.testing.assert_allclose(a["decile_monotonicity"], b["decile_monotonicity"], rtol=1e-10, atol=1e-13)
        np.testing.assert_allclose(a["top_minus_bottom_annualized_return"],
                                   b["top_minus_bottom_annualized_return"], rtol=1e-10, atol=1e-13)


@pytest.mark.parametrize("case", [
    dict(seed=1),
    dict(seed=2, dtype=np.float32),
    dict(seed=3, ties=True),
    dict(seed=4, small_days=True),
    dict(seed=5, wipeout=True),
    dict(seed=6, n_names=8),          # fewer names than deciles
])
@pytest.mark.parametrize("kwargs", [
    dict(),
    dict(quantile=.2, min_positions=5, transaction_cost=.001, short_borrow_rate=.03),
    dict(missing_return=-0.3, periods_per_year=365.25),
])
def test_matches_reference(case, kwargs):
    case = dict(case)
    seed = case.pop("seed")
    score, ret = _panel(seed, **case)
    freqs = ("day", "week", "month")
    new = lsa.calculate_multi_frequency_analytics(score, ret, frequencies=freqs, **kwargs)
    old = _reference(score, ret, frequencies=freqs, **kwargs)
    _assert_same(new, old)


def test_dataframe_inputs_and_level_order():
    score, ret = _panel(7)
    swapped = score.swaplevel().to_frame("anything")  # (instrument, datetime) DataFrame
    new = lsa.calculate_multi_frequency_analytics(swapped, ret.to_frame("label"))
    old = _reference(swapped, ret.to_frame("label"))
    _assert_same(new, old)


def test_no_overlap_raises():
    score, ret = _panel(8)
    shifted = ret.copy()
    shifted.index = shifted.index.set_levels(
        shifted.index.levels[1].map(lambda s: "x" + s), level=1)
    with pytest.raises(ValueError):
        lsa.calculate_multi_frequency_analytics(score, shifted)
