"""Monthly alignment of daily LLM factors onto the JKP/Kelly 153 panel."""
import json

import numpy as np
import pandas as pd
import pytest

from quantaalpha.backtest import kelly_llm as KL


def _daily(order=("datetime", "instrument")):
    dates = pd.to_datetime(["2000-01-28", "2000-01-31", "2000-02-01", "2000-02-29"])
    rows = []
    for date in dates:
        for instrument in ("P10006", "p20001", "SPY"):
            rows.append((date, instrument))
    index = pd.MultiIndex.from_tuples(rows, names=["datetime", "instrument"])
    frame = pd.DataFrame(index=index)
    day = index.get_level_values("datetime").day.to_numpy(dtype=float)
    frame["alpha_a"] = day
    frame["alpha_b"] = day * 10
    # P10006 has no alpha_b on the month's last day: keep the latest valid
    # value from inside the same month, never one from the next month.
    frame.loc[(pd.Timestamp("2000-01-31"), "P10006"), "alpha_b"] = np.nan
    if order != ("datetime", "instrument"):
        frame = frame.reorder_levels(list(order)).sort_index()
    return frame


@pytest.mark.parametrize("order", [("datetime", "instrument"), ("instrument", "datetime")])
def test_to_monthly_takes_last_value_within_month(order):
    monthly = KL.to_monthly(_daily(order))
    assert list(monthly.columns[:2]) == ["permno", "eom"]
    assert set(monthly["permno"]) == {10006, 20001}  # non-PERMNO tickers dropped
    jan = monthly[(monthly["permno"] == 10006) & (monthly["eom"] == pd.Timestamp("2000-01-31"))].iloc[0]
    assert jan["alpha_a"] == 31.0
    assert jan["alpha_b"] == 280.0  # 2000-01-28, not 2000-02-01
    feb = monthly[(monthly["permno"] == 20001) & (monthly["eom"] == pd.Timestamp("2000-02-29"))].iloc[0]
    assert feb["alpha_a"] == 29.0
    assert not monthly.duplicated(["permno", "eom"]).any()


def test_merge_prefixes_columns_and_keeps_every_kelly_row():
    panel = pd.DataFrame({
        "permno": pd.array([10006, 10006, 30000], dtype="Int64"),
        "eom": pd.to_datetime(["2000-01-31", "2000-02-29", "2000-01-31"]),
        "ret_exc_lead1m": [0.01, 0.02, 0.03],
        "prc": [1.0, 2.0, 3.0],
    })
    monthly = KL.to_monthly(_daily())
    merged, columns, coverage = KL.merge_llm_factors(panel, monthly)
    assert columns == ["llm_alpha_a", "llm_alpha_b"]
    assert len(merged) == 3
    assert merged["prc"].tolist() == [1.0, 2.0, 3.0]
    assert merged["llm_alpha_a"].iloc[0] == 31.0
    assert np.isnan(merged["llm_alpha_a"].iloc[2])  # 30000 has no LLM values
    assert coverage == pytest.approx(2 / 3)
    assert merged["llm_alpha_a"].dtype == np.float32


def test_merge_rejects_disjoint_universes():
    panel = pd.DataFrame({
        "permno": pd.array([99999], dtype="Int64"),
        "eom": pd.to_datetime(["2000-01-31"]),
    })
    with pytest.raises(ValueError, match="overlap"):
        KL.merge_llm_factors(panel, KL.to_monthly(_daily()))


def _synthetic_kelly_panel(tmp_path):
    """A 1990-2012 panel whose next-month return follows a hidden signal."""
    from quantaalpha.data.kelly_adapter import EXPECTED_FACTOR_COUNT

    rng = np.random.default_rng(0)
    months = pd.date_range("1990-01-31", "2012-12-31", freq="ME")
    permnos = np.arange(10001, 10041)
    keys = pd.MultiIndex.from_product([months, permnos], names=["eom", "permno"]).to_frame(index=False)
    kelly = pd.DataFrame(
        rng.standard_normal((len(keys), EXPECTED_FACTOR_COUNT)).astype("float32"),
        columns=["prc"] + [f"f{i:03d}" for i in range(EXPECTED_FACTOR_COUNT - 1)],
    )
    signal = rng.standard_normal(len(keys)).astype("float32")
    panel = pd.concat([keys, kelly], axis=1)
    panel["ret_exc_lead1m"] = 0.05 * signal + 0.01 * rng.standard_normal(len(keys))
    panel["ret_exc"] = 0.0
    panel["me"] = 100.0
    panel_path = tmp_path / "panel.parquet"
    panel.to_parquet(panel_path, index=False)
    return panel_path, keys, signal, rng


def _hermetic_retention(monkeypatch):
    # Retention prunes the real project's mlruns; keep the tests hermetic.
    from quantaalpha.backtest import retention
    monkeypatch.setattr(retention, "enforce_backtest_retention", lambda *args, **kwargs: {})


_SEGMENTS = dict(
    retrain_months=12, min_train_years=3,
    train_start="1990-01-01", train_end="2005-12-31", valid_start="2006-01-01",
    valid_end="2009-12-31", test_start="2010-01-01", test_end="2012-12-31",
)


def test_kelly_runner_trains_on_kelly_plus_llm_factors(tmp_path, monkeypatch):
    from quantaalpha.backtest import kelly_expanding as KE
    from quantaalpha.data.kelly_adapter import EXPECTED_FACTOR_COUNT

    panel_path, keys, signal, rng = _synthetic_kelly_panel(tmp_path)

    # Daily LLM factor: the predictive signal on each month's last session,
    # with a noisy earlier session that the monthly alignment must ignore.
    last_day = pd.DataFrame({"datetime": keys["eom"], "instrument": "P" + keys["permno"].astype(str),
                             "signal": signal})
    earlier = last_day.assign(datetime=last_day["datetime"] - pd.Timedelta(days=3),
                              signal=rng.standard_normal(len(keys)).astype("float32"))
    daily = pd.concat([earlier, last_day]).set_index(["datetime", "instrument"]).sort_index()
    monkeypatch.setattr(KL, "compute_llm_daily_factors",
                        lambda *args, **kwargs: (daily, [{"factor_name": "signal"}]))

    _hermetic_retention(monkeypatch)

    output = KE.run_expanding_backtest(
        panel_path, tmp_path / "out", model_type="lasso", **_SEGMENTS,
        portfolio_mode="long_short", llm_factor_json="lib.json", llm_config="cfg.yaml",
        run_id="task-k",
    )
    result = json.loads(output.read_text())
    assert result["run_id"] == "task-k"
    assert output.name.startswith("kelly_jkp_llm_expanding_")
    assert result["factor_source"] == "kelly_llm"
    llm = result["metrics"]["llm_factors"]
    assert llm["computed"] == 1 and llm["row_coverage"] == pytest.approx(1.0)
    assert "llm_signal" in result["config"]["selected_factors_last"]
    assert result["metrics"]["kelly_factor_count_last"] == EXPECTED_FACTOR_COUNT
    # The LLM column carries the signal, so the out-of-sample rank IC is clearly positive.
    assert result["metrics"]["Rank IC"] > 0.3


@pytest.mark.parametrize("model, saves", [("lasso", True), ("pls5", True), ("lightgbm", False)])
def test_kelly_runner_saves_linear_model_coefficients(tmp_path, monkeypatch, model, saves):
    from quantaalpha.backtest import kelly_expanding as KE

    panel_path, *_ = _synthetic_kelly_panel(tmp_path)
    _hermetic_retention(monkeypatch)
    output = KE.run_expanding_backtest(
        panel_path, tmp_path / "out", model_type=model, **_SEGMENTS, transaction_cost=0.001,
    )
    result = json.loads(output.read_text())
    assert result["config"]["transaction_cost"] == 0.001
    assert result["config"]["correlation_pruning"] is False
    path = tmp_path / "out" / f"{result['experiment_name']}_coefficients.parquet"
    assert path.exists() == saves
    assert result["metrics"]["coefficients_file"] == (path.name if saves else None)
    if saves:
        coefficients = pd.read_parquet(path)
        assert list(coefficients.columns) == ["refit_date", "factor", "coef"]
        # Yearly refits in 2010, 2011 and 2012, each with every factor in the model.
        assert coefficients["refit_date"].nunique() == 3
        last = coefficients[coefficients["refit_date"] == coefficients["refit_date"].max()]
        assert list(last["factor"]) == result["config"]["selected_factors_last"]
        assert np.isfinite(coefficients["coef"]).all()
