"""An archived factor reaches the LLM with its admission test only.

Its stored metrics and the evaluator's feedback come from the four-year
validation score, which barely predicts itself (net Sharpe in 2011-12 against
2013-14: rank correlation 0.22). Refinement must not build on them.
"""
from quantaalpha.pipeline.evolution import crossover as crossover_module
from quantaalpha.pipeline.evolution import mutation as mutation_module
from quantaalpha.pipeline.evolution.crossover import CrossoverOperator
from quantaalpha.pipeline.evolution.mutation import MutationOperator
from quantaalpha.pipeline.evolution.trajectory import RoundPhase, StrategyTrajectory
from quantaalpha.research.factor_archive import entry_to_trajectory

ARCHIVED_METRIC = "0.0412"
ARCHIVED_FEEDBACK = "Turnover too high in 2013"


def _archived():
    return entry_to_trajectory({
        "expression": "RANK($close)", "name": "archived", "hypothesis": "Archived hypothesis",
        "admission": {"t_stat": 2.7, "bar": 3.4, "n": 90, "admitted": False, "months": 335},
        "backtest_metrics": {"RankIC": 0.0412, "evolution_score": 71.0, "evolution_score_coverage": 1.0},
        "feedback": ARCHIVED_FEEDBACK,
    }, 0)


def _own_round():
    return StrategyTrajectory(
        trajectory_id="own", direction_id=0, round_idx=1, phase=RoundPhase.MUTATION,
        hypothesis="Own hypothesis", factors=[{"name": "own_factor", "expression": "$open"}],
        backtest_metrics={"RankIC": 0.0311}, feedback="Own feedback",
    )


def _capture_prompts(monkeypatch, module):
    captured = []

    class Backend:
        def build_messages_and_create_chat_completion(self, user_prompt, system_prompt="", **_):
            captured.append(user_prompt)
            return "{}"

    monkeypatch.setattr(module, "APIBackend", Backend)
    return captured


def _shows_only_the_admission_test(text):
    return ("Admission test" in text and ARCHIVED_METRIC not in text
            and "evolution_score" not in text and ARCHIVED_FEEDBACK not in text)


def test_summary_of_an_archived_factor_shows_only_its_admission_test():
    assert _shows_only_the_admission_test(_archived().to_summary_text())


def test_summary_of_a_round_of_this_run_still_shows_metrics_and_feedback():
    text = _own_round().to_summary_text()
    assert "RankIC=0.0311" in text and "Own feedback" in text


def test_refine_prompt_for_an_archived_factor_shows_only_its_admission_test(monkeypatch):
    captured = _capture_prompts(monkeypatch, mutation_module)
    MutationOperator().generate_mutation(_archived(), mode="refine")
    (prompt,) = captured
    assert _shows_only_the_admission_test(prompt)


def test_crossover_prompt_shows_an_archived_parent_by_its_admission_test(monkeypatch):
    captured = _capture_prompts(monkeypatch, crossover_module)
    CrossoverOperator().generate_crossover([_archived(), _own_round()])
    (prompt,) = captured
    assert "Admission test" in prompt and ARCHIVED_METRIC not in prompt and ARCHIVED_FEEDBACK not in prompt
    assert "0.0311" in prompt and "Own feedback" in prompt
