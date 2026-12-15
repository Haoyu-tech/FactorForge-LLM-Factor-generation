"""The factor archive keeps admitted factors and near-passes across runs."""
from quantaalpha.pipeline.evolution.trajectory import RoundPhase
from quantaalpha.research.factor_archive import (
    FactorArchive, archive_path, entry_to_trajectory, expression_key,
)
from quantaalpha.research.trial_ledger import admission_scope


def entry(expression, t, admitted=False, **extra):
    return {
        "expression": expression, "name": f"f_{abs(hash(expression)) % 1000}",
        "admission": {"t_stat": t, "bar": 3.0, "n": 5, "admitted": admitted},
        "backtest_metrics": {"evolution_score": 55.0, "evolution_score_coverage": 1.0, "RankIC": 0.03},
        **extra,
    }


def test_only_admitted_and_near_pass_factors_enter(tmp_path):
    archive = FactorArchive(tmp_path / "a.json")
    assert archive.offer(entry("A", 2.4)) is False
    assert archive.offer(entry("B", -2.6)) is True          # near-pass on |t|
    assert archive.offer(entry("C", 3.4, admitted=True)) is True
    assert [e["expression"] for e in archive.entries()] == ["C", "B"]
    # A second process sees the same file.
    assert len(FactorArchive(tmp_path / "a.json").entries()) == 2


def test_ranking_puts_admitted_first_then_absolute_t(tmp_path):
    archive = FactorArchive(tmp_path / "a.json")
    for expression, t, admitted in (("N1", 2.9, False), ("A1", 3.1, True), ("N2", -2.95, False), ("A2", -4.0, True)):
        archive.offer(entry(expression, t, admitted))
    assert [e["expression"] for e in archive.entries()] == ["A2", "A1", "N2", "N1"]


def test_capacity_drops_the_weakest_near_pass_never_an_admitted_factor(tmp_path):
    archive = FactorArchive(tmp_path / "a.json", capacity=3)
    archive.offer(entry("A1", 3.2, True))
    archive.offer(entry("N1", 2.7))
    archive.offer(entry("N2", 2.6))
    assert archive.offer(entry("N3", 2.55)) is False        # weaker than everything kept
    assert archive.offer(entry("N4", 2.8)) is True          # displaces N2
    assert [e["expression"] for e in archive.entries()] == ["A1", "N4", "N1"]
    for name in ("A2", "A3", "A4"):
        assert archive.offer(entry(name, 3.5, True)) is True
    kept = [e["expression"] for e in archive.entries()]
    assert sorted(kept) == ["A1", "A2", "A3", "A4"]         # over capacity, all admitted


def test_same_expression_updates_one_entry_and_keeps_its_history(tmp_path):
    archive = FactorArchive(tmp_path / "a.json")
    archive.offer(entry("RANK($close / $open)", 2.55))
    archive.mark_refined("RANK($close/$open)")
    archive.offer(entry("RANK($close/$open)", 2.6))
    (only,) = archive.entries()
    assert only["admission"]["t_stat"] == 2.6 and only["refined"] == 1
    assert expression_key("RANK($close / $open)") == expression_key("RANK($close/$open)")


def test_an_admission_is_not_revoked_by_a_later_failed_retest(tmp_path):
    archive = FactorArchive(tmp_path / "a.json")
    archive.offer(entry("A", 3.3, True))
    archive.offer({**entry("A", 3.3, False), "admission": {"t_stat": 3.3, "bar": 3.6, "n": 150, "admitted": False}})
    (only,) = archive.entries()
    assert only["admission"]["admitted"] is True and only["admission"]["n"] == 5


def test_refinement_targets_prefer_the_least_refined_then_rank(tmp_path):
    archive = FactorArchive(tmp_path / "a.json")
    archive.offer(entry("A", 3.5, True))
    archive.offer(entry("B", 2.9))
    archive.offer(entry("C", 2.6))
    archive.mark_refined("A")
    assert [e["expression"] for e in archive.refinement_targets(2)] == ["B", "C"]
    archive.mark_refined("B")
    archive.mark_refined("C")
    assert [e["expression"] for e in archive.refinement_targets(2)] == ["A", "B"]
    assert archive.refinement_targets(0) == []


def test_annotate_adds_feedback_to_an_existing_entry(tmp_path):
    archive = FactorArchive(tmp_path / "a.json")
    archive.offer(entry("A", 2.5))
    archive.annotate("A", feedback="Turnover is too high.")
    archive.annotate("missing", feedback="ignored")
    assert archive.entries()[0]["feedback"] == "Turnover is too high."


def test_corrupt_file_is_kept_aside_and_the_archive_restarts(tmp_path):
    path = tmp_path / "a.json"
    path.write_text("{broken", encoding="utf-8")
    archive = FactorArchive(path)
    assert archive.entries() == []
    archive.offer(entry("A", 2.5))
    assert len(archive.entries()) == 1
    assert any(p.name.startswith("a.json.corrupt") for p in tmp_path.iterdir())


def test_entry_becomes_a_seed_trajectory_with_its_admission_result(tmp_path):
    record = entry("RANK($close)", 2.7, hypothesis="Reversal", feedback="Weak in small caps",
                   source={"experiment_id": "exp_1", "trajectory_id": "abc"})
    archive = FactorArchive(tmp_path / "a.json")
    archive.offer(record)
    trajectory = entry_to_trajectory(archive.entries()[0], slot=2)
    assert trajectory.is_successful() and trajectory.phase == RoundPhase.ORIGINAL
    assert trajectory.direction_id == 1002 and trajectory.round_idx == -1
    assert trajectory.factors[0]["expression"] == "RANK($close)"
    assert trajectory.extra_info["seed_from"] == "exp_1"
    assert trajectory.extra_info["admission"]["t_stat"] == 2.7
    assert trajectory.extra_info["archive_expression"] == "RANK($close)"
    assert trajectory.planning_direction_ids() == []
    assert trajectory.trajectory_id.startswith("archive_")


def test_archive_path_is_scoped(tmp_path):
    env = {"MARKET_MODE": "us", "QLIB_MARKET": "sp500",
           "TRAIN_START_DATE": "1987-01-01", "VALID_END_DATE": "2014-12-31"}
    path = archive_path(tmp_path, admission_scope(env))
    assert path == tmp_path / "archive" / "archive_us_sp500_198701_201412.json"
