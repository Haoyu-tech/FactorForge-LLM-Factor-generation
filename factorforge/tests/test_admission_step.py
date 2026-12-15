"""The loop's admission bookkeeping: one ledger line per candidate, test, result rows, archive."""
from types import SimpleNamespace

import json

import numpy as np
import pandas as pd
import pytest

from quantaalpha.backtest import admission
from quantaalpha.pipeline import admission_step
from quantaalpha.research.factor_archive import FactorArchive, archive_path
from quantaalpha.research.trial_ledger import TrialLedger, admission_scope, ledger_path

CONTEXT = {"experiment_id": "exp_test", "trajectory_id": "t1", "round": 1, "phase": "mutation"}


@pytest.fixture(autouse=True)
def scope(monkeypatch):
    for key, value in {"MARKET_MODE": "us", "QLIB_MARKET": "testmkt",
                       "TRAIN_START_DATE": "2000-01-01", "VALID_END_DATE": "2006-01-31"}.items():
        monkeypatch.setenv(key, value)
    # The archive is off by default; these tests exercise it, so switch it on.
    monkeypatch.setenv(admission_step.CONFIG_ENV, json.dumps({"archive": {"enabled": True}}))


def test_by_default_the_archive_is_off_and_a_near_pass_needs_t_of_2_5(monkeypatch):
    # The archive waits for a validation score that predicts itself; a
    # near-pass at |t| = 2 is what noise reaches about 4.6% of the time.
    monkeypatch.delenv(admission_step.CONFIG_ENV, raising=False)
    admission_cfg, archive_cfg = admission_step.settings()
    assert archive_cfg["enabled"] is False
    assert admission_cfg["near_pass_t"] == 2.5
    assert admission.decide(2.4, 1.5, n=10)["near_pass"] is False
    assert admission.decide(2.5, 1.5, n=10)["near_pass"] is True


def _sample(months=72, stocks=120):
    rng = np.random.default_rng(5)
    eoms = pd.period_range("2000-01", periods=months, freq="M").to_timestamp(how="end").normalize()
    index = pd.MultiIndex.from_product([eoms, range(1, stocks + 1)], names=["eom", "permno"])
    jkp = pd.DataFrame({f"char_{i}": rng.normal(size=len(index)) for i in range(4)}, index=index)
    jkp["ret_exc_lead1m"] = 0.03 * jkp["char_0"] + rng.normal(size=len(index))
    return admission.Sample(available=True, jkp=jkp, window=(eoms.min(), eoms.max()),
                            source="synthetic", universe="testmkt", signature={"id": "synthetic"})


def _experiment(tmp_path, sample, signals, tasks, with_h5=()):
    """A finished round: ``signals`` maps factor name -> monthly (eom, permno) values."""
    workspace = tmp_path / "ws"
    workspace.mkdir()
    if signals:
        frame = pd.DataFrame(signals).reset_index()
        frame["datetime"] = frame["eom"].map(lambda d: pd.bdate_range(end=d, periods=1)[0])
        frame["instrument"] = "P" + frame["permno"].astype(str)
        panel = frame.set_index(["datetime", "instrument"])[list(signals)]
        panel.columns = pd.MultiIndex.from_product([["feature"], panel.columns])
        panel.to_parquet(workspace / "combined_factors_df.parquet")
    sub_workspaces = []
    for name, _ in tasks:
        path = tmp_path / f"sub_{name}"
        path.mkdir()
        if name in with_h5:
            (path / "result.h5").write_bytes(b"x")
        sub_workspaces.append(SimpleNamespace(workspace_path=path))
    metrics = {}
    for name in signals:
        metrics.update({f"factor.{name}.Rank IC": 0.03, f"factor.{name}.IC": 0.02})
    return SimpleNamespace(
        sub_tasks=[SimpleNamespace(factor_name=name, factor_expression=expr, factor_description=f"{name} desc")
                   for name, expr in tasks],
        sub_workspace_list=sub_workspaces,
        experiment_workspace=SimpleNamespace(workspace_path=workspace),
        result=pd.DataFrame({"value": pd.Series(metrics, dtype=float)}),
    )


def _ledger(tmp_path):
    return TrialLedger(ledger_path(tmp_path, admission_scope()))


def test_every_candidate_gets_exactly_one_outcome(tmp_path):
    sample = _sample()
    rng = np.random.default_rng(9)
    strong = sample.jkp["ret_exc_lead1m"] + rng.normal(size=len(sample.jkp))
    weak = pd.Series(rng.normal(size=len(sample.jkp)), index=sample.jkp.index)
    experiment = _experiment(
        tmp_path, sample, {"strong": strong, "weak": weak},
        tasks=[("strong", "RANK($a)"), ("weak", "RANK($b)"), ("flat", "RANK($c)"), ("broken", "RANK($d)")],
        with_h5=("flat",),
    )
    blocks = admission_step.run_admission(experiment, CONTEXT, hypothesis="H", data_dir=tmp_path,
                                          sample_loader=lambda env, root: sample)
    rows = {row["factor_name"]: row for row in _ledger(tmp_path).read()}
    assert {name: row["outcome"] for name, row in rows.items()} == {
        "strong": "tested", "weak": "tested", "flat": "unusable_values", "broken": "code_failed"}
    assert sorted(row["n"] for row in rows.values()) == [1, 2, 3, 4]
    assert all(row["experiment_id"] == "exp_test" and row["phase"] == "mutation" for row in rows.values())

    strong_block = blocks["strong"]
    assert strong_block["admitted"] is True and strong_block["bar"] == 3.0
    assert strong_block["t_stat"] > 3.0 and strong_block["months"] == 72
    assert strong_block["jkp_count"] == 4 and strong_block["jkp_percentile"] == 1.0
    assert blocks["weak"]["admitted"] is False
    assert blocks["flat"] == {"status": "unusable_values", "n": rows["flat"]["n"], "admitted": False}
    assert experiment.admission is blocks

    # The decision in the ledger is the one made against that line's own N.
    assert rows["strong"]["admitted"] is True and rows["strong"]["bar"] == admission.bonferroni_bar(rows["strong"]["n"])

    result = experiment.result["value"]
    assert result["factor.strong.admission.admitted"] == 1.0
    assert result["factor.strong.admission.t_stat"] == pytest.approx(strong_block["t_stat"])
    assert result["factor.strong.admission.trial_count"] == rows["strong"]["n"]
    assert result["factor.weak.admission.admitted"] == 0.0
    assert result["factor.strong.Rank IC"] == 0.03           # existing rows untouched

    archived = FactorArchive(archive_path(tmp_path, admission_scope())).entries()
    assert [entry["name"] for entry in archived][0] == "strong"
    assert archived[0]["hypothesis"] == "H" and archived[0]["source"]["experiment_id"] == "exp_test"
    assert archived[0]["admission"]["admitted"] is True
    assert strong_block["in_archive"] is True
    if abs(blocks["weak"]["t_stat"]) < 2.0:
        assert blocks["weak"]["in_archive"] is False and len(archived) == 1


def test_unavailable_sample_records_untested_with_the_reason(tmp_path):
    sample = _sample()
    experiment = _experiment(tmp_path, sample, {"f": sample.jkp["char_0"]}, tasks=[("f", "RANK($a)")])
    unavailable = admission.Sample(False, "JKP 153 file not found")
    blocks = admission_step.run_admission(experiment, CONTEXT, data_dir=tmp_path,
                                          sample_loader=lambda env, root: unavailable)
    (row,) = _ledger(tmp_path).read()
    assert row["outcome"] == "untested" and row["reason"] == "JKP 153 file not found"
    assert blocks["f"]["status"] == "untested" and blocks["f"]["admitted"] is False
    assert not any("admission" in key for key in experiment.result.index)


def test_an_error_in_the_test_is_recorded_not_raised(tmp_path):
    sample = _sample()
    experiment = _experiment(tmp_path, sample, {"f": sample.jkp["char_0"]}, tasks=[("f", "RANK($a)")])

    def explode(env, root):
        raise RuntimeError("disk vanished")

    blocks = admission_step.run_admission(experiment, CONTEXT, data_dir=tmp_path, sample_loader=explode)
    (row,) = _ledger(tmp_path).read()
    assert row["outcome"] == "untested" and "disk vanished" in row["reason"]
    assert blocks["f"]["status"] == "untested"


def test_gate_rejections_and_failed_batches_are_counted(tmp_path):
    admission_step.record_gate_rejections(
        [{"name": "a", "expression": "X", "reason": "duplicate"}, {"name": "b", "expression": "Y", "reason": "blend"}],
        CONTEXT, data_dir=tmp_path)
    admission_step.record_gate_rejections([{"name": "c", "expression": "Z", "reason": "r"}], None, data_dir=tmp_path)
    sample = _sample()
    experiment = _experiment(tmp_path, sample, {}, tasks=[("p", "P"), ("q", "Q")], with_h5=("q",))
    admission_step.record_failed_batch(experiment, CONTEXT, "No valid factor data", data_dir=tmp_path)
    rows = _ledger(tmp_path).read()
    assert [(r["factor_name"], r["outcome"]) for r in rows] == [
        ("a", "gate_rejected"), ("b", "gate_rejected"), ("p", "code_failed"), ("q", "unusable_values")]
    assert rows[0]["reason"] == "duplicate" and rows[2]["reason"] == "No valid factor data"


def test_disabled_admission_writes_nothing(tmp_path):
    admission_step.publish_config({"admission": {"enabled": False}})
    sample = _sample()
    experiment = _experiment(tmp_path, sample, {"f": sample.jkp["char_0"]}, tasks=[("f", "RANK($a)")])
    assert admission_step.run_admission(experiment, CONTEXT, data_dir=tmp_path,
                                        sample_loader=lambda env, root: sample) == {}
    admission_step.record_gate_rejections([{"name": "a", "expression": "X"}], CONTEXT, data_dir=tmp_path)
    assert _ledger(tmp_path).count() == 0


def test_feedback_reaches_archived_factors(tmp_path):
    sample = _sample()
    strong = sample.jkp["ret_exc_lead1m"] + np.random.default_rng(2).normal(size=len(sample.jkp))
    experiment = _experiment(tmp_path, sample, {"strong": strong}, tasks=[("strong", "RANK($a)")])
    admission_step.run_admission(experiment, CONTEXT, data_dir=tmp_path, sample_loader=lambda env, root: sample)
    feedback = SimpleNamespace(observations="High turnover.", hypothesis_evaluation="Supported.")
    admission_step.attach_feedback(experiment, feedback, data_dir=tmp_path)
    (entry,) = FactorArchive(archive_path(tmp_path, admission_scope())).entries()
    assert entry["feedback"] == "Observations: High turnover.\nEvaluation: Supported."


def test_a_factor_that_only_repeats_a_jkp_characteristic_is_not_admitted(tmp_path):
    sample = _sample()
    rng = np.random.default_rng(4)
    # Returns are driven by char_0; the factor is a noisy copy of that characteristic.
    strong_sample = admission.Sample(available=True, jkp=sample.jkp.assign(
        ret_exc_lead1m=0.3 * sample.jkp["char_0"] + rng.normal(size=len(sample.jkp))),
        window=sample.window, source="synthetic", universe="testmkt", signature={"id": "strong"})
    copy = strong_sample.jkp["char_0"] + 0.2 * rng.normal(size=len(sample.jkp))
    experiment = _experiment(tmp_path, strong_sample, {"copy": copy}, tasks=[("copy", "RANK($a)")])
    block = admission_step.run_admission(experiment, CONTEXT, data_dir=tmp_path,
                                         sample_loader=lambda env, root: strong_sample)["copy"]
    assert block["clears_bar"] is True and abs(block["t_stat"]) > 3.0
    assert block["clears_jkp_slope"] is False and block["admitted"] is False
    assert block["near_pass"] is True and block["in_archive"] is True     # kept for refinement
    assert experiment.result["value"]["factor.copy.admission.admitted"] == 0.0
    (row,) = _ledger(tmp_path).read()
    assert row["admitted"] is False and row["jkp_slope_bar"] == 1.0

    admission_step.publish_config({"admission": {"jkp_slope_t": 0}})
    other = tmp_path / "off"
    other.mkdir()
    experiment = _experiment(other, strong_sample, {"copy": copy}, tasks=[("copy", "RANK($a)")])
    block = admission_step.run_admission(experiment, CONTEXT, data_dir=other,
                                         sample_loader=lambda env, root: strong_sample)["copy"]
    assert block["admitted"] is True
