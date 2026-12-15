import json
from pathlib import Path

import pandas as pd
from jinja2 import Environment, StrictUndefined

from quantaalpha.core.experiment import Experiment
from quantaalpha.core.prompts import Prompts
from quantaalpha.factors.limits import FactorLimits
from quantaalpha.core.proposal import (
    Hypothesis,
    HypothesisExperiment2Feedback,
    HypothesisFeedback,
    Trace,
)
from quantaalpha.log import logger
from quantaalpha.llm.client import APIBackend, robust_json_parse
from quantaalpha.utils import convert2bool

# Max retries for JSON parsing
MAX_JSON_PARSE_RETRIES = 3


def _build_factor_feedback(response_json: dict) -> HypothesisFeedback:
    feedback = HypothesisFeedback(
        observations=response_json.get("Observations", "No observations provided"),
        hypothesis_evaluation=response_json.get("Feedback for Hypothesis", "No feedback provided"),
        new_hypothesis=response_json.get("New Hypothesis", "No new hypothesis provided"),
        reason=response_json.get("Reasoning", "No reasoning provided"),
        decision=convert2bool(response_json.get("Replace Best Result", "no")),
    )
    explanations = response_json.get("Factor Explanations", {})
    feedback.factor_explanations = explanations if isinstance(explanations, dict) else {}
    return feedback


base_feedback_prompts = Prompts(file_path=Path(__file__).parent / "prompts" / "prompts.yaml")
DIRNAME = Path(__file__).absolute().resolve().parent


def _limits(summarizer) -> FactorLimits:
    """The run's factor limits (set by the loop); the defaults outside a run."""
    return getattr(summarizer, "limits", None) or FactorLimits()


def _feedback_system_prompt(prompts, scen, limits: FactorLimits) -> str:
    return (
        Environment(undefined=StrictUndefined)
        .from_string(prompts["factor_feedback_generation"]["system"])
        .render(
            scenario=scen.get_scenario_all_desc(),
            symbol_length_threshold=limits.symbol_length,
            base_features_threshold=limits.base_features,
            free_args_percent=f"{limits.free_args_ratio * 100:.0f}",
        )
    )


def _important_metric_names(index) -> list[str]:
    legacy = {
        "1day.excess_return_without_cost.max_drawdown",
        "1day.excess_return_without_cost.information_ratio",
        "1day.excess_return_without_cost.annualized_return",
        "IC", "ICIR", "Rank IC", "Rank ICIR",
    }
    selected = []
    for raw in index:
        metric = str(raw)
        if (
            metric in legacy
            or ".long." in metric
            or ".short." in metric
            or ".long_short." in metric
            or ".decile_" in metric
            or ".group_" in metric
            or ".asset_pricing." in metric
            or metric.startswith("factor.")
        ):
            selected.append(raw)
    return selected


def _result_frame(result, column_name: str) -> pd.DataFrame:
    frame = pd.DataFrame(result)
    frame.index.name = "metric"
    if len(frame.columns):
        frame = frame.rename(columns={frame.columns[0]: column_name})
    else:
        frame[column_name] = 0.0
    metrics = _important_metric_names(frame.index)
    return frame.loc[metrics] if metrics else frame


def process_results(current_result, sota_result):
    """Expose IC plus net long/short/long-short and decile metrics to the LLM."""
    current_df = _result_frame(current_result, "Current Result")
    if sota_result is None or (isinstance(sota_result, pd.DataFrame) and sota_result.empty):
        return current_df.to_string()

    sota_df = _result_frame(sota_result, "SOTA Result")
    combined = pd.concat([current_df, sota_df], axis=1)
    current = pd.to_numeric(combined.get("Current Result"), errors="coerce")
    sota = pd.to_numeric(combined.get("SOTA Result"), errors="coerce")
    combined[
        "Numerically larger result (interpret metric direction separately)"
    ] = current.gt(sota).map({True: "Current Result", False: "SOTA Result"})
    return combined.to_string()


def _fmt(value) -> str:
    if value is None or (isinstance(value, float) and value != value):
        return "n/a"
    return f"{value:.6g}"


def baseline_comparison(current_result, baseline: dict | None) -> str:
    """This round's best factor next to the parent baseline it has to beat.

    Mutation and crossover tasks carry the best factor of their best parent
    (``EvolutionController._baseline``). The round is represented by its own
    best factor by evolution score, the same rule the controller uses, so the
    two columns describe like for like. Empty when there is no baseline.
    """
    if not baseline or not baseline.get("metrics"):
        return ""
    from quantaalpha.pipeline.evolution.scoring import best_factor

    current = best_factor(current_result)
    if current is None:
        return ""
    parent_metrics = baseline["metrics"]
    names = [n for n in parent_metrics if n in current["metrics"]] or list(parent_metrics)
    origin = f"{baseline.get('phase', '?')} round {baseline.get('round_idx', '?')}"
    if baseline.get("seed_from"):
        origin += f" of {baseline['seed_from']}"
    rows = []
    for name in names:
        now, before = current["metrics"].get(name), parent_metrics.get(name)
        change = now - before if isinstance(now, (int, float)) and isinstance(before, (int, float)) else None
        rows.append((name, _fmt(now), _fmt(before), _fmt(change)))
    header = ("metric", f"this round: {current['name']}", f"parent: {baseline.get('factor_name')} ({origin})", "change")
    widths = [max(len(str(r[i])) for r in rows + [header]) for i in range(4)]
    lines = ["  ".join(str(cell).ljust(widths[i]) for i, cell in enumerate(row)) for row in [header] + rows]
    lines.append(
        f"Evolution score (0-100): this round {_fmt(current['evolution_score'])}, "
        f"parent {_fmt(baseline.get('evolution_score'))}."
    )
    return "\n".join(lines)


class QlibFactorHypothesisExperiment2Feedback(HypothesisExperiment2Feedback):
    def generate_feedback(
        self, exp: Experiment, hypothesis: Hypothesis, trace: Trace, baseline: dict | None = None,
    ) -> HypothesisFeedback:
        """
        Generate feedback for the given experiment and hypothesis.

        Args:
            exp (QlibFactorExperiment): The experiment to generate feedback for.
            hypothesis (QlibFactorHypothesis): The hypothesis to generate feedback for.
            trace (Trace): The trace of the experiment.

        Returns:
            Any: The feedback generated for the given experiment and hypothesis.
        """
        logger.info("Generating feedback...")
        hypothesis_text = hypothesis.hypothesis
        current_result = exp.result
        tasks_factors = [task.get_task_information_and_implementation_result() for task in exp.sub_tasks]
        # Safely get SOTA result, handle case where based_experiments might be empty or result is None
        sota_result = None
        if exp.based_experiments and len(exp.based_experiments) > 0:
            sota_result = exp.based_experiments[-1].result

        # Process the results to filter important metrics
        combined_result = process_results(current_result, sota_result)

        # Generate the system prompt
        sys_prompt = _feedback_system_prompt(base_feedback_prompts, self.scen, _limits(self))

        # Generate the user prompt
        usr_prompt = (
            Environment(undefined=StrictUndefined)
            .from_string(base_feedback_prompts["factor_feedback_generation"]["user"])
            .render(
                hypothesis_text=hypothesis_text,
                task_details=tasks_factors,
                combined_result=combined_result,
                baseline_comparison=baseline_comparison(current_result, baseline),
            )
        )

        # Call the APIBackend to generate the response for hypothesis feedback with retry
        response_json = None
        last_error = None
        
        for attempt in range(MAX_JSON_PARSE_RETRIES):
            try:
                response = APIBackend().build_messages_and_create_chat_completion(
                    user_prompt=usr_prompt,
                    system_prompt=sys_prompt,
                    json_mode=True,
                )
                # Parse the JSON response using robust parser
                response_json = robust_json_parse(response)
                break
            except json.JSONDecodeError as e:
                last_error = e
                logger.warning(f"[QuantaAlpha] JSON parse failed (attempt {attempt + 1}/{MAX_JSON_PARSE_RETRIES}): {e}")
                if attempt < MAX_JSON_PARSE_RETRIES - 1:
                    logger.info("[QuantaAlpha] Re-requesting LLM...")
                continue
        
        if response_json is None:
            logger.error(f"[QuantaAlpha] JSON parse still failed after {MAX_JSON_PARSE_RETRIES} attempts")
            return HypothesisFeedback(
                observations="JSON parse failed; could not extract feedback",
                hypothesis_evaluation="Unable to evaluate",
                new_hypothesis="",
                reason=f"JSON parse error: {last_error}",
                decision=False,
            )

        return _build_factor_feedback(response_json)



qa_feedback_prompts = Prompts(file_path=Path(__file__).parent / "prompts" / "prompts.yaml")
class AlphaAgentQlibFactorHypothesisExperiment2Feedback(HypothesisExperiment2Feedback):
    def generate_feedback(
        self, exp: Experiment, hypothesis: Hypothesis, trace: Trace, baseline: dict | None = None,
    ) -> HypothesisFeedback:
        """
        Generate feedback for the given experiment and hypothesis.

        Args:
            exp (QlibFactorExperiment): The experiment to generate feedback for.
            hypothesis (QlibFactorHypothesis): The hypothesis to generate feedback for.
            trace (Trace): The trace of the experiment.

        Returns:
            Any: The feedback generated for the given experiment and hypothesis.
        """
        logger.info("Generating feedback...")
        hypothesis_text = hypothesis.hypothesis
        current_result = exp.result
        tasks_factors = [task.get_task_information_and_implementation_result() for task in exp.sub_tasks]
        # Safely get SOTA result, handle case where based_experiments might be empty or result is None
        sota_result = None
        if exp.based_experiments and len(exp.based_experiments) > 0:
            sota_result = exp.based_experiments[-1].result

        # Extract complexity information by directly calculating from factor expressions
        # Import complexity calculation functions
        limits = _limits(self)
        try:
            from quantaalpha.factors.coder.factor_ast import (
                calculate_symbol_length, count_base_features
            )

            for idx, task_detail in enumerate(tasks_factors):
                if idx < len(exp.sub_tasks):
                    task = exp.sub_tasks[idx]
                    factor_expr = task_detail.get("factor_expression", "")
                    if factor_expr:
                        complexity_warnings = []
                        # Calculate symbol length
                        symbol_length = calculate_symbol_length(factor_expr)
                        symbol_length_threshold = limits.symbol_length
                        if symbol_length > symbol_length_threshold:
                            complexity_warnings.append(
                                f"Symbol Length (SL) Check Failed: Symbol length ({symbol_length}) exceeds threshold ({symbol_length_threshold}). "
                                f"The factor expression is too complex and may lead to overfitting."
                            )
                        
                        # Calculate base features count
                        num_base_features = count_base_features(factor_expr)
                        base_features_threshold = limits.base_features
                        if num_base_features > base_features_threshold:
                            complexity_warnings.append(
                                f"Base Features Count (ER) Check Failed: Number of base features ({num_base_features}) exceeds threshold ({base_features_threshold}). "
                                f"The factor uses too many raw features, which may indicate over-engineering."
                            )
                        
                        if complexity_warnings:
                            task_detail["complexity_feedback"] = "\n".join(complexity_warnings)
        except Exception as e:
            logger.warning(f"Failed to calculate complexity info: {e}")

        # Process the results to filter important metrics
        combined_result = process_results(current_result, sota_result)

        # Generate the system prompt
        sys_prompt = _feedback_system_prompt(qa_feedback_prompts, self.scen, limits)

        # Generate the user prompt
        usr_prompt = (
            Environment(undefined=StrictUndefined)
            .from_string(qa_feedback_prompts["factor_feedback_generation"]["user"])
            .render(
                hypothesis_text=hypothesis_text,
                task_details=tasks_factors,
                combined_result=combined_result,
                baseline_comparison=baseline_comparison(current_result, baseline),
            )
        )

        # Call the APIBackend to generate the response for hypothesis feedback with retry
        response_json = None
        last_error = None
        
        for attempt in range(MAX_JSON_PARSE_RETRIES):
            try:
                response = APIBackend().build_messages_and_create_chat_completion(
                    user_prompt=usr_prompt,
                    system_prompt=sys_prompt,
                    json_mode=True,
                )
                # Parse the JSON response using robust parser
                response_json = robust_json_parse(response)
                break
            except json.JSONDecodeError as e:
                last_error = e
                logger.warning(f"[AlphaAgent] JSON parse failed (attempt {attempt + 1}/{MAX_JSON_PARSE_RETRIES}): {e}")
                if attempt < MAX_JSON_PARSE_RETRIES - 1:
                    logger.info("[AlphaAgent] Re-requesting LLM...")
                continue
        
        if response_json is None:
            logger.error(f"[AlphaAgent] JSON parse still failed after {MAX_JSON_PARSE_RETRIES} attempts")
            return HypothesisFeedback(
                observations="JSON parse failed; could not extract feedback",
                hypothesis_evaluation="Unable to evaluate",
                new_hypothesis="",
                reason=f"JSON parse error: {last_error}",
                decision=False,
            )

        return _build_factor_feedback(response_json)
