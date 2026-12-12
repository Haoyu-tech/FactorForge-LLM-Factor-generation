"""Regression tests for the evolution defects fixed on 2026-12-08.

2 mutation could only explore orthogonally      -> refine / adaptive modes
3 crossover blended parents with fixed weights   -> prompt rule + fixed_weight_blends gate
4 feedback had no baseline                      -> parent baseline passed to feedback
5 crossover saw truncated parents               -> full summaries
6 novelty check compared against an empty zoo  -> zoo built from the market's libraries
7 mutations reused planning directions 0 and 1  -> lineage-based planning direction
8 every run started from nothing                -> seeds from comparable earlier runs
"""
import json
import os
from pathlib import Path

import pandas as pd
import pytest

import quantaalpha.factors.coder  # noqa: F401  (import order: breaks a regulator<->coder cycle)
from quantaalpha.factors.feedback import baseline_comparison
from quantaalpha.factors.regulator.blend import fixed_weight_blends
from quantaalpha.factors.regulator.factor_regulator import FactorRegulator, skeleton
from quantaalpha.factors.regulator import zoo
from quantaalpha.pipeline.evolution.controller import EvolutionConfig, EvolutionController
from quantaalpha.pipeline.evolution.crossover import CrossoverOperator
from quantaalpha.pipeline.evolution.seeds import load_seed_trajectories
from quantaalpha.pipeline.evolution.trajectory import RoundPhase, StrategyTrajectory
from quantaalpha.pipeline.factor_mining import _planning_direction
from quantaalpha.utils.round_feedback import load_round_feedback

LONG_EXPR = "RANK(TS_MEAN($close*$volume,5)/(TS_MEAN($close*$volume,20)+1e-8)-1)-RANK(TS_STD(TS_PCTCHANGE($close,1),20))"


def _traj(tid, score, phase=RoundPhase.ORIGINAL, slot=0, round_idx=0, **kw):
    return StrategyTrajectory(
        trajectory_id=tid, direction_id=slot, round_idx=round_idx, phase=phase,
        backtest_metrics={"evolution_score": score, "evolution_score_coverage": 1.0,
                          "annualized_return": 0.05, "information_ratio": 0.8,
                          "max_drawdown": -0.1, "RankIC": 0.01},
        **kw,
    )


def _result(name, net, sharpe=1.0, rank_ic=0.02):
    return pd.DataFrame({"value": pd.Series({
        f"factor.{name}.Rank IC": rank_ic,
        f"factor.{name}.day.long_short.annualized_net_return": net,
        f"factor.{name}.day.long_short.sharpe_ratio": sharpe,
        f"factor.{name}.day.long_short.max_drawdown": -0.12,
        f"factor.{name}.day.decile_monotonicity": 0.6,
        f"factor.{name}.day.long.annualized_net_return": net / 2,
        f"factor.{name}.day.long.average_turnover_per_rebalance": 0.3,
    }, dtype=float)})


# --- 5: parents are passed whole -------------------------------------------

def test_parent_summaries_are_not_truncated():
    feedback = {"observations": "obs " * 400, "hypothesis_evaluation": "eval " * 300,
                "new_hypothesis": "next", "decision": False}
    parent = _traj("p", 50.0, hypothesis="hyp " * 200,
                   factors=[{"name": f"F{i}", "expression": LONG_EXPR} for i in range(5)],
                   feedback_details=feedback)
    summary = parent.to_summary_text()
    crossover = CrossoverOperator()._format_parent_summary(parent, 1)
    for text in (summary, crossover):
        assert "hyp " * 200 in text and "obs " * 400 in text and "eval " * 300 in text
        assert text.count(LONG_EXPR) == 5


# --- 7: mutation explores its parent's planning direction -------------------

def test_mutation_uses_its_parents_planning_direction_not_its_slot():
    controller = EvolutionController(EvolutionConfig(num_directions=3))
    origin = _traj("o2", 60.0, slot=2, extra_info={"planning_direction_ids": [2]})
    cross = _traj("x0", 55.0, RoundPhase.CROSSOVER, slot=0, round_idx=2,
                  extra_info={"planning_direction_ids": [0, 2]})
    directions = ["dir zero", "dir one", "dir two"]

    mutation = controller._task(RoundPhase.MUTATION, 0, [origin])  # slot 0, parent from direction 2
    assert mutation["planning_direction_ids"] == [2]
    assert _planning_direction(mutation, directions) == "dir two"

    child = controller._task(RoundPhase.MUTATION, 1, [cross])
    assert _planning_direction(child, directions) == "dir zero\n\ndir two"

    crossover = controller._task(RoundPhase.CROSSOVER, 0, [origin, cross])
    assert crossover["planning_direction_ids"] == [0, 2]
    assert _planning_direction(crossover, directions) is None
    assert _planning_direction(controller._task(RoundPhase.ORIGINAL, 1, []), directions) == "dir one"


def test_old_pools_fall_back_to_the_original_slot():
    assert _traj("o", 1.0, slot=1).planning_direction_ids() == [1]
    assert _traj("m", 1.0, RoundPhase.MUTATION, slot=1).planning_direction_ids() == []


# --- 4: the feedback step gets the parent's result --------------------------

def test_baseline_is_the_best_parents_best_factor():
    weak = _traj("w", 40.0, extra_info={"best_factor": {"name": "W", "evolution_score": 40.0,
                                                        "metrics": {"Rank IC": 0.01}}})
    strong = _traj("s", 58.0, RoundPhase.MUTATION, round_idx=1,
                   extra_info={"best_factor": {"name": "S", "evolution_score": 58.0,
                                               "metrics": {"day.long_short.annualized_net_return": 0.09}}})
    baseline = EvolutionController._baseline([weak, strong])
    assert (baseline["trajectory_id"], baseline["factor_name"], baseline["round_idx"]) == ("s", "S", 1)
    assert baseline["metrics"] == {"day.long_short.annualized_net_return": 0.09}


def test_baseline_from_an_old_pool_uses_the_summary_metrics():
    baseline = EvolutionController._baseline([_traj("old", 50.0, factors=[{"name": "OLD"}])])
    assert baseline["factor_name"] == "OLD"
    assert baseline["metrics"]["day.long_short.annualized_net_return"] == 0.05
    assert baseline["metrics"]["Rank IC"] == 0.01


def test_feedback_table_compares_this_rounds_best_factor_with_the_parent():
    baseline = {"phase": "mutation", "round_idx": 3, "factor_name": "PARENT",
                "evolution_score": 50.0,
                "metrics": {"day.long_short.annualized_net_return": 0.04, "Rank IC": 0.015}}
    text = baseline_comparison(_result("CHILD", 0.07), baseline)
    assert "this round: CHILD" in text and "parent: PARENT (mutation round 3)" in text
    row = next(line for line in text.splitlines() if line.startswith("day.long_short.annualized_net_return"))
    assert row.split()[1:] == ["0.07", "0.04", "0.03"]
    assert baseline_comparison(_result("CHILD", 0.07), None) == ""


def test_trajectory_records_baseline_lineage_and_best_factor():
    controller = EvolutionController(EvolutionConfig(num_directions=2))
    parent = _traj("p", 50.0, slot=1, extra_info={"planning_direction_ids": [1]})
    task = controller._task(RoundPhase.MUTATION, 0, [parent], mutation_mode="refine")
    task["parent_trajectories"] = []  # what a parallel worker hands back

    class Exp:
        sub_tasks, result = [], _result("CHILD", 0.06)

    trajectory = controller.create_trajectory_from_loop_result(task, None, Exp(), None)
    assert trajectory.parent_ids == ["p"]
    assert trajectory.extra_info["planning_direction_ids"] == [1]
    assert trajectory.extra_info["mutation_mode"] == "refine"
    assert trajectory.extra_info["baseline"]["trajectory_id"] == "p"
    assert "metrics" not in trajectory.extra_info["baseline"]
    assert trajectory.extra_info["best_factor"]["name"] == "CHILD"
    json.dumps(trajectory.to_dict())  # the pool file must stay serializable


def test_feedback_prompt_states_the_baseline_or_its_absence():
    from jinja2 import Environment, StrictUndefined
    from quantaalpha.factors.feedback import qa_feedback_prompts
    template = Environment(undefined=StrictUndefined).from_string(
        qa_feedback_prompts["factor_feedback_generation"]["user"])
    args = dict(hypothesis_text="h", task_details=[], combined_result="r")
    assert "TABLE" in template.render(**args, baseline_comparison="TABLE")
    assert "Parent baseline: none" in template.render(**args, baseline_comparison="")


# --- 2: mutation can refine ---------------------------------------------------

@pytest.mark.parametrize("mode,score,expected", [
    ("adaptive", 60.0, "refine"), ("adaptive", 30.0, "orthogonal"),
    ("refine", 30.0, "refine"), ("orthogonal", 60.0, "orthogonal"),
])
def test_mutation_mode(mode, score, expected):
    controller = EvolutionController(EvolutionConfig(num_directions=2, mutation_mode=mode))
    for i, s in enumerate((40.0, 50.0)):
        controller.pool.add(_traj(f"t{i}", s, slot=i))
    parent = _traj("parent", score)
    controller.pool.add(parent)
    assert controller._mutation_mode_for(parent) == expected


def test_refine_prompt_asks_to_keep_the_mechanism():
    from quantaalpha.pipeline.evolution.mutation import MutationOperator
    prompts = MutationOperator().refine_prompts
    assert "Keeps the parent's economic mechanism" in prompts["system"]
    prompts["user"].format(parent_hypothesis="h", parent_factors="f", parent_metrics="m", parent_feedback="x")


# --- 3: unequal fixed-weight blends -----------------------------------------

@pytest.mark.parametrize("expression,flagged", [
    ("0.6*RANK($close)+0.4*RANK($volume)", True),
    ("-0.5*ZSCORE($close)+ZSCORE($volume)", True),
    ("TS_SUM(LOG(1+$return)-2*LOG($close/$open),20)", True),
    ("RANK($close)+RANK($volume)", False),
    ("(RANK($close)+RANK($volume))/2", False),
    ("RANK($close)-0.5", False),
    ("-RANK($close)+RANK($volume)", False),
    ("RANK(TS_MEAN($return,20))", False),
])
def test_fixed_weight_blends(expression, flagged):
    assert bool(fixed_weight_blends(expression)) is flagged


# --- 6: novelty check against known factors ---------------------------------

def _regulator(tmp_path, expressions):
    path = tmp_path / "zoo.csv"
    pd.DataFrame({"factor_name": [f"z{i}" for i in range(len(expressions))],
                  "factor_expression": expressions}).to_csv(path, index=False)
    return FactorRegulator(factor_zoo_path=str(path))


def test_parameter_tweak_or_rank_wrapper_is_a_duplicate(tmp_path):
    regulator = _regulator(tmp_path, ["$close/(TS_MAX($close,252)+1e-8)"])
    for candidate in ("RANK($close / (TS_MAX($close, 126) + 1e-8))", "ZSCORE($close/(TS_MAX($close,252)+1e-8))"):
        ok, result = regulator.evaluate(candidate)
        assert ok and regulator.is_duplicate(result) and not regulator.is_expression_acceptable(result)
    assert skeleton("RANK(RANK(x)+1)") == "RANK(x)+#"  # inner RANK kept: not an outer wrapper


def test_copying_most_of_a_known_factor_is_a_duplicate_but_sharing_a_block_is_not(tmp_path):
    regulator = _regulator(tmp_path, [LONG_EXPR])
    ok, copied = regulator.evaluate("TS_MEAN(" + LONG_EXPR + ", 5)")  # a smoothed copy
    assert ok and copied["copied_share"] >= 0.9 and regulator.is_duplicate(copied)
    ok, shared = regulator.evaluate(
        "RANK(TS_MEAN($close*$volume,5)/(TS_MEAN($close*$volume,20)+1e-8)-1)*SIGN(TS_CORR($close,$volume,60))"
        "*TS_RANK($return,120)/(TS_STD($return,250)+1e-8)")
    assert ok and shared["duplicated_subtree_size"] > 8 and not regulator.is_duplicate(shared)


def test_empty_zoo_flags_nothing():
    regulator = FactorRegulator()
    ok, result = regulator.evaluate(LONG_EXPR)
    assert ok and not regulator.is_duplicate(result)


def _library(factorlib, name, market, factors, valid=("2011-01-01", "2014-12-31")):
    factorlib.mkdir(parents=True, exist_ok=True)
    (factorlib / name).write_text(json.dumps({
        "metadata": {"market_mode": "us", "market": market,
                     "split_windows": {"valid": list(valid)}},
        "factors": {f"id{i}": {"factor_name": n, "factor_expression": e}
                    for i, (n, e) in enumerate(factors)},
    }))


def test_run_zoo_holds_the_markets_factors_and_grows_each_round(tmp_path, monkeypatch):
    from quantaalpha.factors.coder.config import FACTOR_COSTEER_SETTINGS
    monkeypatch.setattr(FACTOR_COSTEER_SETTINGS, "factor_zoo_path", None)
    monkeypatch.delenv(zoo.ZOO_ENV, raising=False)
    factorlib = tmp_path / "factorlib"
    _library(factorlib, "all_factors_library_us_sp500_a.json", "sp500", [("A", "RANK($close)"), ("A2", "RANK( $close )")])
    _library(factorlib, "all_factors_library_us_crsp_all_b.json", "crsp_all", [("B", "RANK($volume)")])
    scope = {"market_mode": "us", "market": "sp500", "valid": [None, None]}
    path = zoo.build_run_zoo(tmp_path, factorlib, scope)
    assert pd.read_csv(path)["factor_name"].tolist() == ["A"]  # other market and the respaced copy excluded
    assert zoo.append_factors(path, [{"name": "C", "expression": "RANK($open)"}, {"name": "A3", "expression": "RANK($close)"}]) == 1
    zoo.activate(path)
    assert FACTOR_COSTEER_SETTINGS.factor_zoo_path == str(path) and os.environ[zoo.ZOO_ENV] == str(path)
    assert FactorRegulator(factor_zoo_path=str(path)).alphazoo.shape == (2, 2)


# --- 8: seeds from comparable earlier runs ----------------------------------

def _pool_file(run, scores):
    run.mkdir(parents=True)
    (run / "trajectory_pool.json").write_text(json.dumps({"trajectories": {
        f"{run.name}_{i}": _traj(f"{run.name}_{i}", s, slot=i).to_dict() for i, s in enumerate(scores)
    }}))


def test_seeds_come_only_from_comparable_runs_after_the_last_data_rebuild(tmp_path):
    log, factorlib, data = tmp_path / "log", tmp_path / "factorlib", tmp_path / "qlib"
    (data / "calendars").mkdir(parents=True)
    (data / "calendars" / "day.txt").write_text("2011-01-03\n")
    rebuilt = pd.Timestamp("2026-12-01 00:00").timestamp()
    os.utime(data / "calendars" / "day.txt", (rebuilt, rebuilt))

    _pool_file(log / "exp_20261205_090000", [70.0, 45.0])   # eligible
    _pool_file(log / "exp_20261206_090000", [65.0])         # eligible
    _pool_file(log / "exp_20261120_090000", [90.0])         # before the data rebuild
    _pool_file(log / "exp_20261207_090000", [95.0])         # other validation window
    _pool_file(log / "exp_20261208_090000", [99.0])         # the current run
    for run, valid in (("exp_20261205_090000", None), ("exp_20261206_090000", None),
                       ("exp_20261120_090000", None), ("exp_20261207_090000", ("2012-01-01", "2015-12-31")),
                       ("exp_20261208_090000", None)):
        _library(factorlib, f"all_factors_library_us_sp500_{run}.json", "sp500", [("F", "RANK($close)")],
                 **({"valid": valid} if valid else {}))

    scope = {"market_mode": "us", "market": "sp500", "valid": ["2011-01-01", "2014-12-31"]}
    seeds = load_seed_trajectories(log, factorlib, "exp_20261208_090000", top_n=2, scope=scope, data_dir=str(data))
    assert [s.get_evolution_score() for s in seeds] == [70.0, 65.0]
    assert [s.extra_info["seed_from"] for s in seeds] == ["exp_20261205_090000", "exp_20261206_090000"]
    assert all(s.round_idx == -1 and s.direction_id >= 1000 for s in seeds)

    controller = EvolutionController(EvolutionConfig(num_directions=2, elite_size=1))
    controller.pool.add(_traj("own", 50.0))
    controller.add_seed_trajectories(seeds)
    assert [t.trajectory_id for t in controller._get_elite_candidates()] == [seeds[0].trajectory_id]
    assert [t.trajectory_id for t in controller.pool.get_all()] == ["own"]  # seeds never join the pool


# --- the round history shows what each round was judged against ------------

def test_round_feedback_exposes_baseline_and_mutation_mode(tmp_path):
    child = _traj("c", 55.0, RoundPhase.MUTATION, round_idx=1, extra_info={
        "mutation_mode": "refine",
        "baseline": {"trajectory_id": "p", "phase": "original", "round_idx": 0,
                     "seed_from": None, "factor_name": "P", "evolution_score": 50.0}})
    (tmp_path / "trajectory_pool.json").write_text(json.dumps({"trajectories": {
        "p": _traj("p", 50.0).to_dict(), "c": child.to_dict()}}))
    rounds = {r["trajectoryId"]: r for r in load_round_feedback(tmp_path)["rounds"]}
    assert rounds["p"]["baseline"] is None and rounds["p"]["mutationMode"] is None
    assert rounds["c"]["baseline"]["roundIdx"] == 0 and rounds["c"]["mutationMode"] == "refine"


# --- end to end through the controller (LLM calls stubbed) ------------------

def test_tasks_carry_lineage_baseline_and_mode_through_the_rounds(monkeypatch):
    import pickle
    from quantaalpha.pipeline.evolution.crossover import CrossoverOperator
    from quantaalpha.pipeline.evolution.mutation import MutationOperator
    from quantaalpha.pipeline.factor_mining import _serialize_task_for_parallel

    modes = []
    monkeypatch.setattr(MutationOperator, "generate_mutation_prompt_suffix",
                        lambda self, parent, mode="orthogonal": modes.append(mode) or f"mutate:{mode}")
    monkeypatch.setattr(CrossoverOperator, "generate_crossover_prompt_suffix", lambda self, parents: "cross")
    controller = EvolutionController(EvolutionConfig(num_directions=2, max_rounds=4, crossover_n=1))
    scores = iter([45.0, 55.0, 50.0, 60.0, 65.0, 52.0])
    seen = []
    while (task := controller.get_next_task()) is not None:
        seen.append(task)
        pickle.dumps(_serialize_task_for_parallel(task))  # parallel workers receive this

        class Exp:
            sub_tasks, result = [], _result(f"F{len(seen)}", 0.01 * len(seen))

        trajectory = controller.create_trajectory_from_loop_result(task, None, Exp(), None)
        trajectory.backtest_metrics["evolution_score"] = next(scores)
        controller.report_task_complete(task, trajectory)

    phases = [(t["phase"].value, t["direction_id"], t["planning_direction_ids"]) for t in seen]
    assert phases[:4] == [("original", 0, [0]), ("original", 1, [1]), ("mutation", 0, [0]), ("mutation", 1, [1])]
    assert [p[0] for p in phases[4:]] == ["crossover", "mutation"] and len(seen) == 6  # stops at max_rounds
    lineage = lambda tid: controller.pool.get(tid).planning_direction_ids()
    crossover_lineage = sorted({d for tid in seen[4]["parent_trajectory_ids"] for d in lineage(tid)})
    assert seen[4]["planning_direction_ids"] == crossover_lineage
    assert seen[5]["planning_direction_ids"] == crossover_lineage  # the crossover child's mutation
    assert seen[0]["baseline"] is None
    assert [t["baseline"]["trajectory_id"] for t in seen[2:4]] == [t["parent_trajectory_ids"][0] for t in seen[2:4]]
    # Round 1: direction 1's original (55) is at the pool median, direction 0's (45) below it.
    assert modes[:2] == ["orthogonal", "refine"]
    crossover = seen[4]
    best_parent = max((t for t in controller.pool.get_all() if t.trajectory_id in crossover["parent_trajectory_ids"]),
                      key=lambda t: t.get_evolution_score())
    assert crossover["baseline"]["trajectory_id"] == best_parent.trajectory_id
