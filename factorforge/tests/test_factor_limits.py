"""One set of factor limits, read from the `factor` section of experiment.yaml.

Before the 2026-12-09 prompt audit the prompt promised "≤ 250 characters" and
"2-3 factors", the gate enforced 300 characters, the feedback step warned at
300, and `factor.complexity` / `factor.factors_per_hypothesis` in
experiment.yaml were read by nothing.
"""
import json
from types import SimpleNamespace

import pandas as pd

from quantaalpha.factors.limits import FactorLimits


def test_limits_come_from_the_factor_section_of_the_run_config():
    run_cfg = {"factor": {
        "factors_per_hypothesis": 2,
        "complexity": {"symbol_length_threshold": 200, "base_features_threshold": 5,
                       "free_args_ratio_threshold": 0.4},
    }}
    assert FactorLimits.from_run_config(run_cfg) == FactorLimits(
        symbol_length=200, base_features=5, free_args_ratio=0.4, factors_per_hypothesis=2,
    )


def test_missing_values_keep_the_defaults():
    assert FactorLimits.from_run_config({}) == FactorLimits()
    assert FactorLimits.from_run_config({"factor": {"complexity": {"symbol_length_threshold": 180}}}) \
        == FactorLimits(symbol_length=180)


def test_limits_survive_the_trip_to_parallel_workers():
    limits = FactorLimits(symbol_length=150, base_features=4, free_args_ratio=0.3, factors_per_hypothesis=2)
    assert FactorLimits.from_dict(json.loads(json.dumps(limits.to_dict()))) == limits
    assert FactorLimits.from_dict(None) == FactorLimits()


def test_the_run_passes_the_limits_with_the_quality_gate_settings():
    from quantaalpha.pipeline.factor_mining import quality_gate_settings

    run_cfg = {"quality_gate": {"consistency_enabled": False},
               "factor": {"factors_per_hypothesis": 1, "complexity": {"symbol_length_threshold": 200}}}
    settings = quality_gate_settings(run_cfg)
    assert settings["consistency_enabled"] is False
    assert FactorLimits.from_dict(settings["factor_limits"]) == FactorLimits.from_run_config(run_cfg)


def test_feedback_warns_and_states_limits_at_the_configured_values(monkeypatch):
    from quantaalpha.factors import feedback
    from quantaalpha.factors.coder.factor import FactorTask

    prompts = []

    class Backend:
        def build_messages_and_create_chat_completion(self, user_prompt, system_prompt="", **_):
            prompts.append({"system": system_prompt, "user": user_prompt})
            return json.dumps({"Observations": "o", "Replace Best Result": "no"})

    monkeypatch.setattr(feedback, "APIBackend", Backend)
    expression = "RANK(TS_MEAN($return, 20)) - RANK(TS_STD($return, 60))"  # 54 characters
    task = FactorTask(factor_name="Long", factor_description="d", factor_formulation="f",
                      factor_expression=expression, variables={})
    experiment = SimpleNamespace(result=pd.Series({"IC": 0.01}), sub_tasks=[task], based_experiments=[])
    summarizer = feedback.AlphaAgentQlibFactorHypothesisExperiment2Feedback(
        SimpleNamespace(get_scenario_all_desc=lambda *a, **k: "Scenario.")
    )
    summarizer.limits = FactorLimits(symbol_length=40, base_features=3)

    summarizer.generate_feedback(experiment, SimpleNamespace(hypothesis="h"), trace=None)

    assert "Symbol length (54) exceeds threshold (40)" in prompts[0]["user"]
    assert "exceeding 40 characters" in prompts[0]["system"]
    assert "(> 3)" in prompts[0]["system"]
    assert "250" not in prompts[0]["system"]
