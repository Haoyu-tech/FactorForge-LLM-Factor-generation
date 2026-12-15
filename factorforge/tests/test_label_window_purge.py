"""A split is scored only on returns realized inside it.

The daily label at date t is the return from the close of t+1 to the close of
t+2. Scoring validation signals up to the validation end therefore used the
first test-period returns (a Dec 31 signal earned the Jan 2 to Jan 5 return).
"""
import json

import pandas as pd
import pytest

from quantaalpha.backtest.calendar_guard import (
    end_segments_at_realized_labels,
    last_labelled_signal_date,
)

CALENDAR = [
    "2014-12-22", "2014-12-23", "2014-12-24", "2014-12-26", "2014-12-29",
    "2014-12-30", "2014-12-31", "2015-01-02", "2015-01-05", "2015-01-06",
]


def _store(tmp_path, ret_total=False):
    store = tmp_path / "store"
    (store / "calendars").mkdir(parents=True)
    (store / "calendars" / "day.txt").write_text("\n".join(CALENDAR) + "\n")
    instrument = store / "features" / "a"
    instrument.mkdir(parents=True)
    (instrument / "close.day.bin").write_bytes(b"")
    if ret_total:
        (instrument / "ret_total.day.bin").write_bytes(b"")
    return store


def test_the_last_two_sessions_are_not_scored():
    # A Dec 30 signal earns the Dec 31 -> Jan 2 return, a test-period close.
    assert last_labelled_signal_date("2014-12-31", CALENDAR) == "2014-12-29"


def test_an_end_date_on_a_holiday_counts_back_from_the_last_session():
    assert last_labelled_signal_date("2015-01-01", CALENDAR) == "2014-12-29"


def test_a_window_inside_the_label_horizon_is_refused():
    with pytest.raises(ValueError):
        last_labelled_signal_date("2014-12-23", CALENDAR)


def test_mining_segments_stop_where_validation_labels_are_realized():
    segments = {
        "train": ["2010-01-04", "2014-06-30"],
        "valid": ["2014-12-22", "2014-12-31"],
        "test": ["2014-12-22", "2014-12-31"],  # mining maps test onto validation
    }
    end_segments_at_realized_labels(segments, CALENDAR, ("valid", "test"))
    assert segments["valid"] == ["2014-12-22", "2014-12-29"]
    assert segments["test"] == ["2014-12-22", "2014-12-29"]
    assert segments["train"] == ["2010-01-04", "2014-06-30"]


def test_mining_window_ends_where_validation_labels_are_realized(tmp_path, monkeypatch):
    from quantaalpha.factors import runner

    monkeypatch.setenv("QLIB_DATA_DIR", str(_store(tmp_path)))
    monkeypatch.setenv("VALID_START_DATE", "2014-12-22")
    monkeypatch.setenv("VALID_END_DATE", "2014-12-31")
    monkeypatch.delenv("MINING_EVALUATION_SPLIT", raising=False)
    assert runner._mining_evaluation_window() == ("valid", "2014-12-22", "2014-12-29")


def test_lightgbm_mining_config_scores_only_validation_labels(tmp_path, monkeypatch):
    """Qlib must run on validation dates, ending where their labels are realized.

    The workspace used to write its segment changes only when the portfolio
    end needed clamping, so Qlib usually ran the template's test segment.
    """
    import yaml
    from rdagent.scenarios.qlib.experiment.workspace import QlibFBWorkspace as Base
    from quantaalpha.factors.workspace import QlibFBWorkspace

    template = {"task": {"dataset": {"kwargs": {"segments": {
        "train": ["1925-12-31", "1999-12-31"], "valid": ["2000-01-03", "2009-12-31"],
        "test": ["2010-01-04", "2025-12-31"],
    }}}}}
    (tmp_path / "conf_baseline.yaml").write_text(yaml.safe_dump(template))
    monkeypatch.setattr(Base, "before_execute", lambda self: None)
    store = _store(tmp_path)
    for key, value in {
        "QLIB_DATA_DIR": str(store), "TRAIN_START_DATE": "2010-01-04", "TRAIN_END_DATE": "2014-06-30",
        "VALID_START_DATE": "2014-12-22", "VALID_END_DATE": "2014-12-31",
        "TEST_START_DATE": "2015-01-02", "TEST_END_DATE": "2015-01-06",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("MINING_EVALUATION_SPLIT", raising=False)

    workspace = object.__new__(QlibFBWorkspace)
    workspace.workspace_path = tmp_path
    workspace.before_execute()

    written = yaml.safe_load((tmp_path / "conf_baseline.yaml").read_text())
    segments = written["task"]["dataset"]["kwargs"]["segments"]
    assert segments["test"] == ["2014-12-22", "2014-12-29"]
    assert segments["valid"] == ["2014-12-22", "2014-12-29"]
    assert written["port_analysis_config"]["backtest"]["end_time"] <= "2014-12-29"


# ---------------------------------------------------------------- split evaluation


class Scored(Exception):
    """Raised once evaluation hands the signal and returns to the analytics."""


class RecordingD:
    def __init__(self):
        self.calls = []

    def instruments(self, market):
        return market

    def list_instruments(self, _instruments, start_time=None, end_time=None, as_list=False):
        return ["A", "B"]

    def features(self, instruments, fields, start_time=None, end_time=None, freq="day"):
        self.calls.append((list(fields), str(end_time)))
        dates = pd.DatetimeIndex([d for d in CALENDAR if str(start_time) <= d <= str(end_time)])
        index = pd.MultiIndex.from_product([["A", "B"], dates], names=["instrument", "datetime"])
        return pd.DataFrame(0.01, index=index, columns=list(fields))


@pytest.fixture
def recorded(monkeypatch):
    import qlib
    import qlib.data
    from quantaalpha.factors import split_evaluation

    fake = RecordingD()
    monkeypatch.setattr(qlib, "init", lambda **_kwargs: None)
    monkeypatch.setattr(qlib.data, "D", fake)
    monkeypatch.setattr(split_evaluation, "_benchmark_curve", lambda *_args: [{"date": "2014-12-22", "value": 0.0}])
    dates = pd.DatetimeIndex(CALENDAR)
    signal = pd.Series(
        1.0, index=pd.MultiIndex.from_product([dates, ["A", "B"]], names=["datetime", "instrument"])
    )
    monkeypatch.setattr(split_evaluation, "_signal_from_factor", lambda *_args, **_kwargs: signal)
    seen = {}

    def analytics(signal, realized, *_args, **kwargs):
        seen["realized"] = realized
        seen["kwargs"] = kwargs
        raise Scored

    monkeypatch.setattr(split_evaluation, "calculate_industry_aware_analytics", analytics)
    return fake, seen


def _evaluate_valid(tmp_path, store):
    from quantaalpha.factors.split_evaluation import evaluate_factor_split

    library = tmp_path / "all_factors_library_test.json"
    library.write_text(json.dumps({"factors": {"f1": {"factor_expression": "RANK($close)"}}}))
    env = {
        "MARKET_MODE": "us", "QLIB_MARKET": "sp500", "QLIB_DATA_DIR": str(store),
        "VALID_START_DATE": "2014-12-22", "VALID_END_DATE": "2014-12-31", "WRDS_ROOT": "",
    }
    with pytest.raises(Scored):
        evaluate_factor_split(library, "f1", "valid", tmp_path, environment=env)


def test_validation_split_scores_no_return_realized_after_it(tmp_path, recorded):
    fake, seen = recorded
    _evaluate_valid(tmp_path, _store(tmp_path))
    realized_dates = seen["realized"].index.get_level_values("datetime")
    assert realized_dates.max() == pd.Timestamp("2014-12-29")


@pytest.mark.parametrize("ret_total", [False, True])
def test_split_pnl_is_dated_on_the_session_its_return_is_earned(tmp_path, recorded, ret_total):
    # The Dec 29 signal's return is earned on Dec 31; P&L and the
    # Fama-French regression must date it there, not on Dec 29.
    _, seen = recorded
    _evaluate_valid(tmp_path, _store(tmp_path, ret_total=ret_total))
    assert seen["kwargs"]["label_horizon"] == 2
    assert [str(day) for day in seen["kwargs"]["calendar"]] == CALENDAR


def test_us_split_scores_total_returns_when_the_store_has_them(tmp_path, recorded):
    fake, _ = recorded
    _evaluate_valid(tmp_path, _store(tmp_path, ret_total=True))
    requested = [field for fields, _ in fake.calls for field in fields]
    assert "Ref($ret_total, -2)" in requested
    assert not any("$close" in field for field in requested)
