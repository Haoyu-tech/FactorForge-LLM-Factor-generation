"""Mutation rounds refine archived factors of earlier runs instead of only this run's rounds."""
from quantaalpha.pipeline.evolution.controller import EvolutionConfig, EvolutionController
from quantaalpha.pipeline.evolution.trajectory import RoundPhase, StrategyTrajectory
from quantaalpha.research.factor_archive import FactorArchive


def _entry(expression, t, admitted=False, score=60.0):
    return {
        "expression": expression, "name": f"name_{expression}", "hypothesis": f"hyp {expression}",
        "admission": {"t_stat": t, "bar": 3.0, "n": 7, "admitted": admitted, "months": 335,
                      "jkp_percentile": 0.8, "jkp_count": 153, "slope_with_jkp_t": 1.5},
        "backtest_metrics": {"evolution_score": score, "evolution_score_coverage": 1.0},
        "source": {"experiment_id": "exp_old"},
    }


def _archive(tmp_path):
    archive = FactorArchive(tmp_path / "archive.json")
    archive.offer(_entry("A", 3.6, admitted=True, score=70.0))
    archive.offer(_entry("B", 2.8))
    archive.offer(_entry("C", 2.6))
    return archive


def _controller(tmp_path=None, refine_per_round=2, **overrides):
    controller = EvolutionController(EvolutionConfig(num_directions=2, max_rounds=6, **overrides))
    # The mutation prompt needs an LLM; the suffix content is not under test here.
    controller.mutation_op.generate_mutation_prompt_suffix = (
        lambda parent, mode="orthogonal": f"[{mode}] {parent.to_summary_text()}"
    )
    if tmp_path is not None:
        controller.attach_archive(_archive(tmp_path), refine_per_round=refine_per_round)
    for slot, score in enumerate((40.0, 50.0)):
        controller.pool.add(StrategyTrajectory(
            trajectory_id=f"orig_{slot}", direction_id=slot, round_idx=0, phase=RoundPhase.ORIGINAL,
            backtest_metrics={"evolution_score": score, "evolution_score_coverage": 1.0},
        ))
        controller._directions_completed.add(slot)
    controller._current_round, controller._current_phase = 1, RoundPhase.MUTATION
    return controller


def test_mutation_round_adds_archive_refinements_up_to_the_cap(tmp_path):
    controller = _controller(tmp_path)
    tasks = controller.get_all_tasks_for_current_phase()
    parents = [task["parent_trajectory_ids"][0] for task in tasks]
    assert parents[:2] == ["orig_0", "orig_1"] and len(tasks) == 4
    refinements = tasks[2:]
    assert [task["archive_expression"] for task in refinements] == ["A", "B"]
    assert all(task["mutation_mode"] == "refine" for task in refinements)
    assert all(task["strategy_suffix"].startswith("[refine]") for task in refinements)
    assert all("archive_expression" not in task for task in tasks[:2])
    assert len({task["direction_id"] for task in tasks}) == 4


def test_without_an_archive_the_round_is_unchanged():
    tasks = _controller().get_all_tasks_for_current_phase()
    assert [task["parent_trajectory_ids"][0] for task in tasks] == ["orig_0", "orig_1"]
    assert len(_controller(refine_per_round=0).get_all_tasks_for_current_phase()) == 2


def test_refine_cap_of_zero_keeps_archive_entries_as_crossover_parents_only(tmp_path):
    controller = _controller(tmp_path, refine_per_round=0)
    assert len(controller.get_all_tasks_for_current_phase()) == 2
    assert "archive_" in " ".join(t.trajectory_id for t in controller._get_elite_candidates())


def test_archive_entries_are_crossover_elites(tmp_path):
    controller = _controller(tmp_path)
    elites = controller._get_elite_candidates()
    assert elites[0].extra_info["archive_expression"] == "A"   # score 70 beats the pool


def test_completing_a_refinement_is_recorded_and_rotates_targets(tmp_path):
    controller = _controller(tmp_path)
    archive = controller._archive
    for task in controller.get_all_tasks_for_current_phase():
        child = controller.create_trajectory_from_loop_result(task, None, None, None)
        controller.report_task_complete(task, child)
        if task.get("archive_expression"):
            assert child.extra_info["refined_from_archive"] == task["archive_expression"]
    refined = {entry["expression"]: entry["refined"] for entry in archive.entries()}
    assert refined == {"A": 1, "B": 1, "C": 0}
    # Next mutation round starts with the entry not refined yet.
    controller._mutation_targets, controller._current_round = [], 3
    controller.pool.add(StrategyTrajectory(
        trajectory_id="cross_0", direction_id=0, round_idx=2, phase=RoundPhase.CROSSOVER,
        backtest_metrics={"evolution_score": 45.0, "evolution_score_coverage": 1.0},
    ))
    tasks = controller.get_all_tasks_for_current_phase()
    assert [task.get("archive_expression") for task in tasks] == [None, "C", "A"]


def test_sequential_path_issues_the_same_refinements(tmp_path):
    controller = _controller(tmp_path)
    seen = []
    for _ in range(4):
        task = controller.get_next_task()
        seen.append((task["phase"], task.get("archive_expression"), task["mutation_mode"]))
    assert [s[1] for s in seen] == [None, None, "A", "B"]
    assert seen[2][2] == seen[3][2] == "refine"


def test_parent_summary_shows_the_admission_result(tmp_path):
    controller = _controller(tmp_path)
    near_pass = next(t for t in controller._archive_trajectories if t.extra_info["archive_expression"] == "B")
    text = near_pass.to_summary_text()
    assert "Admission test" in text and "2.80" in text and "3.00" in text and "N = 7" in text
    assert "not admitted" in text and "80%" in text and "153" in text
    admitted = next(t for t in controller._archive_trajectories if t.extra_info["archive_expression"] == "A")
    assert "admitted" in admitted.to_summary_text() and "not admitted" not in admitted.to_summary_text()
