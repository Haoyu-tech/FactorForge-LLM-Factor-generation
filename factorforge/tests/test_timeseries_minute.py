"""Factors built from the minutes inside each bar."""
import numpy as np
import pandas as pd
import pytest

from quantaalpha.timeseries import minute, mining
from quantaalpha.timeseries.factors import compute_factors, formula_problem
from quantaalpha.timeseries.minute import Minutes


def _minutes(days=12, seed=5):
    index = pd.date_range("2020-01-01", periods=days * 1440, freq="min", name="datetime")
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 1e-3, len(index))))
    open_ = np.r_[100.0, close[:-1]]
    return pd.DataFrame({"open": open_, "high": np.maximum(open_, close) * 1.0001, "low": np.minimum(open_, close) * 0.9999,
                         "close": close, "volume": rng.exponential(10, len(index))}, index=index)


def _bars(minutes, freq="1h"):
    return minutes.resample(freq).agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})


def _one(minutes, expression, bars=None):
    values, skipped = compute_factors(_bars(minutes) if bars is None else bars, [{"name": "x", "expression": expression}],
                                      Minutes(frame=minutes))
    assert not skipped, skipped
    return values["x"]


def test_aggregates_match_pandas_groupby():
    m = _minutes()
    m["ret"] = m["close"].pct_change()
    hours = m.groupby(m.index.floor("h"))
    vwap = (m.close * m.volume).groupby(m.index.floor("h")).sum() / hours.volume.sum()
    expected = {
        "M_SUM($volume)": hours.volume.sum(),
        "M_STD($return)": hours.ret.std(ddof=0),
        "M_SUM($volume * ($return > 0)) / M_SUM($volume)":
            (m.volume * (m.ret > 0)).groupby(m.index.floor("h")).sum() / hours.volume.sum(),
        "$close / (M_SUM($close * $volume) / M_SUM($volume)) - 1": hours.close.last() / vwap - 1,
        "M_CORR($close, $volume)": hours[["close", "volume"]].corr().unstack()[("close", "volume")],
        "M_SUM($volume * ($progress > 0.75 && $return < 0))":
            (m.volume * ((m.index.minute >= 45) & (m.ret < 0))).groupby(m.index.floor("h")).sum(),
        "TS_MEAN(M_LAST($close) / M_FIRST($open), 5)": (hours.close.last() / hours.open.first()).rolling(5).mean(),
        "M_MAX(ABS($return))": hours.ret.apply(lambda r: r.abs().max()),
        "M_SKEW($return)": hours.ret.apply(lambda r: ((r - r.mean()) ** 3).mean() / r.std(ddof=0) ** 3),
    }
    frame = m.drop(columns="ret")
    for expression, series in expected.items():
        np.testing.assert_allclose(_one(frame, expression).iloc[5:], series.iloc[5:], rtol=1e-6, atol=1e-12, err_msg=expression)


@pytest.mark.parametrize("freq", ["30min", "4h", "1D"])
def test_every_bar_length_reads_its_own_minutes(freq):
    m = _minutes(days=40)
    bars = _bars(m, freq)
    np.testing.assert_allclose(_one(m, "M_SUM($volume)", bars), bars["volume"], rtol=1e-9)


def test_later_minutes_never_change_earlier_values():
    m = _minutes()
    bars, cut = _bars(m), 200
    changed = m.copy()
    changed.iloc[cut * 60:] *= 3.0
    expression = "TS_MEAN(M_STD($return) * M_CORR($return, $volume), 6)"
    before = _one(m, expression, bars).iloc[:cut]
    np.testing.assert_array_equal(before, _one(changed, expression, _bars(changed)).iloc[:cut])
    np.testing.assert_allclose(before, _one(m.iloc[:cut * 60], expression, bars.iloc[:cut]), rtol=1e-9)


def test_constant_minutes_give_no_skew_or_correlation():
    m = _minutes(days=2)
    m["close"] = 0.1
    fields = Minutes(frame=m).add_fields(_bars(m), [("SKEW", "$close"), ("CORR", "$close, $volume")])
    assert fields[["minute0", "minute1"]].isna().all().all()


@pytest.mark.parametrize("expression, message", [
    ("M_STD(TS_MEAN($return, 5))", "TS_MEAN is not available"),
    ("M_SUM(M_STD($return))", "cannot be nested"),
    ("M_SUM($return > 0 ? $volume : 0)", "instead of using"),
    ("M_MEDIAN($return)", "unknown minute function"),
    ("M_SUM($vwap)", "unknown fields"),
    ("M_SUM($close, $volume)", "wrong number"),
    ("M_SUM($close", "unbalanced"),
    ("M_SUM(__import__('os').system('x') + $close)", "inside M_SUM"),
    ("M_SUM($close.__class__)", "inside M_SUM"),
    ("M_SUM($close ** 99)", "inside M_SUM"),
    ("$minute0 + $close", "fields not in the bar data"),
    ("DELAY(M_SUM($volume), -1)", None),
])
def test_bad_formulas_are_refused_with_a_reason(expression, message):
    m = _minutes()
    values, skipped = compute_factors(_bars(m), [{"name": "x", "expression": expression}], Minutes(frame=m))
    assert values.empty and skipped[0]["expression"] == expression
    if message:
        assert message in formula_problem(expression)


def test_minute_data_must_cover_the_bars_and_must_exist():
    m = _minutes()
    with pytest.raises(ValueError, match="does not cover"):
        Minutes(frame=m.iloc[:-90]).add_fields(_bars(m), [("SUM", "$volume")])
    _, skipped = compute_factors(_bars(m), [{"name": "x", "expression": "M_SUM($volume)"}])
    assert "1-minute data" in skipped[0]["reason"]


def test_minute_instructions_are_only_sent_when_minutes_are_used():
    assert "M_STD" in mining.system_prompt(True) and "M_STD" not in mining.system_prompt(False)
    for use in (True, False):
        assert "<minute>" not in mining.system_prompt(use)
    for name in re_names(mining.MINUTE_PROMPT):
        assert name in minute.AGGREGATES


def re_names(text):
    import re
    return set(re.findall(r"M_([A-Z]+)\(", text))


def test_mining_ignores_minutes_of_the_test_period(tmp_path):
    m = _minutes(days=90)
    changed = m.copy()
    changed.loc["2020-03-01":] *= 5.0
    config = {"symbol": "BTCUSDT", "interval": "1h", "direction": "d", "rounds": 2, "factorsPerRound": 1, "horizon": 1,
              "mode": "long_short", "costBps": 1.0, "useMinutes": True,
              "segments": {"train": ["2020-01-01", "2020-02-09"], "valid": ["2020-02-10", "2020-02-29"],
                           "test": ["2020-03-01", "2020-03-30"]}}
    seen = []
    for number, data in enumerate((m, changed)):
        prompts = []

        def ask(system, user):
            prompts.append(system + user)
            return ('{"factors": [{"name": "v", "expression": "TS_MEAN(M_STD($return), %d)"}]}' % (3 + len(prompts)))

        result = mining.mine(config, _bars(data), tmp_path / str(number), ask, minutes=Minutes(frame=data))
        assert all(entry["names"] for entry in result["rounds"])
        seen.append(prompts)
    assert seen[0] == seen[1] and len(seen[0]) == 2
