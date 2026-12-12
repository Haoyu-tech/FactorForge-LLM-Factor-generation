"""Comparing saved Kelly runs with a pinned benchmark, and the endpoints that serve it."""
import importlib.util
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quantaalpha.backtest import run_comparison as RC
from quantaalpha.backtest.jkp_r2 import default_nw_lags, newey_west_t

APP_PATH = Path(__file__).resolve().parents[1] / "frontend-v2" / "backend" / "app.py"

SETTINGS = {
    "market": "crsp_all_p5", "model_type": "lasso",
    "train_range": "1987-01-01 ~ 2010-12-31", "valid_range": "2011-01-01 ~ 2014-12-31",
    "test_range": "2015-01-31 ~ 2016-12-31", "retrain_months": 1, "min_train_years": 10,
    "missing_threshold": 0.2,
}


def write_run(folder, stem, returns, *, source="kelly_jkp", start="2015-01", config=None,
              predictions=None, coefficients=None, clusters=(), mtime=1_000, cost=0.0005):
    """A saved run with the fields the comparison reads, in the engine's layout."""
    months = pd.period_range(start, periods=len(returns), freq="M")
    points = [{"date": month.to_timestamp(how="end").strftime("%Y-%m-%d"), "value": float(value)}
              for month, value in zip(months, returns)]
    long_short = {
        "daily_net_returns": points, "annualized_net_return": 0.05, "annualized_gross_return": 0.06,
        "annualized_volatility": 0.1, "sharpe_ratio": 0.5, "max_drawdown": -0.2,
        "annualized_turnover": 9.6, "average_turnover_per_rebalance": 0.8,
        "rebalance_count": len(returns), "total_transaction_cost": 0.8 * len(returns) * cost,
    }
    metrics = {
        "portfolio_analytics": {"long_short": long_short},
        "decile_analytics": {f"group_{i}": {"annualized_net_return": i / 100} for i in range(1, 11)},
        "correlation_pruning": {"enabled": True, "threshold": 0.8, "clusters": list(clusters)},
        "portfolio_optimization": {"enabled": False},
        "Rank IC": 0.05, "selected_factor_count_last": 68,
    }
    if source == "kelly_llm":
        metrics["llm_factors"] = {"computed": 2, "selected_last": 2, "quality_filter": "all"}
    payload = {"experiment_name": stem, "factor_source": source, "run_id": f"id-{stem[-6:]}",
               "metrics": metrics, "config": {**SETTINGS, **(config or {})}}
    path = folder / f"{stem}_backtest_metrics.json"
    path.write_text(json.dumps(payload))
    os.utime(path, (mtime, mtime))
    if predictions is not None:
        predictions.to_parquet(folder / f"{stem}_predictions.parquet", index=False)
    if coefficients is not None:
        coefficients.to_parquet(folder / f"{stem}_coefficients.parquet", index=False)
    return RC.load_run(folder, stem)


def test_spanning_regression_recovers_a_planted_alpha():
    rng = np.random.default_rng(0)
    benchmark = rng.normal(0.005, 0.04, 600)
    run = 0.004 + 0.8 * benchmark + rng.normal(0.0, 0.01, 600)
    result = RC.spanning_regression(run, benchmark, lags=4)
    assert result["alpha_monthly"] == pytest.approx(0.004, abs=0.0015)
    assert result["alpha_annual"] == pytest.approx(12 * result["alpha_monthly"])
    assert result["beta"] == pytest.approx(0.8, abs=0.05)
    assert result["alpha_t"] > 5


def test_spanning_alpha_of_a_scaled_copy_plus_noise_is_not_significant():
    rng = np.random.default_rng(1)
    benchmark = rng.normal(0.005, 0.04, 600)
    run = 0.8 * benchmark + rng.normal(0.0, 0.01, 600)
    assert abs(RC.spanning_regression(run, benchmark, lags=4)["alpha_t"]) < 3


def test_a_run_spanned_exactly_by_the_benchmark_has_no_alpha_t():
    # Residuals are rounding noise, so alpha / SE would be noise over noise.
    benchmark = np.random.default_rng(8).normal(0.005, 0.04, 129)
    for run in (benchmark.copy(), benchmark + 0.002):
        result = RC.spanning_regression(run, benchmark, lags=4)
        assert np.isnan(result["alpha_t"]) and np.isnan(result["beta_t"])
    assert RC.spanning_regression(benchmark + 0.002, benchmark, lags=4)["alpha_monthly"] == pytest.approx(0.002)


def test_the_hac_covariance_agrees_with_the_newey_west_t_of_a_mean():
    rng = np.random.default_rng(2)
    series = rng.normal(0.01, 0.05, 130)
    lags = default_nw_lags(len(series))
    variance = RC.newey_west_covariance(series - series.mean(), lags)[0, 0] / len(series) ** 2
    assert series.mean() / np.sqrt(variance) == pytest.approx(newey_west_t(series, lags))


def test_sharpe_difference_matches_jobson_korkie_memmel_for_iid_normal_returns():
    rng = np.random.default_rng(4)
    t, rho = 50_000, 0.6
    shocks = rng.multivariate_normal([0.0, 0.0], [[1.0, rho], [rho, 1.0]], size=t)
    run = 0.010 + 0.04 * shocks[:, 0]
    benchmark = 0.005 + 0.05 * shocks[:, 1]
    result = RC.sharpe_difference(run, benchmark, lags=0)
    sr_a, sr_b = run.mean() / run.std(), benchmark.mean() / benchmark.std()
    r = np.corrcoef(run, benchmark)[0, 1]
    jkm = np.sqrt((2 * (1 - r) + 0.5 * (sr_a**2 + sr_b**2 - 2 * sr_a * sr_b * r**2)) / t)
    assert result["difference"] == pytest.approx((sr_a - sr_b) * np.sqrt(12))
    assert result["se"] / np.sqrt(12) == pytest.approx(jkm, rel=0.05)


def test_a_run_compared_with_itself_has_no_sharpe_test():
    series = np.random.default_rng(5).normal(0.005, 0.04, 120)
    result = RC.sharpe_difference(series, series, lags=3)
    assert result["difference"] == 0.0
    assert result["p_value"] is None


def test_settings_differences_name_each_setting_that_differs(tmp_path):
    base = write_run(tmp_path, "kelly_jkp_expanding_a", np.zeros(24))
    other = write_run(tmp_path, "kelly_jkp_llm_expanding_b", np.zeros(24), source="kelly_llm",
                      config={"model_type": "lightgbm", "retrain_months": 12})
    assert {row["setting"] for row in RC.settings_differences(base, other)} == {"model_type", "retrain_months"}
    assert RC.settings_differences(base, base) == []


def test_transaction_cost_is_worked_back_for_runs_that_predate_recording_it(tmp_path):
    old = write_run(tmp_path, "kelly_jkp_expanding_a", np.zeros(24), cost=0.0005)
    assert RC.transaction_cost(old) == 0.0005
    new = write_run(tmp_path, "kelly_jkp_expanding_b", np.zeros(24), config={"transaction_cost": 0.001})
    assert RC.transaction_cost(new) == 0.001


def test_a_run_with_other_settings_gets_no_statistics(tmp_path):
    base = write_run(tmp_path, "kelly_jkp_expanding_a", np.full(24, 0.01))
    other = write_run(tmp_path, "kelly_jkp_llm_expanding_b", np.full(24, 0.01), source="kelly_llm",
                      config={"market": "sp500"})
    result = RC.compare_pair(base, other)
    assert result["comparable"] is False and "spanning" not in result
    assert result["differences"] == [{"setting": "market", "benchmark": "crsp_all_p5", "run": "sp500"}]


def test_only_the_months_both_runs_cover_are_compared(tmp_path):
    rng = np.random.default_rng(6)
    base = write_run(tmp_path, "kelly_jkp_expanding_a", rng.normal(0, 0.03, 24))
    other = write_run(tmp_path, "kelly_jkp_llm_expanding_b", rng.normal(0, 0.03, 24),
                      source="kelly_llm", start="2015-07")
    result = RC.compare_pair(base, other)
    assert result["months"] == 18
    assert (result["first_month"], result["last_month"]) == ("2015-07", "2016-12")
    assert result["curves"][0]["date"] == "2015-07-31"
    a = RC.long_short_returns(other).loc[:pd.Period("2016-12", "M")].to_numpy()
    b = RC.long_short_returns(base).loc[pd.Period("2015-07", "M"):].to_numpy()
    assert result["return_difference"]["mean_annual"] == pytest.approx(12 * (a - b).mean())
    assert result["return_difference"]["t"] == pytest.approx(newey_west_t(a - b, default_nw_lags(18)))
    assert result["curves"][-1]["difference"] == pytest.approx((a - b).sum())


def test_rank_ic_difference_uses_monthly_spearman_correlations(tmp_path):
    rng = np.random.default_rng(7)
    months = pd.period_range("2015-01", periods=24, freq="M").to_timestamp(how="end").normalize()
    keys = pd.MultiIndex.from_product([months, range(50)], names=["eom", "permno"]).to_frame(index=False)
    returns = rng.normal(0, 0.1, len(keys))
    weak = keys.assign(ret_exc_lead1m=returns, score=0.2 * returns + rng.normal(0, 0.1, len(keys)))
    strong = keys.assign(ret_exc_lead1m=returns, score=1.0 * returns + rng.normal(0, 0.1, len(keys)))
    base = write_run(tmp_path, "kelly_jkp_expanding_a", np.zeros(24), predictions=weak)
    other = write_run(tmp_path, "kelly_jkp_llm_expanding_b", np.zeros(24), source="kelly_llm",
                      predictions=strong)
    ic_base, ic_other = RC.rank_ic_series(base), RC.rank_ic_series(other)
    first = weak[weak["eom"] == months[0]]
    assert ic_base.iloc[0] == pytest.approx(first["score"].corr(first["ret_exc_lead1m"], method="spearman"))
    result = RC.rank_ic_difference(ic_base, ic_other)
    difference = (ic_other - ic_base).to_numpy()
    assert result["available"] and result["months"] == 24
    assert result["mean"] == pytest.approx(difference.mean()) and result["mean"] > 0
    assert result["t"] == pytest.approx(newey_west_t(difference, default_nw_lags(24)))


def test_attribution_reads_the_saved_coefficients_and_pruning(tmp_path):
    dates = pd.to_datetime(["2015-01-31", "2015-02-28", "2015-03-31"])
    coefficients = pd.DataFrame([
        (dates[0], "llm_a", 0.02), (dates[0], "llm_b", 0.0), (dates[0], "mom_12m", 0.02),
        (dates[1], "llm_a", 0.00), (dates[1], "mom_12m", 0.04),
        (dates[2], "llm_a", 0.01), (dates[2], "llm_b", -0.01), (dates[2], "mom_12m", 0.03),
    ], columns=["refit_date", "factor", "coef"])
    base_coefficients = pd.DataFrame(
        [(date, factor, 0.01) for date in dates for factor in ("mom_12m", "rvol_21d")],
        columns=["refit_date", "factor", "coef"],
    )
    clusters = [
        {"representative": "llm_a", "removed": [{"factor": "rvol_21d", "correlation": 0.9}]},
        {"representative": "mom_12m", "removed": [{"factor": "llm_c", "correlation": 0.88}]},
    ]
    base = write_run(tmp_path, "kelly_jkp_expanding_a", np.zeros(3), coefficients=base_coefficients)
    run = write_run(tmp_path, "kelly_jkp_llm_expanding_b", np.zeros(3), source="kelly_llm",
                    coefficients=coefficients, clusters=clusters)
    result = RC.attribution(run, base)
    assert result["available"] and result["refits"] == 3
    llm = {row["factor"]: row for row in result["llm_factors"]}
    assert llm["llm_a"]["selection_rate"] == pytest.approx(2 / 3)
    assert llm["llm_a"]["mean_abs_coef"] == pytest.approx(0.01)
    assert llm["llm_b"]["selection_rate"] == pytest.approx(1 / 3)
    assert llm["llm_b"]["last_coef"] == pytest.approx(-0.01)
    assert [point["value"] for point in result["llm_weight_share"]] == pytest.approx([0.5, 0.0, 0.4])
    assert result["pruning"]["kelly_replaced_by_llm"] == [
        {"kept": "llm_a", "removed": "rvol_21d", "correlation": 0.9}]
    assert result["pruning"]["llm_removed_for_kelly"] == [
        {"kept": "mom_12m", "removed": "llm_c", "correlation": 0.88}]
    change = {row["factor"]: row for row in result["kelly_selection_change"]}
    assert change["rvol_21d"]["change"] == pytest.approx(-1.0) and "mom_12m" not in change


def test_a_run_without_coefficients_says_why(tmp_path):
    base = write_run(tmp_path, "kelly_jkp_expanding_a", np.zeros(3))
    result = RC.attribution(write_run(tmp_path, "kelly_jkp_llm_expanding_b", np.zeros(3), source="kelly_llm"), base)
    assert result["available"] is False and "coefficients" in result["reason"]


# --- Endpoints ---------------------------------------------------------------

@pytest.fixture(scope="module")
def app_module():
    spec = importlib.util.spec_from_file_location("factorforge_backend_app_compare", APP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_endpoints_list_pin_and_compare(tmp_path, monkeypatch, app_module):
    from fastapi.testclient import TestClient

    benchmark_stem = "kelly_jkp_expanding_20260101_000000"
    returns = np.random.default_rng(3).normal(0.004, 0.03, 24)
    write_run(tmp_path, benchmark_stem, returns, mtime=1_000)
    write_run(tmp_path, "kelly_jkp_llm_expanding_20260102_000000", returns + 0.002,
              source="kelly_llm", mtime=2_000)
    monkeypatch.setattr(app_module, "_backtest_output_dir", lambda: tmp_path)
    client = TestClient(app_module.app)

    listed = client.get("/api/v1/backtest/runs").json()["data"]
    assert listed["benchmark"] is None and len(listed["runs"]) == 2
    assert client.get("/api/v1/backtest/compare", params={"runs": "x"}).status_code == 409

    assert client.put("/api/v1/backtest/benchmark", json={"stem": benchmark_stem}).status_code == 200
    listed = client.get("/api/v1/backtest/runs").json()["data"]
    llm = next(run for run in listed["runs"] if run["factor_source"] == "kelly_llm")
    assert listed["benchmark"] == benchmark_stem and llm["comparable"] is True

    data = client.get("/api/v1/backtest/compare", params={"runs": llm["stem"]}).json()["data"]
    result = data["comparisons"][0]
    assert result["months"] == 24
    assert result["return_difference"]["mean_annual"] == pytest.approx(0.024)
    assert result["spanning"]["alpha_monthly"] == pytest.approx(0.002)
    assert "spanning_alpha" in data["formulas"]

    assert client.put("/api/v1/backtest/benchmark", json={"stem": llm["stem"]}).status_code == 400
    assert client.put("/api/v1/backtest/benchmark", json={"stem": "nope"}).status_code == 404
