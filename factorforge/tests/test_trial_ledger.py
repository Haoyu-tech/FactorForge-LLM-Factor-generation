"""The trial ledger counts every candidate factor once, across runs and processes."""
from multiprocessing import Process

from quantaalpha.research.trial_ledger import (
    TrialLedger, admission_scope, ledger_path, scope_key,
)

ENV = {
    "MARKET_MODE": "us", "QLIB_MARKET": "crsp_all_p5",
    "TRAIN_START_DATE": "1987-01-01", "VALID_END_DATE": "2014-12-31",
}


def test_scope_key_names_market_universe_and_sample():
    assert scope_key(admission_scope(ENV)) == "us_crsp_all_p5_198701_201412"
    other = scope_key(admission_scope({**ENV, "QLIB_MARKET": "sp500"}))
    assert other == "us_sp500_198701_201412"


def test_scopes_use_separate_files(tmp_path):
    a = ledger_path(tmp_path, admission_scope(ENV))
    b = ledger_path(tmp_path, admission_scope({**ENV, "VALID_END_DATE": "2016-12-31"}))
    assert a != b and a.parent == tmp_path / "ledger"
    TrialLedger(a).record({"outcome": "code_failed"})
    assert TrialLedger(a).count() == 1 and TrialLedger(b).count() == 0


def test_record_numbers_trials_and_passes_the_count_to_decide(tmp_path):
    ledger = TrialLedger(tmp_path / "trials.jsonl")
    first = ledger.record({"outcome": "gate_rejected", "expression": "A"})
    seen = []

    def decide(n):
        seen.append(n)
        return {"bar": 3.0, "admitted": True}

    second = ledger.record({"outcome": "tested", "expression": "B"}, decide=decide)
    assert (first["n"], second["n"], seen) == (1, 2, [2])
    stored = ledger.read()
    assert stored[1]["admitted"] is True and stored[1]["bar"] == 3.0
    assert "recorded_at" in stored[0]


def test_unreadable_lines_are_still_counted(tmp_path):
    path = tmp_path / "trials.jsonl"
    ledger = TrialLedger(path)
    ledger.record({"outcome": "tested"})
    with open(path, "a", encoding="utf-8") as handle:
        handle.write("{not json\n")
    assert ledger.count() == 2
    assert len(ledger.read()) == 1
    assert ledger.record({"outcome": "tested"})["n"] == 3


def test_summary_separates_one_run_from_the_scope(tmp_path):
    ledger = TrialLedger(tmp_path / "trials.jsonl")
    ledger.record({"experiment_id": "exp_a", "outcome": "gate_rejected"})
    ledger.record({"experiment_id": "exp_a", "outcome": "tested", "admitted": True})
    ledger.record({"experiment_id": "exp_a", "outcome": "tested", "admitted": False})
    ledger.record({"experiment_id": "exp_b", "outcome": "untested"})
    run = ledger.summary("exp_a")
    assert run["tried"] == 3 and run["tested"] == 2 and run["admitted"] == 1
    assert run["byOutcome"] == {"gate_rejected": 1, "tested": 2}
    assert run["cumulativeTrials"] == 4
    everything = ledger.summary()
    assert everything["tried"] == 4 and everything["admitted"] == 1


def _write_many(path, worker):
    ledger = TrialLedger(path)
    for i in range(25):
        ledger.record({"outcome": "tested", "worker": worker, "i": i})


def test_concurrent_writers_never_lose_or_repeat_a_count(tmp_path):
    path = tmp_path / "trials.jsonl"
    workers = [Process(target=_write_many, args=(path, w)) for w in range(8)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    rows = TrialLedger(path).read()
    assert sorted(row["n"] for row in rows) == list(range(1, 201))
