"""Prompts describe the fields a mined factor can actually be computed from.

Mining computes candidates with factor.py on daily_pv.h5, built by
factors/data_template/generate.py. For the CRSP universes that file holds
prices, `$factor`, `$return` (the split-adjusted close-to-close return) and
the Compustat / GICS fields, but no IBES fields, `$ret_total` or `$change`,
which exist only in the Qlib store. The 2026-12-09 audit found prompts that
listed only six price fields, or store fields mining cannot read, and a
backtest path that read `$return` as the total return instead.
"""
import numpy as np
import pandas as pd
import pytest

from quantaalpha.factors import mining_fields as mining_fields_module
from quantaalpha.factors.mining_fields import expression_fields_text, mining_fields


def _write_mining_file(folder, columns):
    index = pd.MultiIndex.from_product(
        [pd.to_datetime(["2014-12-30", "2014-12-31"]), ["10001", "10002"]], names=["datetime", "instrument"],
    )
    pd.DataFrame(1.0, index=index, columns=list(columns)).to_hdf(folder / "daily_pv.h5", key="data")


def test_mining_fields_are_the_columns_of_the_mining_data_file(tmp_path):
    _write_mining_file(tmp_path, ["$open", "$close", "$factor", "$return", "$roa_q"])
    assert mining_fields(tmp_path) == ("$open", "$close", "$factor", "$return", "$roa_q")


@pytest.mark.parametrize("hdf_format", ["fixed", "table"])
def test_mining_fields_when_the_first_row_is_not_the_first_instrument(tmp_path, hdf_format):
    # The oldest instrument need not sort first: BTCUSDT predates AAVEUSDT.
    index = pd.MultiIndex.from_tuples(
        [("2020-01-01", "BTCUSDT"), ("2020-01-02", "AAVEUSDT"), ("2020-01-02", "BTCUSDT")],
        names=["datetime", "instrument"],
    )
    frame = pd.DataFrame(1.0, index=index, columns=["$open", "$close", "$funding_rate"])
    frame.to_hdf(tmp_path / "daily_pv.h5", key="data", format=hdf_format)
    assert mining_fields(tmp_path) == ("$open", "$close", "$funding_rate")


def test_without_a_mining_data_file_only_the_price_fields_are_known(tmp_path):
    assert mining_fields(tmp_path) == ("$open", "$close", "$high", "$low", "$volume", "$return")


def test_the_field_list_describes_return_as_mining_computes_it():
    text = expression_fields_text(("$close", "$factor", "$return", "$roa_q"))
    assert "$return: daily return from the split-adjusted close, $close / DELAY($close, 1) - 1" in text
    assert "$roa_q: return on assets" in text
    assert "$factor" not in text


def test_return_in_a_backtest_is_the_close_to_close_return_mining_uses():
    from quantaalpha.backtest.custom_factor_calculator import CustomFactorCalculator

    index = pd.MultiIndex.from_product(
        [pd.date_range("2014-12-29", periods=3), ["10001"]], names=["datetime", "instrument"],
    )
    # A dividend day: the total return differs from the price change.
    data = pd.DataFrame({"$close": [10.0, 10.5, 10.0], "$ret_total": [np.nan, 0.06, -0.0476]}, index=index)
    result = CustomFactorCalculator(data_df=data).calculate_factor("r", "$return")
    np.testing.assert_allclose(result.to_numpy(), [np.nan, 0.05, 10.0 / 10.5 - 1])


def test_signals_cached_with_the_old_return_definition_are_recomputed():
    from quantaalpha.factors.signal_cache import formula_revision

    assert formula_revision("TS_MEAN($return, 20)") != ""
    assert formula_revision("TS_MEAN($close, 20)") == ""
    # Caches of LOG formulas without $return keep their existing key.
    assert formula_revision("LOG($close)") == "log-natural-v1"


def test_the_scenario_mentions_ibes_only_when_mining_can_read_it(monkeypatch):
    from quantaalpha.factors import experiment, qlib_utils
    from quantaalpha.research import data_feasibility

    monkeypatch.setenv("MARKET_MODE", "us")
    monkeypatch.setenv("DATA_SOURCE", "wrds")
    monkeypatch.setattr(experiment.QlibAlphaAgentScenario, "get_runtime_environment", lambda self: None)
    monkeypatch.setattr(qlib_utils, "get_data_folder_intro", lambda use_local=True: "")
    monkeypatch.setattr(data_feasibility, "store_fields", lambda qlib_dir: ["close", "ibes_sue"])

    monkeypatch.setattr(mining_fields_module, "mining_fields", lambda folder=None: ("$close", "$return"))
    assert "$ibes_sue" not in experiment.QlibAlphaAgentScenario().background

    monkeypatch.setattr(mining_fields_module, "mining_fields",
                        lambda folder=None: ("$close", "$return", "$ibes_sue"))
    assert "$ibes_sue" in experiment.QlibAlphaAgentScenario().background


def test_the_planner_sees_the_fields_mining_can_read(monkeypatch):
    from quantaalpha.pipeline import planning
    from quantaalpha.research import data_feasibility

    monkeypatch.setattr(data_feasibility, "store_fields", lambda qlib_dir: ["close", "ret_total", "roa_q"])
    monkeypatch.setattr(mining_fields_module, "mining_fields", lambda folder=None: ("$close", "$return", "$roa_q"))
    catalog = planning._stored_field_catalog()
    assert "$roa_q: return on assets" in catalog
    assert "$ret_total" not in catalog
