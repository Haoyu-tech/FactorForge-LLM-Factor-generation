"""What the mining loop does for the trial ledger, the admission test and the archive.

The loop calls in at four points:

- ``record_gate_rejections``: candidates the quality gate rejected;
- ``record_failed_batch``: candidates lost when the coder or runner failed;
- ``run_admission``: after a round's backtest, gives every candidate its final
  outcome, runs the admission test on those with usable values, writes
  ``factor.<name>.admission.*`` rows into the experiment result and offers
  tested factors to the archive;
- ``attach_feedback``: adds the evaluator's feedback to archived factors.

Each candidate gets exactly one ledger line. None of these functions raises:
bookkeeping must never stop a mining round.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

import pandas as pd

from quantaalpha.backtest import admission
from quantaalpha.log import logger
from quantaalpha.research.factor_archive import FactorArchive, archive_path
from quantaalpha.research.trial_ledger import TrialLedger, admission_scope, ledger_path, scope_key

CONFIG_ENV = "FACTORFORGE_ADMISSION_CONFIG"
ADMISSION_DEFAULTS = {"enabled": True, "alpha": 0.05, "t_floor": 3.0, "jkp_slope_t": 1.0,
                      "near_pass_t": 2.5, "min_stocks": 30}
ARCHIVE_DEFAULTS = {"enabled": False, "capacity": 30, "refine_per_round": 2}
PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Numeric admission fields copied into the experiment result.
_RESULT_FIELDS = ("t_stat", "rank_ic_mean", "months", "bar", "jkp_percentile",
                  "jkp_clearing_bar", "slope_with_jkp_t")


def publish_config(run_config: Mapping[str, Any]) -> None:
    """Make the run's admission and archive settings visible to this process and its workers."""
    os.environ[CONFIG_ENV] = json.dumps({
        "admission": run_config.get("admission") or {},
        "archive": run_config.get("archive") or {},
    })


def settings() -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        published = json.loads(os.environ.get(CONFIG_ENV) or "{}")
    except ValueError:
        published = {}
    return ({**ADMISSION_DEFAULTS, **(published.get("admission") or {})},
            {**ARCHIVE_DEFAULTS, **(published.get("archive") or {})})


def default_data_dir() -> Path:
    return PROJECT_ROOT / "data"


def open_ledger(data_dir: Optional[Path] = None) -> TrialLedger:
    return TrialLedger(ledger_path(data_dir or default_data_dir(), admission_scope()))


def open_archive(data_dir: Optional[Path] = None) -> FactorArchive:
    _, archive_cfg = settings()
    admission_cfg, _ = settings()
    return FactorArchive(
        archive_path(data_dir or default_data_dir(), admission_scope()),
        capacity=int(archive_cfg["capacity"]), near_pass_t=float(admission_cfg["near_pass_t"]),
    )


def _safe(name: str) -> str:
    return str(name).replace(".", "_").replace(" ", "_")


def _task_fields(task: Any, index: int = 0) -> dict[str, Any]:
    return {
        "factor_name": getattr(task, "factor_name", f"factor_{index}"),
        "expression": getattr(task, "factor_expression", ""),
    }


def _guarded(function: Callable) -> Callable:
    def wrapper(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except Exception as error:  # bookkeeping never stops a round
            logger.warning(f"Admission bookkeeping failed in {function.__name__}: {error}")
            return None
    wrapper.__name__ = function.__name__
    return wrapper


@_guarded
def record_gate_rejections(rejections: Iterable[Mapping[str, Any]], context: Optional[Mapping[str, Any]],
                           data_dir: Optional[Path] = None) -> None:
    """One ledger line per candidate the quality gate rejected. No context, no record."""
    rejections = list(rejections)
    if not context or not rejections or not settings()[0]["enabled"]:
        return
    ledger = open_ledger(data_dir)
    for rejection in rejections:
        ledger.record({
            **context, "factor_name": rejection.get("name"), "expression": rejection.get("expression"),
            "outcome": "gate_rejected", "reason": rejection.get("reason"),
        })


def _workspace_has_values(experiment: Any, index: int) -> bool:
    workspaces = getattr(experiment, "sub_workspace_list", None) or []
    if index >= len(workspaces) or workspaces[index] is None:
        return False
    path = getattr(workspaces[index], "workspace_path", None)
    return bool(path) and (Path(path) / "result.h5").exists()


@_guarded
def record_failed_batch(experiment: Any, context: Optional[Mapping[str, Any]], reason: str,
                        data_dir: Optional[Path] = None) -> None:
    """The coder or runner failed for the whole batch: every candidate gets its failure outcome."""
    if not context or experiment is None or not settings()[0]["enabled"]:
        return
    ledger = open_ledger(data_dir)
    for index, task in enumerate(getattr(experiment, "sub_tasks", None) or []):
        outcome = "unusable_values" if _workspace_has_values(experiment, index) else "code_failed"
        ledger.record({**context, **_task_fields(task, index), "outcome": outcome, "reason": str(reason)[:500]})


def _signal_panel(experiment: Any) -> Optional[pd.DataFrame]:
    """The round's usable factor values, as the runner saved them."""
    workspace = getattr(getattr(experiment, "experiment_workspace", None), "workspace_path", None)
    if not workspace:
        return None
    path = Path(workspace) / "combined_factors_df.parquet"
    if not path.exists():
        return None
    panel = pd.read_parquet(path)
    if isinstance(panel.columns, pd.MultiIndex):
        panel.columns = [str(column[-1]) for column in panel.columns]
    return panel


def _factor_scores(result: Any, name: str) -> tuple[dict, Optional[dict]]:
    """Evolution metrics of one factor, from its own rows of the round's result."""
    from quantaalpha.pipeline.evolution.scoring import _numeric_items, best_factor, extract_evolution_metrics

    prefix = f"factor.{_safe(name)}."
    own = {key: value for key, value in _numeric_items(result).items() if key.startswith(prefix)}
    if not own:
        return {}, None
    return extract_evolution_metrics(own), best_factor(own)


def _add_result_rows(experiment: Any, rows: dict[str, float]) -> None:
    result = getattr(experiment, "result", None)
    if not rows or not isinstance(result, pd.DataFrame) or not len(result.columns):
        return
    extra = pd.DataFrame({result.columns[0]: pd.Series(rows, dtype=float)})
    experiment.result = pd.concat([result.loc[~result.index.isin(extra.index)], extra])


@_guarded
def run_admission(experiment: Any, context: Mapping[str, Any], hypothesis: Any = None,
                  data_dir: Optional[Path] = None, project_root: Optional[Path] = None,
                  sample_loader: Callable = admission.load_sample) -> dict[str, dict]:
    """Final outcome, admission test and archive update for every candidate of a round."""
    admission_cfg, archive_cfg = settings()
    if not admission_cfg["enabled"] or experiment is None:
        return {}
    data_dir = Path(data_dir or default_data_dir())
    ledger = open_ledger(data_dir)
    tasks = list(getattr(experiment, "sub_tasks", None) or [])
    try:
        panel = _signal_panel(experiment)
    except Exception as error:
        logger.warning(f"Admission test: could not read the round's factor values: {error}")
        panel = None

    blocks: dict[str, dict] = {}
    candidates: list[tuple[int, Any]] = []
    for index, task in enumerate(tasks):
        fields = _task_fields(task, index)
        if panel is not None and fields["factor_name"] in panel.columns:
            candidates.append((index, task))
            continue
        outcome = "unusable_values" if _workspace_has_values(experiment, index) else "code_failed"
        row = ledger.record({**context, **fields, "outcome": outcome})
        blocks[fields["factor_name"]] = {"status": outcome, "n": row["n"], "admitted": False}

    def untested(reason: str, remaining: list[tuple[int, Any]]) -> None:
        for index, task in remaining:
            fields = _task_fields(task, index)
            row = ledger.record({**context, **fields, "outcome": "untested", "reason": reason[:500]})
            blocks[fields["factor_name"]] = {"status": "untested", "reason": reason, "n": row["n"], "admitted": False}

    pending = list(candidates)
    result_rows: dict[str, float] = {}
    try:
        sample = sample_loader(os.environ, project_root or PROJECT_ROOT) if candidates else None
        if sample is not None and not sample.available:
            untested(sample.reason, pending)
            pending = []
        elif sample is not None:
            names = [_task_fields(task, index)["factor_name"] for index, task in candidates]
            stats = admission.test_candidates(panel[names], sample, min_stocks=int(admission_cfg["min_stocks"]))
            benchmark = admission.jkp_benchmark(
                sample, data_dir / "ledger" / f"jkp_benchmark_{scope_key(admission_scope())}.json",
                min_stocks=int(admission_cfg["min_stocks"]),
            )
            for index, task in candidates:
                fields = _task_fields(task, index)
                name, own = fields["factor_name"], stats.get(fields["factor_name"]) or {}
                if not own.get("available"):
                    untested(own.get("reason") or "No admission statistics were produced", [(index, task)])
                    pending.remove((index, task))
                    continue
                measured = {key: value for key, value in own.items() if key != "available"}

                def decide(n: int, t: float = own["t_stat"], slope=own.get("slope_with_jkp_t")) -> dict[str, Any]:
                    decision = admission.decide(
                        t, slope, n, alpha=float(admission_cfg["alpha"]), floor=float(admission_cfg["t_floor"]),
                        jkp_slope_t=float(admission_cfg["jkp_slope_t"]),
                        near_pass_t=float(admission_cfg["near_pass_t"]),
                    )
                    return {**decision, **admission.jkp_score(t, decision["bar"], benchmark)}

                row = ledger.record({**context, **fields, "outcome": "tested", **measured}, decide=decide)
                pending.remove((index, task))
                block = {"status": "tested", "universe": sample.universe,
                         **{k: v for k, v in row.items() if k not in context and k not in fields and k != "outcome"}}
                blocks[name] = block
                result_rows.update({
                    f"factor.{_safe(name)}.admission.{key}": float(block[key])
                    for key in _RESULT_FIELDS if isinstance(block.get(key), (int, float))
                })
                result_rows[f"factor.{_safe(name)}.admission.trial_count"] = float(block["n"])
                result_rows[f"factor.{_safe(name)}.admission.admitted"] = 1.0 if block["admitted"] else 0.0
                logger.info(
                    f"Admission test {name}: t = {block['t_stat']:.2f} over {block['months']} months, "
                    f"bar {block['bar']:.2f} at N = {block['n']}; slope t with JKP controls "
                    f"{block.get('slope_with_jkp_t')} (needs {block.get('jkp_slope_bar')}) -> "
                    f"{'ADMITTED' if block['admitted'] else 'not admitted'}; "
                    f"JKP percentile {block.get('jkp_percentile')}"
                )
    except Exception as error:
        logger.warning(f"Admission test failed, candidates recorded as untested: {error}")
        untested(f"Admission test error: {error}", pending)

    if archive_cfg["enabled"]:
        archive = open_archive(data_dir)
        for index, task in candidates:
            fields = _task_fields(task, index)
            block = blocks.get(fields["factor_name"]) or {}
            if block.get("status") != "tested":
                continue
            try:
                metrics, best = _factor_scores(getattr(experiment, "result", None), fields["factor_name"])
                block["in_archive"] = archive.offer({
                    "expression": fields["expression"], "name": fields["factor_name"],
                    "description": getattr(task, "factor_description", ""),
                    "hypothesis": str(hypothesis) if hypothesis is not None else "",
                    "admission": {k: v for k, v in block.items() if k not in ("status", "in_archive")},
                    "backtest_metrics": metrics, "best_factor": best,
                    "source": {key: context.get(key) for key in ("experiment_id", "trajectory_id", "round", "phase")},
                })
            except Exception as error:
                logger.warning(f"Could not offer {fields['factor_name']} to the factor archive: {error}")

    _add_result_rows(experiment, result_rows)
    experiment.admission = blocks
    return blocks


def _feedback_text(feedback: Any) -> str:
    parts = [f"{label}: {getattr(feedback, attr)}"
             for attr, label in (("observations", "Observations"), ("hypothesis_evaluation", "Evaluation"))
             if getattr(feedback, attr, None)]
    return "\n".join(parts)


@_guarded
def attach_feedback(experiment: Any, feedback: Any, data_dir: Optional[Path] = None) -> None:
    """Give archived factors of this round the evaluator's feedback, for later refinement."""
    blocks = getattr(experiment, "admission", None) or {}
    text = _feedback_text(feedback) if feedback is not None else ""
    if not text or not any(block.get("in_archive") for block in blocks.values()):
        return
    archive = open_archive(data_dir)
    for index, task in enumerate(getattr(experiment, "sub_tasks", None) or []):
        fields = _task_fields(task, index)
        if (blocks.get(fields["factor_name"]) or {}).get("in_archive"):
            archive.annotate(fields["expression"], feedback=text)
