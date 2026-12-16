"""The single-asset intraday backtest: timing, look-ahead, costs and data checks."""
import numpy as np
import pandas as pd
import pytest

from quantaalpha.timeseries import backtest
from quantaalpha.timeseries import factors as factors_module
from quantaalpha.timeseries.data import find_files, load_bars, load_daily_funding, resolve_data_dir
from quantaalpha.timeseries.factors import compute_factors, formula_problem

SEGMENTS = {"train": ["2020-01-01", "2020-08-31"], "valid": ["2020-09-01", "2020-12-31"],
            "test": ["2021-01-01", "2021-08-31"]}


def _bars(autocorrelation=0.0, seed=0, start="2020-01-01", end="2021-10-01"):
    index = pd.date_range(start, end, freq="h", inclusive="left", name="datetime")
    noise = np.random.default_rng(seed).normal(0, 0.005, len(index))
    returns = noise.copy()
    for i in range(1, len(returns)):
        returns[i] += autocorrelation * returns[i - 1]
    close = 100 * np.exp(np.cumsum(returns))
    open_ = np.r_[100.0, close[:-1]]
    return pd.DataFrame({"open": open_, "high": np.maximum(open_, close) * 1.001,
                         "low": np.minimum(open_, close) * 0.999, "close": close,
                         "volume": 1000.0 + np.arange(len(index)) % 7}, index=index)


def _run(bars, **options):
    factors = pd.DataFrame({"last_return": bars["close"].pct_change()})
    return backtest.run(bars, factors, interval="1h", segments=SEGMENTS,
                        **{"horizon": 1, "cost_bps": 0.0, **options})


def test_a_position_earns_the_bar_after_its_fill():
    bars = _bars().iloc[:4].copy()
    bars["open"] = [100.0, 110.0, 121.0, 60.5]
    # Decided at the close of bar 0, filled at 110, valued at 121.
    np.testing.assert_allclose(backtest.bar_returns(bars).to_numpy()[:2], [0.1, -0.5])
    np.testing.assert_allclose(backtest.forward_returns(bars, 2).to_numpy()[0], 60.5 / 110 - 1)


def test_later_bars_never_change_earlier_results():
    bars = _bars(0.2)
    changed = bars.copy()
    cut = pd.Timestamp("2021-05-01")
    late = changed.index >= cut
    changed.loc[late, ["open", "high", "low", "close"]] *= np.linspace(1.0, 5.0, late.sum())[:, None]
    first, second = _run(bars, horizon=4), _run(changed, horizon=4)
    assert first["threshold_quantile"] == second["threshold_quantile"]
    # The last decision before the cut earns through open[t+2], so stop one day early.
    before = [(a, b) for a, b in zip(first["curve"], second["curve"]) if a["date"] < "2021-04-30"]
    assert len(before) > 100
    for a, b in before:
        assert a["strategy"] == pytest.approx(b["strategy"], abs=1e-12)


def test_test_prices_never_enter_the_validation_choice():
    bars = _bars(0.2)
    changed = bars.copy()
    late = changed.index >= pd.Timestamp("2021-01-01")
    changed.loc[late, ["open", "high", "low", "close"]] *= 3.0
    assert _run(bars, horizon=4)["validation_trials"] == _run(changed, horizon=4)["validation_trials"]


def test_a_planted_signal_is_found_and_noise_is_not():
    found, noise = _run(_bars(0.2)), _run(_bars(0.0))
    assert found["forecast_ic"]["ic"] > 0.1 and found["forecast_ic"]["t_stat"] > 5
    assert found["strategy"]["sharpe_ratio"] > 3
    assert abs(noise["forecast_ic"]["t_stat"]) < 3


def test_costs_and_funding_are_charged_on_the_position():
    index = pd.date_range("2021-01-01", periods=4, freq="h")
    position = pd.Series([1.0, 1.0, -1.0, 0.0], index=index)
    result = backtest.portfolio(position, pd.Series(0.01, index=index), 0.001, pd.Series(0.0002, index=index))
    np.testing.assert_allclose(result["turnover"], [1, 0, 2, 1])
    np.testing.assert_allclose(result["cost"], [0.001, 0, 0.002, 0.001])
    np.testing.assert_allclose(result["funding"], [0.0002, 0.0002, -0.0002, 0])  # a short receives it
    np.testing.assert_allclose(result["net"], [0.0088, 0.0098, -0.0118, -0.001])


def test_positions_overlap_and_long_mode_never_shorts():
    index = pd.date_range("2021-01-01", periods=4, freq="h")
    forecast = pd.Series([1.0, -1.0, 0.1, np.nan], index=index)
    np.testing.assert_allclose(backtest.to_positions(forecast, 0.5, 2, "long_short"), [0.5, 0, -0.5, 0])
    np.testing.assert_allclose(backtest.to_positions(forecast, 0.5, 2, "long"), [0.5, 0.5, 0, 0])


def test_overlapping_periods_are_refused():
    segments = {**SEGMENTS, "valid": ["2020-08-31", "2020-12-31"]}
    bars = _bars()
    with pytest.raises(ValueError, match="must not overlap"):
        backtest.run(bars, pd.DataFrame({"x": bars["close"]}), interval="1h", segments=segments)


@pytest.mark.parametrize("expression, reason", [
    ("RANK($close)", "RANK"),
    ("ZSCORE(TS_MEAN($close, 5))", "ZSCORE"),
    ("TS_MEAN($funding_rate, 5)", r"\$funding_rate"),
    ("1 + 1", "no \\$field"),
])
def test_formulas_that_need_other_assets_or_fields_are_refused(expression, reason):
    with pytest.raises(AssertionError, match=reason):
        assert formula_problem(expression) is None, formula_problem(expression)


def test_time_series_functions_are_allowed():
    assert formula_problem("TS_RANK($volume, 20) * TS_ZSCORE($close, 48) - TS_MEAN($return, 4)") is None


def test_a_formula_reading_future_bars_is_skipped(monkeypatch):
    evaluate = factors_module._evaluate

    def with_peek(bars, name, expression):
        # The function library refuses negative lags itself; stand in for a leak it misses.
        return bars["close"].shift(-1) if name == "peek" else evaluate(bars, name, expression)

    monkeypatch.setattr(factors_module, "_evaluate", with_peek)
    values, skipped = compute_factors(_bars(), [
        {"name": "peek", "expression": "$close"},
        {"name": "momentum", "expression": "$close / DELAY($close, 24) - 1"},
    ])
    assert list(values) == ["momentum"]
    assert [(s["name"], s["reason"]) for s in skipped] == [("peek", "the formula uses future bars")]
    bars = _bars()
    np.testing.assert_allclose(values["momentum"].iloc[24:], (bars["close"] / bars["close"].shift(24) - 1).iloc[24:])


def _write(folder, bars, name="btc_usdt_perp_1h_from_2020.csv"):
    frame = bars.reset_index()
    frame.insert(0, "timestamp", (frame.pop("datetime") - pd.Timestamp(0)) // pd.Timedelta(milliseconds=1))
    frame.to_csv(folder / name, index=False)


def test_bars_load_from_the_named_file_and_gaps_are_refused(tmp_path):
    bars = _bars().iloc[:100]
    _write(tmp_path, bars)
    _write(tmp_path, bars, "btc_usdt_perp_15m_from_2020.csv")
    assert {s: list(v) for s, v in find_files(tmp_path).items()} == {"BTCUSDT": ["1h"]}
    pd.testing.assert_frame_equal(load_bars(tmp_path, "btcusdt", "1h"), bars, check_freq=False)
    _write(tmp_path, bars.drop(bars.index[50]))
    with pytest.raises(ValueError, match="1 gaps"):
        load_bars(tmp_path, "BTCUSDT", "1h")


def test_windows_paths_resolve_inside_wsl(monkeypatch):
    if __import__("os").name == "nt":
        pytest.skip("WSL only")
    assert str(resolve_data_dir(r"E:\HFT\Crypto")) == "/mnt/e/HFT/Crypto"


def test_daily_funding_comes_from_the_qlib_store(tmp_path):
    (tmp_path / "calendars").mkdir()
    (tmp_path / "calendars" / "day.txt").write_text("2021-01-01\n2021-01-02\n2021-01-03\n")
    folder = tmp_path / "features" / "btcusdt"
    folder.mkdir(parents=True)
    np.array([1, 0.5, 0.25], dtype="<f4").tofile(folder / "funding_rate.day.bin")
    assert load_daily_funding(tmp_path, "BTCUSDT").to_dict() == {
        pd.Timestamp("2021-01-02"): 0.5, pd.Timestamp("2021-01-03"): 0.25}
    assert load_daily_funding(tmp_path, "ETHUSDT") is None
