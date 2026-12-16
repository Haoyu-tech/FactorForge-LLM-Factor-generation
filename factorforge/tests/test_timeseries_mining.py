"""Time-series mining: what the LLM sees, how factors are admitted, when a run stops."""
import json

import numpy as np
import pandas as pd
import pytest

from quantaalpha.timeseries import library, mining
from quantaalpha.timeseries.factors import compute_factors

CONFIG = {"symbol": "BTCUSDT", "interval": "1h", "direction": "reversal", "rounds": 2, "factorsPerRound": 2,
          "horizon": 1, "mode": "long_short", "costBps": 0.0,
          "segments": {"train": ["2020-01-01", "2020-08-31"], "valid": ["2020-09-01", "2020-12-31"],
                       "test": ["2021-01-01", "2021-03-31"]}}


def _bars(autocorrelation=0.2):
    index = pd.date_range("2020-01-01", "2021-04-01", freq="h", inclusive="left", name="datetime")
    returns = np.random.default_rng(3).normal(0, 0.005, len(index))
    for i in range(1, len(returns)):
        returns[i] += autocorrelation * returns[i - 1]
    close = 100 * np.exp(np.cumsum(returns))
    open_ = np.r_[100.0, close[:-1]]
    return pd.DataFrame({"open": open_, "high": np.maximum(open_, close), "low": np.minimum(open_, close),
                         "close": close, "volume": 1000.0 + np.arange(len(index)) % 7}, index=index)


def _reply(*expressions):
    return json.dumps({"hypothesis": "h", "factors": [
        {"name": f"f{i}", "expression": e, "rationale": "r"} for i, e in enumerate(expressions)]})


class FakeLLM:
    def __init__(self, *replies):
        self.replies, self.prompts = list(replies), []

    def __call__(self, system, user):
        self.prompts.append(user)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def test_the_test_period_changes_nothing_in_a_run(tmp_path):
    replies = [_reply("$return", "TS_MEAN($return, 5)"), _reply("DELTA($close, 3) / $close", "$volume")]
    bars, changed = _bars(), _bars()
    late = changed.index >= pd.Timestamp("2021-01-01")
    changed.loc[late] *= np.linspace(2, 9, late.sum())[:, None]
    first, second = FakeLLM(*replies), FakeLLM(*replies)
    a = mining.mine(CONFIG, bars, tmp_path / "a", first)
    b = mining.mine(CONFIG, changed, tmp_path / "b", second)
    assert first.prompts == second.prompts and a == b
    strip = lambda folder: [{k: v for k, v in f.items() if k != "created_at"}  # noqa: E731
                            for f in library.load(tmp_path / folder, "BTCUSDT", "1h")]
    assert strip("a") == strip("b")


def test_prompts_carry_results_back_but_never_mention_the_test_period(tmp_path):
    llm = FakeLLM(_reply("$return", "RANK($close)"), _reply("TS_MEAN($volume, 9)"))
    mining.mine(CONFIG, _bars(), tmp_path, llm)
    assert "reversal" in llm.prompts[0]
    assert '"expression": "$return"' in llm.prompts[1] and "valid_net_sharpe" in llm.prompts[1]
    assert "RANK($close): cross-sectional functions" in llm.prompts[1]
    for prompt in llm.prompts:
        assert "2021" not in prompt and "test" not in prompt.lower()


def test_a_real_signal_is_admitted_and_noise_is_not(tmp_path):
    mining.mine({**CONFIG, "rounds": 1}, _bars(), tmp_path, FakeLLM(_reply("$return", "$volume")))
    factors = {f["expression"]: f for f in library.load(tmp_path, "BTCUSDT", "1h")}
    assert factors["$return"]["admitted"]
    assert not factors["$volume"]["admitted"]


def test_a_near_copy_is_rejected_and_a_repeat_is_not_scored(tmp_path):
    llm = FakeLLM(_reply("$return", "$return * 2"), _reply("$return  ", "TS_MEAN($return, 3)"))
    result = mining.mine(CONFIG, _bars(), tmp_path, llm)
    factors = {f["expression"]: f for f in library.load(tmp_path, "BTCUSDT", "1h")}
    assert factors["$return * 2"]["reasons"] == ["correlation"]
    assert result["rounds"][1]["skipped"][0]["reason"] == "already tried"
    assert len(factors) == result["trials"] == 3
    assert len({f["name"] for f in factors.values()}) == 3


def test_every_trial_raises_the_bar_for_factors_already_stored(tmp_path):
    assert library.critical_t(1) == pytest.approx(1.96, abs=0.01)
    assert library.critical_t(100) == pytest.approx(3.48, abs=0.01)
    factor = {"name": "a", "train_ic": {"ic": 0.1, "t_stat": 5}, "valid_ic": {"ic": 0.1, "t_stat": 2.5},
              "valid": {"sharpe_ratio": 1.0}, "max_correlation": 0.0}
    library.save(tmp_path, "BTCUSDT", "1h", [factor])
    assert library.load(tmp_path, "BTCUSDT", "1h")[0]["admitted"]
    library.save(tmp_path, "BTCUSDT", "1h", [factor] * 50)
    assert library.load(tmp_path, "BTCUSDT", "1h")[0]["reasons"] == ["significance"]


@pytest.mark.parametrize("change, reason", [
    ({"valid_ic": {"ic": -0.1, "t_stat": -9}}, "sign"),
    ({"valid": {"sharpe_ratio": -0.1}}, "cost"),
])
def test_unstable_or_unprofitable_factors_are_rejected(change, reason):
    factor = {"train_ic": {"ic": 0.1, "t_stat": 5}, "valid_ic": {"ic": 0.1, "t_stat": 9},
              "valid": {"sharpe_ratio": 1.0}, "max_correlation": 0.0}
    assert library.rejection_reasons(factor, 1) == []
    assert library.rejection_reasons({**factor, **change}, 1) == [reason]


def test_three_failed_rounds_in_a_row_stop_the_run(tmp_path):
    llm = FakeLLM(RuntimeError("401"), "no json", RuntimeError("401"), _reply("$return"))
    with pytest.raises(RuntimeError, match="3 failed rounds in a row: 401"):
        mining.mine({**CONFIG, "rounds": 10}, _bars(), tmp_path, llm)
    assert len(llm.prompts) == 3


def test_a_good_round_resets_the_failure_count(tmp_path):
    llm = FakeLLM(RuntimeError("x"), RuntimeError("x"), _reply("$return"), RuntimeError("x"), RuntimeError("x"))
    assert mining.mine({**CONFIG, "rounds": 5}, _bars(), tmp_path, llm)["finished"]


def test_a_reply_inside_a_code_fence_is_read():
    hypothesis, factors = mining.parse_reply("```json\n" + _reply("$close", "$open", "$low") + "\n```", 2)
    assert hypothesis == "h" and [f["expression"] for f in factors] == ["$close", "$open"]


def test_negative_arguments_work_but_negative_lags_do_not():
    bars = _bars()
    values, skipped = compute_factors(bars, [
        {"name": "clipped", "expression": "MIN(MAX($return * 1000, -4), 4)"},
        {"name": "future", "expression": "DELAY($close, -1)"},
        {"name": "broken", "expression": "NOSUCH($close, 3)"}])
    expected = (bars["close"].pct_change() * 1000).clip(-4, 4)
    np.testing.assert_allclose(values["clipped"].iloc[1:], expected.iloc[1:], rtol=1e-6)
    reasons = {s["name"]: s["reason"] for s in skipped}
    assert set(reasons) == {"future", "broken"}
    assert "NOSUCH" in reasons["broken"]
