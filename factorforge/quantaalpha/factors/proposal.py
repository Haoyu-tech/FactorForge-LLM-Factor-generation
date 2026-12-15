import json
from pathlib import Path
from typing import List, Tuple

from jinja2 import Environment, StrictUndefined

from quantaalpha.factors.coder.factor import FactorExperiment, FactorTask
from quantaalpha.factors.regulator.blend import fixed_weight_blends
from quantaalpha.components.proposal import FactorHypothesis2Experiment, FactorHypothesisGen
from quantaalpha.core.prompts import Prompts
from quantaalpha.core.proposal import Hypothesis, Scenario, Trace
from quantaalpha.core.experiment import Experiment
from quantaalpha.factors.experiment import QlibFactorExperiment
from quantaalpha.llm.client import APIBackend, robust_json_parse
import os
import pandas as pd
from quantaalpha.log import logger
from quantaalpha.factors.regulator.factor_regulator import FactorRegulator
from quantaalpha.data.wrds_adapter import (
    RAW_QUARTERLY_FIELDS,
    DERIVED_QUARTERLY_FIELDS,
    FUNDAMENTAL_TIMING_FIELDS,
)
from quantaalpha.data.ibes_adapter import IBES_FIELDS
from quantaalpha.factors.limits import FactorLimits
from quantaalpha.factors.mining_fields import expression_fields_text, mining_fields

DEFAULT_HISTORY_LIMIT = 6
MIN_HISTORY_LIMIT = 1


def active_fundamental_fields(market_mode: str) -> tuple[str, ...]:
    """Fields that count as non-price evidence for a fundamental-direction task."""
    market_mode = market_mode.lower()
    if market_mode == "cn":
        from quantaalpha.data.cn_duckdb_adapter import FINANCIAL_FIELDS
        return tuple(f"${field}" for field in FINANCIAL_FIELDS)
    if market_mode == "crypto":
        # A user may describe funding/basis/flow data as crypto
        # fundamentals. Require an actual derivatives-market field rather
        # than accidentally falling back to WRDS accounting variables.
        return (
            "$funding_rate", "$quote_volume", "$trade_count",
            "$taker_buy_ratio", "$listing_age_days",
        )
    # Reporting timing (e.g. late reporters) and IBES analyst data are
    # non-price fields exported with the WRDS store, so they qualify too.
    return tuple(
        f"${field}"
        for field in (RAW_QUARTERLY_FIELDS + DERIVED_QUARTERLY_FIELDS
                      + FUNDAMENTAL_TIMING_FIELDS + IBES_FIELDS)
        if not field.endswith("_missing_q")
    )


def uses_fundamental_field(expr, fundamental_fields) -> bool:
    return any(field in str(expr).lower() for field in fundamental_fields)


FUNDAMENTAL_DIRECTION_TERMS = (
    "基本面", "财务", "盈利", "利润", "营运资本", "资产增长", "销售增长",
    "现金", "杠杆", "投资因子", "应计", "fundamental", "profitability",
    "working capital", "asset growth", "sales growth", "leverage",
)


def fundamental_task(direction: str) -> bool:
    """Whether the user's or planner's direction asks for accounting-based factors.

    Pass only that direction. The model's hypothesis and, in evolution rounds,
    the parents' summaries and feedback use words such as "profitability"
    (FF5's RMW factor) or "fundamental value" without asking for accounting
    fields; counting them forced every factor of a price-volume run to carry an
    accounting field (audit of run exp_20261209_170130).
    """
    text = (direction or "").lower()
    return any(term in text for term in FUNDAMENTAL_DIRECTION_TERMS)


def render_hypothesis_and_feedback(prompt_dict, trace: Trace, history_limit: int = DEFAULT_HISTORY_LIMIT) -> str:
    """Render hypothesis_and_feedback with configurable history limit."""
    if len(trace.hist) > 0:
        limited_trace = Trace(scen=trace.scen)
        limited_trace.hist = trace.hist[-history_limit:] if history_limit > 0 else trace.hist
        return (
            Environment(undefined=StrictUndefined)
            .from_string(prompt_dict["hypothesis_and_feedback"])
            .render(trace=limited_trace)
        )
    else:
        return "No previous hypothesis and feedback available since it's the first round."


def is_input_length_error(error_msg: str) -> bool:
    """Check if error is due to input length limit."""
    error_indicators = [
        "input length",
        "context length", 
        "maximum context",
        "token limit",
        "InvalidParameter",
        "Range of input length",
        "max_tokens",
        "too long"
    ]
    error_str = str(error_msg).lower()
    return any(indicator.lower() in error_str for indicator in error_indicators)


QlibFactorHypothesis = Hypothesis
qa_prompt_dict = Prompts(file_path=Path(__file__).parent / "prompts" / "proposal.yaml")

class AlphaAgentHypothesis(Hypothesis):
    """
    AlphaAgentHypothesis extends the Hypothesis class to include a potential_direction,
    which represents the initial idea or starting point for the hypothesis.
    """

    def __init__(
        self,
        hypothesis: str,
        concise_observation: str,
        concise_justification: str,
        concise_knowledge: str,
        concise_specification: str
    ) -> None:
        super().__init__(
            hypothesis,
            "",
            "",
            concise_observation,
            concise_justification,
            concise_knowledge,
        )
        self.concise_specification = concise_specification
        
    def __str__(self) -> str:
        return f"""Hypothesis: {self.hypothesis}
                Concise Observation: {self.concise_observation}
                Concise Justification: {self.concise_justification}
                Concise Knowledge: {self.concise_knowledge}
                concise Specification: {self.concise_specification}
                """

base_prompt_dict = Prompts(file_path=Path(__file__).parent / "prompts" / "prompts.yaml")

class QlibFactorHypothesisGen(FactorHypothesisGen):
    def __init__(self, scen: Scenario) -> Tuple[dict, bool]:
        super().__init__(scen)

    def prepare_context(self, trace: Trace) -> Tuple[dict, bool]:
        hypothesis_and_feedback = (
            (
                Environment(undefined=StrictUndefined)
                .from_string(base_prompt_dict["hypothesis_and_feedback"])
                .render(trace=trace)
            )
            if len(trace.hist) > 0
            else "No previous hypothesis and feedback available since it's the first round."
        )
        context_dict = {
            "hypothesis_and_feedback": hypothesis_and_feedback,
            "RAG": None,
            "hypothesis_output_format": base_prompt_dict["hypothesis_output_format"],
            "hypothesis_specification": base_prompt_dict["factor_hypothesis_specification"],
        }
        return context_dict, True

    def convert_response(self, response: str) -> Hypothesis:
        response_dict = robust_json_parse(response)
        hypothesis = QlibFactorHypothesis(
            hypothesis=response_dict.get("hypothesis", ""),
            reason=response_dict.get("reason", ""),
            concise_reason=response_dict.get("concise_reason", ""),
            concise_observation=response_dict.get("concise_observation", ""),
            concise_justification=response_dict.get("concise_justification", ""),
            concise_knowledge=response_dict.get("concise_knowledge", ""),
        )
        return hypothesis


class QlibFactorHypothesis2Experiment(FactorHypothesis2Experiment):
    def prepare_context(self, hypothesis: Hypothesis, trace: Trace) -> Tuple[dict | bool]:
        scenario = trace.scen.get_scenario_all_desc()
        experiment_output_format = base_prompt_dict["factor_experiment_output_format"]

        hypothesis_and_feedback = (
            (
                Environment(undefined=StrictUndefined)
                .from_string(base_prompt_dict["hypothesis_and_feedback"])
                .render(trace=trace)
            )
            if len(trace.hist) > 0
            else "No previous hypothesis and feedback available since it's the first round."
        )

        experiment_list: List[FactorExperiment] = [t[1] for t in trace.hist]

        factor_list = []
        for experiment in experiment_list:
            factor_list.extend(experiment.sub_tasks)

        return {
            "target_hypothesis": str(hypothesis),
            "scenario": scenario,
            "hypothesis_and_feedback": hypothesis_and_feedback,
            "experiment_output_format": experiment_output_format,
            "target_list": factor_list,
            "RAG": None,
        }, True

    def convert_response(self, response: str, trace: Trace) -> FactorExperiment:
        response_dict = robust_json_parse(response)
        tasks = []

        for factor_name in response_dict:
            factor_data = response_dict.get(factor_name, {})
            if not isinstance(factor_data, dict):
                continue
            description = factor_data.get("description", "")
            formulation = factor_data.get("formulation", "")
            # expression = factor_data.get("expression", "")
            variables = factor_data.get("variables", {})
            tasks.append(
                FactorTask(
                    factor_name=factor_name,
                    factor_description=description,
                    factor_formulation=formulation,
                    # factor_expression=expression,
                    variables=variables,
                )
            )

        exp = QlibFactorExperiment(tasks)
        exp.based_experiments = [QlibFactorExperiment(sub_tasks=[])] + [t[1] for t in trace.hist if t[2]]

        unique_tasks = []

        for task in tasks:
            duplicate = False
            for based_exp in exp.based_experiments:
                for sub_task in based_exp.sub_tasks:
                    if task.factor_name == sub_task.factor_name:
                        duplicate = True
                        break
                if duplicate:
                    break
            if not duplicate:
                unique_tasks.append(task)

        exp.tasks = unique_tasks
        return exp



qa_prompt_dict = Prompts(file_path=Path(__file__).parent / "prompts" / "prompts.yaml")

# prompt_dict not as attribute: class instance is pickled later, prompt_dict cannot be pickled
class AlphaAgentHypothesisGen(FactorHypothesisGen):
    def __init__(self, scen: Scenario, potential_direction: str=None) -> Tuple[dict, bool]:
        super().__init__(scen)
        self.potential_direction = potential_direction

    def prepare_context(self, trace: Trace, history_limit: int = DEFAULT_HISTORY_LIMIT) -> Tuple[dict, bool]:
        
        if len(trace.hist) > 0:
            hypothesis_and_feedback = render_hypothesis_and_feedback(
                qa_prompt_dict, trace, history_limit
            )
            
        elif self.potential_direction is not None: 
            hypothesis_and_feedback = (
                Environment(undefined=StrictUndefined)
                .from_string(qa_prompt_dict["potential_direction_transformation"])
                .render(potential_direction=self.potential_direction)
            ) # 
        else:
            hypothesis_and_feedback = "No previous hypothesis and feedback available since it's the first round. You are encouraged to propose an innovative hypothesis that diverges significantly from existing perspectives."
            
        context_dict = {
            "hypothesis_and_feedback": hypothesis_and_feedback,
            "RAG": None,
            "hypothesis_output_format": qa_prompt_dict["hypothesis_output_format"],
            "hypothesis_specification": qa_prompt_dict["factor_hypothesis_specification"],
        }
        return context_dict, True

    def convert_response(self, response: str) -> AlphaAgentHypothesis:
        """
        Convert LLM JSON to AlphaAgentHypothesis; use default empty string for missing fields to avoid KeyError.
        """
        response_dict = robust_json_parse(response)
        # Use get to avoid KeyError on missing fields
        hypothesis = AlphaAgentHypothesis(
            hypothesis=response_dict.get("hypothesis", ""),
            concise_observation=response_dict.get("concise_observation", ""),
            concise_knowledge=response_dict.get("concise_knowledge", ""),
            concise_justification=response_dict.get("concise_justification", ""),
            concise_specification=response_dict.get("concise_specification", ""),
        )
        return hypothesis
    
    def gen(self, trace: Trace) -> AlphaAgentHypothesis:
        """Generate hypothesis; supports dynamic history limit for input length."""
        history_limit = DEFAULT_HISTORY_LIMIT
        
        while history_limit >= MIN_HISTORY_LIMIT:
            try:
                context_dict, json_flag = self.prepare_context(trace, history_limit)
                system_prompt = (
                    Environment(undefined=StrictUndefined)
                    .from_string(qa_prompt_dict["hypothesis_gen"]["system_prompt"])
                    .render(
                        targets=self.targets,
                        scenario=self.scen.get_scenario_all_desc(filtered_tag="hypothesis_and_experiment"),
                        hypothesis_output_format=context_dict["hypothesis_output_format"],
                        hypothesis_specification=context_dict["hypothesis_specification"],
                    )
                )
                user_prompt = (
                    Environment(undefined=StrictUndefined)
                    .from_string(qa_prompt_dict["hypothesis_gen"]["user_prompt"])
                    .render(
                        targets=self.targets,
                        hypothesis_and_feedback=context_dict["hypothesis_and_feedback"],
                        RAG=context_dict["RAG"],
                        round=len(trace.hist)
                    )
                )

                resp = APIBackend().build_messages_and_create_chat_completion(user_prompt, system_prompt, json_mode=json_flag)
                hypothesis = self.convert_response(resp)
                return hypothesis
            
            except Exception as e:
                if is_input_length_error(str(e)) and history_limit > MIN_HISTORY_LIMIT:
                    history_limit -= 1
                    logger.warning(f"Input length exceeded, retrying with history_limit={history_limit}...")
                else:
                    raise
        
        # Last attempt with minimum history limit
        context_dict, json_flag = self.prepare_context(trace, MIN_HISTORY_LIMIT)
        system_prompt = (
            Environment(undefined=StrictUndefined)
            .from_string(qa_prompt_dict["hypothesis_gen"]["system_prompt"])
            .render(
                targets=self.targets,
                scenario=self.scen.get_scenario_all_desc(filtered_tag="hypothesis_and_experiment"),
                hypothesis_output_format=context_dict["hypothesis_output_format"],
                hypothesis_specification=context_dict["hypothesis_specification"],
            )
        )
        user_prompt = (
            Environment(undefined=StrictUndefined)
            .from_string(qa_prompt_dict["hypothesis_gen"]["user_prompt"])
            .render(
                targets=self.targets,
                hypothesis_and_feedback=context_dict["hypothesis_and_feedback"],
                RAG=context_dict["RAG"],
                round=len(trace.hist)
            )
        )
        resp = APIBackend().build_messages_and_create_chat_completion(user_prompt, system_prompt, json_mode=json_flag)
        hypothesis = self.convert_response(resp)
        return hypothesis
    
    

class EmptyHypothesisGen(FactorHypothesisGen):
    def __init__(self, scen: Scenario) -> Tuple[dict, bool]:
        super().__init__(scen)
        
    def convert_response(self, *args, **kwargs) -> AlphaAgentHypothesis: 
        return super().convert_response(*args, **kwargs)  
    
    def prepare_context(self, *args, **kwargs) -> Tuple[dict | bool]:
        return super().prepare_context(*args, **kwargs)

    def gen(self, trace: Trace) -> AlphaAgentHypothesis:

        hypothesis = AlphaAgentHypothesis(
            hypothesis="",
            concise_observation="",
            concise_justification="",
            concise_knowledge="",
            concise_specification=""
        )

        return hypothesis




class AlphaAgentHypothesis2FactorExpression(FactorHypothesis2Experiment):
    def __init__(self, *args, consistency_enabled: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        # Initialize FactorRegulator with config settings
        from quantaalpha.factors.coder.config import FACTOR_COSTEER_SETTINGS
        self.factor_regulator = FactorRegulator(
            factor_zoo_path=FACTOR_COSTEER_SETTINGS.factor_zoo_path,
            duplication_threshold=FACTOR_COSTEER_SETTINGS.duplication_threshold,
            duplication_share_threshold=FACTOR_COSTEER_SETTINGS.duplication_share_threshold,
        )
        
        # Initialize consistency checker if enabled
        self.consistency_enabled = consistency_enabled
        self._quality_gate = None
        self.set_limits(FactorLimits())

    def set_limits(self, limits: FactorLimits) -> None:
        """Use these limits in the prompt, the regulator and the quality gate."""
        self.limits = limits
        self.factor_regulator.symbol_length_threshold = limits.symbol_length
        self.factor_regulator.base_features_threshold = limits.base_features
        self.factor_regulator.free_args_ratio_threshold = limits.free_args_ratio
        self._quality_gate = None  # rebuilt with these limits on next use

    @property
    def quality_gate(self):
        """Lazy-load FactorQualityGate."""
        if self._quality_gate is None and self.consistency_enabled:
            try:
                from quantaalpha.factors.regulator.consistency_checker import (
                    ComplexityChecker,
                    FactorQualityGate,
                )
                self._quality_gate = FactorQualityGate(
                    complexity_checker=ComplexityChecker(
                        symbol_length_threshold=self.limits.symbol_length,
                        base_features_threshold=self.limits.base_features,
                        free_args_ratio_threshold=self.limits.free_args_ratio,
                    ),
                    consistency_enabled=self.consistency_enabled,
                    complexity_enabled=True,
                    redundancy_enabled=True
                )
            except ImportError as e:
                logger.warning(f"Could not load consistency checker: {e}")
                self._quality_gate = None
        return self._quality_gate
        
    def prepare_context(self, hypothesis: Hypothesis, trace: Trace, history_limit: int = DEFAULT_HISTORY_LIMIT) -> Tuple[dict | bool]:
        scenario = trace.scen.get_scenario_all_desc()
        experiment_output_format = qa_prompt_dict["factor_experiment_output_format"]
        function_lib_description = qa_prompt_dict['function_lib_description']
        hypothesis_and_feedback = render_hypothesis_and_feedback(
            qa_prompt_dict, trace, history_limit
        )

        experiment_list: List[FactorExperiment] = [t[1] for t in trace.hist]

        factor_list = []
        for experiment in experiment_list:
            factor_list.extend(experiment.sub_tasks)

        return {
            "target_hypothesis": str(hypothesis),
            "scenario": scenario,
            "hypothesis_and_feedback": hypothesis_and_feedback,
            "function_lib_description": function_lib_description,
            "experiment_output_format": experiment_output_format,
            "target_list": factor_list,
            "RAG": None,
        }, True
        
    def convert(self, hypothesis: Hypothesis, trace: Trace) -> Experiment:
        """Convert hypothesis to factor expressions; supports dynamic history limit."""
        history_limit = DEFAULT_HISTORY_LIMIT
        
        while history_limit >= MIN_HISTORY_LIMIT:
            try:
                return self._convert_with_history_limit(hypothesis, trace, history_limit)
            except Exception as e:
                if is_input_length_error(str(e)) and history_limit > MIN_HISTORY_LIMIT:
                    history_limit -= 1
                    logger.warning(f"Input length exceeded, retrying with history_limit={history_limit}...")
                else:
                    raise
        
        # Last attempt with minimum history limit
        return self._convert_with_history_limit(hypothesis, trace, MIN_HISTORY_LIMIT)
    
    def _convert_with_history_limit(self, hypothesis: Hypothesis, trace: Trace, history_limit: int) -> Experiment:
        """Convert with given history limit."""
        context, json_flag = self.prepare_context(hypothesis, trace, history_limit)
        limits = self.limits
        system_prompt = (
            Environment(undefined=StrictUndefined)
            .from_string(qa_prompt_dict["hypothesis2experiment"]["system_prompt"])
            .render(
                targets=self.targets,
                scenario=trace.scen.background, # get_scenario_all_desc(filtered_tag="hypothesis_and_experiment"),
                experiment_output_format=context["experiment_output_format"],
                factors_per_hypothesis=limits.factors_per_hypothesis,
                symbol_length_threshold=limits.symbol_length,
                base_features_threshold=limits.base_features,
            )
        )
        # The fields mining can compute a factor from (columns of daily_pv.h5).
        available_fields = mining_fields()
        available_fields_text = expression_fields_text(available_fields)

        def render_user_prompt(expression_duplication=None):
            return (
                Environment(undefined=StrictUndefined)
                .from_string(qa_prompt_dict["hypothesis2experiment"]["user_prompt"])
                .render(
                    targets=self.targets,
                    target_hypothesis=context["target_hypothesis"],
                    hypothesis_and_feedback=context["hypothesis_and_feedback"],
                    available_fields=available_fields_text,
                    function_lib_description=context["function_lib_description"],
                    target_list=context["target_list"],
                    RAG=context["RAG"],
                    expression_duplication=expression_duplication,
                )
            )

        user_prompt = render_user_prompt()

        # Only accounting fields mining can compute; with none, the check is moot.
        fundamental_fields = tuple(
            field for field in active_fundamental_fields(os.environ.get("MARKET_MODE", "us"))
            if field in available_fields
        )
        requires_fundamental_field = bool(fundamental_fields) and fundamental_task(
            str(getattr(self, "research_direction", ""))
        )

        # Detect duplicated sub-expressions
        flag = False
        expression_duplication_prompt = None
        attempts = 0
        max_attempts = max(1, int(os.environ.get("FACTOR_GENERATION_MAX_ATTEMPTS", "5")))
        while True:
            if flag:
                break
                
            if attempts >= max_attempts:
                raise RuntimeError(f"Factor generation failed validation after {max_attempts} attempts")
            attempts += 1
            resp = APIBackend().build_messages_and_create_chat_completion(user_prompt, system_prompt, json_mode=json_flag)
            try:
                response_dict = robust_json_parse(resp)
                if not isinstance(response_dict, dict) or not response_dict:
                    raise ValueError("Expected a nonempty factor object")
            except (json.JSONDecodeError, ValueError) as e:
                logger.warning(f"JSON parse failed: {e}, retrying...")
                continue
            proposed_names = []
            proposed_exprs = []
            # Candidates this response proposed and the gate rejected; each is
            # one trial in the ledger even though it never reaches a backtest.
            rejected = []

            def reject(reason):
                rejected.append({"name": factor_name, "expression": expr, "reason": reason})
            
            for i, factor_name in enumerate(response_dict):
                factor_data = response_dict.get(factor_name, {})
                if not isinstance(factor_data, dict):
                    continue
                expr = factor_data.get("expression", "")
                description = factor_data.get("description", "")
                formulation = factor_data.get("formulation", "")
                variables = factor_data.get("variables", {})
                
                if requires_fundamental_field and not uses_fundamental_field(expr, fundamental_fields):
                    reject("direction: no fundamental field in a fundamental task")
                    logger.warning(
                        f"Direction mismatch: fundamental task produced price-only factor {factor_name}: {expr}"
                    )
                    direction_feedback = (
                        "Direction validation failed. This is a fundamental-factor task. "
                        "Every proposed factor expression must directly use at least one of these "
                        "point-in-time fields for the active market: " + ", ".join(fundamental_fields) + ". "
                        "Do not substitute price, return, or volume proxies for the requested fundamentals."
                    )
                    expression_duplication_prompt = direction_feedback
                    user_prompt = render_user_prompt(direction_feedback)
                    # Reject only this factor. Other factors in the same model
                    # response may still satisfy the requested direction.
                    continue

                blend_check = getattr(self, "weighted_blend_check", "crossover")
                blends = (
                    fixed_weight_blends(expr)
                    if blend_check == "all"
                    or (blend_check == "crossover" and getattr(self, "evolution_phase", "") == "crossover")
                    else []
                )
                if blends:
                    reject(f"fixed-weight blend: {blends[0]}")
                    logger.warning(f"Fixed-weight blend in {factor_name}: {blends[0]}")
                    blend_feedback = (
                        f"Weight validation failed for {factor_name}: `{blends[0]}` adds signals with unequal "
                        "hand-picked weights. Such weights are fitted to the validation data. Combine the signals "
                        "structurally instead (condition or gate one on the other, or use their interaction), or "
                        "use an equal-weight sum of cross-sectional ranks such as RANK(A) + RANK(B)."
                    )
                    expression_duplication_prompt = blend_feedback
                    user_prompt = render_user_prompt(blend_feedback)
                    continue

                # Check if expression is parsable
                if not self.factor_regulator.is_parsable(expr):
                    reject("expression could not be parsed")
                    logger.info(f"Failed to parse expr: {expr}, retrying...")
                    break
                
                success, eval_dict = self.factor_regulator.evaluate(expr)
                if not success:
                    reject("expression could not be evaluated by the regulator")
                    break
                
                # Consistency check (if enabled)
                if self.consistency_enabled and self.quality_gate is not None:
                    try:
                        passed, feedback, results = self.quality_gate.evaluate(
                            hypothesis=str(hypothesis),
                            factor_name=factor_name,
                            factor_description=description,
                            factor_formulation=formulation,
                            factor_expression=expr,
                            variables=variables
                        )
                        
                        # Use corrected expression from consistency check if provided
                        if results.get("corrected_expression") and results["corrected_expression"] != expr:
                            logger.info(f"Consistency check corrected expression: {expr} -> {results['corrected_expression']}")
                            expr = results["corrected_expression"]
                            factor_data["expression"] = expr
                            response_dict[factor_name] = factor_data
                            
                            # Re-check corrected expression
                            if not self.factor_regulator.is_parsable(expr):
                                reject("corrected expression could not be parsed")
                                logger.warning(f"Corrected expression could not be parsed: {expr}")
                                break
                            success, eval_dict = self.factor_regulator.evaluate(expr)
                            if not success:
                                reject("corrected expression could not be evaluated by the regulator")
                                break
                        
                        if not passed:
                            logger.warning(f"Consistency check failed: {factor_name}, feedback: {feedback}")
                    except Exception as e:
                        logger.warning(f"Consistency check error: {e}")
                
                # If expression has problems, regenerate with feedback
                if not self.factor_regulator.is_expression_acceptable(eval_dict):
                    reject("complexity or redundancy: " + str(self.factor_regulator.duplicate_reason(eval_dict) or "limits exceeded"))
                    # Calculate ratios for feedback
                    num_all_nodes = eval_dict['num_all_nodes']
                    free_args_ratio = float(eval_dict['num_free_args']) / float(num_all_nodes) if num_all_nodes > 0 else 0.0
                    unique_vars_ratio = float(eval_dict['num_unique_vars']) / float(num_all_nodes) if num_all_nodes > 0 else 0.0
                    
                    # Get symbol length and base features count for complexity feedback
                    symbol_length = eval_dict.get('symbol_length', 0)
                    num_base_features = eval_dict.get('num_base_features', 0)
                    symbol_length_threshold = self.factor_regulator.symbol_length_threshold
                    base_features_threshold = self.factor_regulator.base_features_threshold
                    
                    feedback_item = (
                            Environment(undefined=StrictUndefined)
                            .from_string(qa_prompt_dict["expression_duplication"])
                            .render(
                                prev_expression=expr,
                                duplicated_subtree_size=eval_dict['duplicated_subtree_size'],
                            duplication_threshold=self.factor_regulator.duplication_threshold,
                            duplicate_reason=self.factor_regulator.duplicate_reason(eval_dict),
                            duplicated_subtree=eval_dict.get('duplicated_subtree', ''),
                            matched_alpha=eval_dict.get('matched_alpha', ''),
                            free_args_ratio=free_args_ratio,
                            num_free_args=eval_dict['num_free_args'],
                            unique_vars_ratio=unique_vars_ratio,
                            num_unique_vars=eval_dict['num_unique_vars'],
                            num_all_nodes=num_all_nodes,
                            symbol_length=symbol_length,
                            symbol_length_threshold=symbol_length_threshold,
                            num_base_features=num_base_features,
                            base_features_threshold=base_features_threshold,
                            free_args_ratio_threshold=self.factor_regulator.free_args_ratio_threshold,
                            )
                        )

                    if expression_duplication_prompt is not None:
                        expression_duplication_prompt = '\n\n'.join([expression_duplication_prompt, feedback_item])
                    else:
                        expression_duplication_prompt = feedback_item

                    user_prompt = render_user_prompt(expression_duplication_prompt)
                    break
                else:
                    proposed_names.append(factor_name)
                    proposed_exprs.append(expr)

            # Keep the configured number of factors. The rest passed the gate
            # but are never evaluated; like gate rejections, each is a trial.
            keep = limits.factors_per_hypothesis
            for factor_name, expr in zip(proposed_names[keep:], proposed_exprs[keep:]):
                reject(f"beyond factors_per_hypothesis ({keep})")
            proposed_names, proposed_exprs = proposed_names[:keep], proposed_exprs[:keep]

            if rejected:
                from quantaalpha.pipeline.admission_step import record_gate_rejections
                record_gate_rejections(rejected, getattr(self, "trial_context", None))

            # Keep every factor that passed validation in this response. Retry
            # only when the whole batch is unusable; one rejected candidate
            # must not discard its valid siblings.
            if proposed_names:
                accepted_response = {
                    name: response_dict[name]
                    for name in proposed_names
                    if name in response_dict
                }
                resp = json.dumps(accepted_response, ensure_ascii=False)
                logger.info(
                    f"Accepted {len(proposed_names)}/{len(response_dict)} validated factors "
                    f"on generation attempt {attempts}"
                )
                flag = True
        

        # Add valid factors to the factor regulator
        self.factor_regulator.add_factor(proposed_names, proposed_exprs)
                
                
        return self.convert_response(resp, trace)
    

    def convert_response(self, response: str, trace: Trace) -> FactorExperiment:
        response_dict = robust_json_parse(response)
        tasks = []

        for factor_name in response_dict:
            factor_data = response_dict.get(factor_name, {})
            if not isinstance(factor_data, dict):
                continue
            description = factor_data.get("description", "")
            formulation = factor_data.get("formulation", "")
            expression = factor_data.get("expression", "")
            variables = factor_data.get("variables", {})
            tasks.append(
                FactorTask(
                    factor_name=factor_name,
                    factor_description=description,
                    factor_formulation=formulation,
                    factor_expression=expression,
                    variables=variables,
                )
            )
            
        exp = QlibFactorExperiment(tasks)
        exp.based_experiments = [QlibFactorExperiment(sub_tasks=[])] + [t[1] for t in trace.hist if t[2]]

        unique_tasks = []

        for task in tasks:
            duplicate = False
            for based_exp in exp.based_experiments:
                for sub_task in based_exp.sub_tasks:
                    if task.factor_name == sub_task.factor_name:
                        duplicate = True
                        break
                if duplicate:
                    break
            if not duplicate:
                unique_tasks.append(task)

        exp.tasks = unique_tasks
        return exp



class BacktestHypothesis2FactorExpression(FactorHypothesis2Experiment):
    def __init__(self, factor_path, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.factor_path = factor_path
        
    def convert_response(self, *args, **kwargs) -> FactorExperiment:
        return super().convert_response(*args, **kwargs)
        
    def prepare_context(self, *args, **kwargs) -> Tuple[dict | bool]:
        return super().prepare_context(*args, **kwargs)
        
    def convert(self, hypothesis: Hypothesis, trace: Trace) -> FactorExperiment:
        if os.path.exists(self.factor_path):
            tasks = []
            factor_df = pd.read_csv(self.factor_path, usecols=["factor_name", "factor_expression"], index_col=None)
            for index, row in factor_df.iterrows():
                tasks.append(
                    FactorTask(
                        factor_name=row["factor_name"],
                        factor_description="",
                        factor_formulation="",
                        factor_expression=row["factor_expression"],
                        variables="",
                    )
                )
            
            exp = QlibFactorExperiment(tasks)
            exp.based_experiments = [QlibFactorExperiment(sub_tasks=[])] + [t[1] for t in trace.hist if t[2]]

            unique_tasks = []

            for task in tasks:
                duplicate = False
                for based_exp in exp.based_experiments:
                    for sub_task in based_exp.sub_tasks:
                        if task.factor_name == sub_task.factor_name:
                            duplicate = True
                            break
                    if duplicate:
                        break
                if not duplicate:
                    unique_tasks.append(task)

            exp.tasks = unique_tasks
            return exp
            
        else:
            raise ValueError(f"File {self.factor_csv_path} does not exist. ")
        
    
