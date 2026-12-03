"""Crossover elitism: the pool's best trajectories stay eligible as parents."""
from quantaalpha.pipeline.evolution.controller import EvolutionConfig, EvolutionController
from quantaalpha.pipeline.evolution.trajectory import RoundPhase, StrategyTrajectory

# Round-best and runner-up scores of log/exp_20261121_181720 (rounds 0-9).
SCORES = [
    (44.5, 43.8), (50.8, 39.6), (44.6, 42.6), (44.1, 40.0), (55.4, 51.4),
    (40.1, 39.0), (57.9, 43.3), (37.7, 36.0), (53.7, 53.1), (45.2, 44.0),
]


def _phase(round_idx, mutation_enabled=True):
    if round_idx == 0:
        return RoundPhase.ORIGINAL
    if not mutation_enabled:
        return RoundPhase.CROSSOVER
    return RoundPhase.MUTATION if round_idx % 2 else RoundPhase.CROSSOVER


def _add(pool, round_idx, slot, score, phase, parents=()):
    trajectory = StrategyTrajectory(
        trajectory_id=f"r{round_idx}_{slot}",
        direction_id=slot,
        round_idx=round_idx,
        phase=phase,
        backtest_metrics={"evolution_score": score, "evolution_score_coverage": 1.0},
        parent_ids=list(parents),
    )
    pool.add(trajectory)
    return trajectory


def _controller(mutation_enabled=True, **overrides):
    config = EvolutionConfig(num_directions=2, mutation_enabled=mutation_enabled, **overrides)
    controller = EvolutionController(config)
    for round_idx, scores in enumerate(SCORES):
        phase = _phase(round_idx, mutation_enabled)
        # Natural lineage: parents come only from the previous one or two rounds.
        parents = [t.trajectory_id for t in controller.pool.get_all()
                   if round_idx - 2 <= t.round_idx < round_idx]
        for slot, score in enumerate(scores):
            _add(controller.pool, round_idx, slot, score, phase, parents if round_idx else ())
    return controller


def _ids(candidates):
    return [t.trajectory_id for t in candidates]


def test_best_old_trajectory_returns_as_crossover_parent():
    candidates = _ids(_controller()._get_crossover_candidates())
    # Recent window (mutation round 9 + crossover round 8) plus the two elites.
    assert set(candidates) == {"r9_0", "r9_1", "r8_0", "r8_1", "r6_0", "r4_0"}
    assert len(candidates) == len(set(candidates))


def test_elite_already_in_window_is_not_duplicated():
    controller = _controller()
    _add(controller.pool, 10, 0, 60.0, RoundPhase.CROSSOVER, ["r9_0", "r8_0"])
    _add(controller.pool, 10, 1, 41.0, RoundPhase.CROSSOVER, ["r9_1", "r8_1"])
    _add(controller.pool, 11, 0, 42.0, RoundPhase.MUTATION, ["r10_0"])
    candidates = _ids(controller._get_crossover_candidates())
    assert candidates.count("r10_0") == 1  # pool best, already in the window
    assert "r6_0" in candidates  # second elite slot
    assert "r4_0" not in candidates  # only k=2 elites


def test_elite_is_capped_after_three_injected_crossover_rounds():
    controller = _controller()
    # r6_0 is injected as a parent in crossover rounds 10, 12 and 14.
    for round_idx in (10, 12, 14):
        _add(controller.pool, round_idx, 0, 45.0, RoundPhase.CROSSOVER, ["r6_0", f"r{round_idx - 1}_0"])
        _add(controller.pool, round_idx + 1, 0, 41.0, RoundPhase.MUTATION, [f"r{round_idx}_0"])
    candidates = _ids(controller._get_crossover_candidates())
    assert "r6_0" not in candidates
    # The next-best uncapped trajectories fill both elite slots.
    assert {"r4_0", "r8_0"} <= set(candidates)


def test_elitism_can_be_disabled():
    candidates = _ids(_controller(elite_size=0)._get_crossover_candidates())
    assert set(candidates) == {"r9_0", "r9_1", "r8_0", "r8_1"}


def test_crossover_only_mode_also_keeps_elites():
    candidates = _ids(_controller(mutation_enabled=False)._get_crossover_candidates())
    assert {"r9_0", "r9_1", "r8_0", "r8_1"} <= set(candidates)
    assert {"r6_0", "r4_0"} <= set(candidates)
