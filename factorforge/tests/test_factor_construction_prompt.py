"""What the factor-construction step asks of the LLM, and what it accepts back.

Covers three faults the 2026-12-09 prompt audit found in
``AlphaAgentHypothesis2FactorExpression``:

* The fundamental-field check matched words anywhere in the round's direction,
  which in evolution rounds includes the parents' summaries and feedback, so
  "profitability" in an FF5 (RMW) discussion forced every later factor to use
  an accounting field.
* The prompt listed six price fields while the scenario and the check named
  fields (IBES, Compustat) that the mining data file may not contain.
* The prompt stated complexity limits and a factor count that the code did
  not use.
"""
import json
from types import SimpleNamespace

import pytest

from quantaalpha.factors import proposal
from quantaalpha.factors.limits import FactorLimits
from quantaalpha.pipeline import admission_step

PRICE = ("$open", "$close", "$high", "$low", "$volume", "$return")
FUNDAMENTALS = ("$roa_q", "$operating_profitability_q")

PRICE_FACTOR = "RANK(TS_MEAN($return, 20))"
FUNDAMENTAL_FACTOR = "RANK(TS_MEAN($roa_q, 63))"
PRICE_ONLY_DIRECTION = "12-1 momentum confirmed by relative volume"
FUNDAMENTAL_DIRECTION = "Firms with rising profitability and asset growth"


def _factors(**expressions):
    return {
        name: {"description": "d", "variables": {}, "formulation": "f", "expression": expression}
        for name, expression in expressions.items()
    }


class _Backend:
    def __init__(self, responses, prompts):
        self.responses, self.prompts = responses, prompts

    def build_messages_and_create_chat_completion(self, user_prompt, system_prompt="", **_):
        self.prompts.append({"system": system_prompt, "user": user_prompt})
        return json.dumps(self.responses.pop(0))


def _run(monkeypatch, responses, *, direction, hypothesis="A hypothesis.",
         fields=PRICE + FUNDAMENTALS, limits=None):
    """Run one construction step against canned LLM replies; return (experiment, prompts)."""
    prompts, queue = [], list(responses)
    monkeypatch.setattr(proposal, "APIBackend", lambda: _Backend(queue, prompts))
    monkeypatch.setattr(proposal, "mining_fields", lambda: tuple(fields))
    constructor = proposal.AlphaAgentHypothesis2FactorExpression()
    constructor.research_direction = direction
    if limits is not None:
        constructor.set_limits(limits)
    scen = SimpleNamespace(background="Background.", get_scenario_all_desc=lambda *a, **k: "Scenario.")
    trace = SimpleNamespace(scen=scen, hist=[])
    experiment = constructor._convert_with_history_limit(hypothesis, trace, 1)
    return experiment, prompts


def _names(experiment):
    return [task.factor_name for task in experiment.sub_tasks]


# --- Finding 1: the fundamental-field check reads the human direction only ---

def test_a_hypothesis_mentioning_fundamental_value_does_not_force_accounting_fields(monkeypatch):
    experiment, prompts = _run(
        monkeypatch,
        [_factors(Lottery=PRICE_FACTOR)],
        direction=PRICE_ONLY_DIRECTION,
        hypothesis="Lottery-like stocks are bid above fundamental value, so their profitability-free "
                   "price run-ups reverse.",
    )
    assert _names(experiment) == ["Lottery"]
    assert len(prompts) == 1


def test_a_fundamental_direction_still_rejects_price_only_factors(monkeypatch):
    experiment, prompts = _run(
        monkeypatch,
        [_factors(PriceOnly=PRICE_FACTOR), _factors(Profitability=FUNDAMENTAL_FACTOR)],
        direction=FUNDAMENTAL_DIRECTION,
    )
    assert _names(experiment) == ["Profitability"]
    assert "Direction validation failed" in prompts[1]["user"]


def test_the_loop_gives_the_check_the_planner_direction_not_the_parent_summary():
    from quantaalpha.pipeline.loop import AlphaAgentLoop

    loop = AlphaAgentLoop.__new__(AlphaAgentLoop)
    loop.quality_gate_config = {}
    loop.evolution_phase, loop.trajectory_id, loop.round_idx = "mutation", "t1", 1
    loop.strategy_suffix = "## Parent Strategy Summary\nFeedback: loads on RMW (profitability)."
    constructor, summarizer = proposal.AlphaAgentHypothesis2FactorExpression(), SimpleNamespace()

    loop._configure_round(constructor, summarizer, potential_direction=PRICE_ONLY_DIRECTION)

    assert constructor.research_direction == PRICE_ONLY_DIRECTION
    assert not proposal.fundamental_task(constructor.research_direction)


# --- Finding 2: the prompt and the check use the fields mining can compute ---

def test_the_prompt_lists_the_fields_of_the_mining_data(monkeypatch):
    _, prompts = _run(monkeypatch, [_factors(Momentum=PRICE_FACTOR)], direction=PRICE_ONLY_DIRECTION)
    user = prompts[0]["user"]
    for field in PRICE + FUNDAMENTALS:
        assert field in user
    assert "$roa_q: return on assets" in user
    assert "$ibes" not in user


def test_the_check_names_only_accounting_fields_mining_has(monkeypatch):
    _, prompts = _run(
        monkeypatch,
        [_factors(PriceOnly=PRICE_FACTOR), _factors(Profitability=FUNDAMENTAL_FACTOR)],
        direction=FUNDAMENTAL_DIRECTION,
        fields=PRICE + ("$roa_q",),
    )
    retry = prompts[1]["user"]
    assert "$roa_q" in retry
    assert "$ibes_sue" not in retry and "$atq" not in retry


def test_a_fundamental_direction_is_not_enforced_when_mining_has_no_accounting_fields(monkeypatch):
    experiment, prompts = _run(
        monkeypatch, [_factors(Momentum=PRICE_FACTOR)], direction=FUNDAMENTAL_DIRECTION, fields=PRICE,
    )
    assert _names(experiment) == ["Momentum"]
    assert len(prompts) == 1


# --- Finding 4: the configured limits are the ones stated and enforced ---

def test_the_configured_length_limit_rejects_longer_expressions(monkeypatch):
    long_factor = "RANK(TS_MEAN($return, 20)) - RANK(TS_STD($return, 60))"  # 54 characters
    experiment, prompts = _run(
        monkeypatch,
        [_factors(Long=long_factor), _factors(Short=PRICE_FACTOR)],
        direction=PRICE_ONLY_DIRECTION,
        limits=FactorLimits(symbol_length=40),
    )
    assert _names(experiment) == ["Short"]
    assert "exceeds HARD LIMIT (40 characters)" in prompts[1]["user"]


def test_the_configured_free_argument_limit_is_enforced(monkeypatch):
    # TS_MEAN($return, 20) under RANK: 1 numeric argument of 4 nodes = 25%.
    experiment, prompts = _run(
        monkeypatch,
        [_factors(Windowed=PRICE_FACTOR), _factors(Plain="RANK($return) - RANK($volume)")],
        direction=PRICE_ONLY_DIRECTION,
        limits=FactorLimits(free_args_ratio=0.2),
    )
    assert _names(experiment) == ["Plain"]


def test_the_prompt_states_the_configured_limits(monkeypatch):
    _, prompts = _run(
        monkeypatch, [_factors(Momentum=PRICE_FACTOR)], direction=PRICE_ONLY_DIRECTION,
        limits=FactorLimits(symbol_length=180, base_features=4),
    )
    system = prompts[0]["system"]
    assert "≤ 180 characters" in system
    assert "at most 4 distinct" in system
    assert "250" not in system


def test_the_prompt_asks_for_the_configured_number_of_factors(monkeypatch):
    _, prompts = _run(
        monkeypatch, [_factors(Momentum=PRICE_FACTOR)], direction=PRICE_ONLY_DIRECTION,
        limits=FactorLimits(factors_per_hypothesis=1),
    )
    system = prompts[0]["system"]
    assert "exactly 1 factor" in system
    assert "2-3" not in system


def test_factors_beyond_the_configured_number_are_dropped_and_recorded(monkeypatch):
    recorded = []
    monkeypatch.setattr(admission_step, "record_gate_rejections", lambda rows, context: recorded.extend(rows))
    experiment, _ = _run(
        monkeypatch,
        [_factors(First=PRICE_FACTOR, Second=FUNDAMENTAL_FACTOR)],
        direction=PRICE_ONLY_DIRECTION,
        limits=FactorLimits(factors_per_hypothesis=1),
    )
    assert _names(experiment) == ["First"]
    assert [row["name"] for row in recorded] == ["Second"]
    assert "factors_per_hypothesis" in recorded[0]["reason"]


def test_the_consistency_gate_uses_the_configured_limits():
    constructor = proposal.AlphaAgentHypothesis2FactorExpression(consistency_enabled=True)
    constructor.set_limits(FactorLimits(symbol_length=120, base_features=3, free_args_ratio=0.4))
    checker = constructor.quality_gate.complexity_checker
    assert (checker.symbol_length_threshold, checker.base_features_threshold,
            checker.free_args_ratio_threshold) == (120, 3, 0.4)


def test_the_loop_applies_the_configured_limits_to_construction_and_feedback():
    from quantaalpha.pipeline.loop import AlphaAgentLoop

    limits = FactorLimits(symbol_length=150, base_features=4, free_args_ratio=0.3, factors_per_hypothesis=2)
    loop = AlphaAgentLoop.__new__(AlphaAgentLoop)
    loop.quality_gate_config = {"factor_limits": limits.to_dict()}
    loop.evolution_phase, loop.trajectory_id, loop.round_idx = "original", "t0", 0
    constructor, summarizer = proposal.AlphaAgentHypothesis2FactorExpression(), SimpleNamespace()

    loop._configure_round(constructor, summarizer, potential_direction=PRICE_ONLY_DIRECTION)

    assert constructor.limits == limits and summarizer.limits == limits
    regulator = constructor.factor_regulator
    assert (regulator.symbol_length_threshold, regulator.base_features_threshold) == (150, 4)


def test_a_resumed_session_is_configured_like_a_new_round(monkeypatch):
    """A loop pickled before these fixes has no limits and the old direction; resuming sets both."""
    from quantaalpha.pipeline.loop import AlphaAgentLoop
    from quantaalpha.utils.workflow import LoopBase

    old = AlphaAgentLoop.__new__(AlphaAgentLoop)
    old.quality_gate_config = {}
    old.potential_direction = PRICE_ONLY_DIRECTION
    old.evolution_phase, old.trajectory_id, old.round_idx = "mutation", "t1", 1
    old.factor_constructor = proposal.AlphaAgentHypothesis2FactorExpression()
    old.factor_constructor.research_direction = PRICE_ONLY_DIRECTION + "\nParent: loads on RMW (profitability)."
    del old.factor_constructor.limits
    del old.factor_constructor.factor_regulator.free_args_ratio_threshold
    old.summarizer = SimpleNamespace()
    monkeypatch.setattr(LoopBase, "load", classmethod(lambda cls, path: old))

    loop = AlphaAgentLoop.load("session.pkl")

    assert loop.factor_constructor.research_direction == PRICE_ONLY_DIRECTION
    assert loop.factor_constructor.limits == FactorLimits() and loop.summarizer.limits == FactorLimits()
    assert loop.factor_constructor.factor_regulator.free_args_ratio_threshold == 0.5
