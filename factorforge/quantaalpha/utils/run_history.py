"""Summaries of past mining runs, read from their log folders.

Each ``log/exp_<YYYYMMDD_HHMMSS>/`` folder is one run. A summary combines:

- ``run.json`` (see ``run_record``): prompt, LLM, token use, outcome, timing;
- ``directions.json``: the exploration directions planning generated;
- ``evolution_state.json``: planned and completed rounds, for runs with no record;
- ``trajectory_pool.json`` (via ``round_feedback``): per-round decisions and
  validation-split metrics;
- the run's factor library in ``data/factorlib``: factor count and scope.

Every number comes from those files. Missing pieces stay None rather than
being guessed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from quantaalpha.utils.round_feedback import (
    FeedbackNotReady,
    is_experiment_id,
    load_round_feedback,
)
from quantaalpha.utils.run_record import DIRECTIONS_FILE, read_json, read_run_record

LIBRARY_PREFIX = "all_factors_library_"

# (path, mtime_ns, size) -> parsed value. Pools and libraries are megabytes,
# and the list view reads every one of them; re-parse only what changed.
_cache: dict[tuple[str, int, int], Any] = {}


def _cached(path: Path, parse: Callable[[Path], Any]) -> Any:
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key not in _cache:
        for stale in [k for k in _cache if k[0] == key[0]]:
            del _cache[stale]
        _cache[key] = parse(path)
    return _cache[key]


def _pool_rounds(log_root: Path) -> list[dict[str, Any]] | None:
    """Rounds from the trajectory pool; None if there is none or it is mid-write."""
    def parse(_: Path) -> list[dict[str, Any]] | None:
        try:
            report = load_round_feedback(log_root)
        except FeedbackNotReady:
            return None
        return report["rounds"] if report["available"] else None

    return _cached(log_root / "trajectory_pool.json", parse)


def _library_summary(path: Path) -> dict[str, Any] | None:
    def parse(p: Path) -> dict[str, Any] | None:
        try:
            from quantaalpha.factors.library import _decode_library_text
            library = _decode_library_text(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        metadata = library.get("metadata") or {}
        return {
            "file": p.name,
            "factorCount": len(library.get("factors") or {}),
            "marketMode": metadata.get("market_mode"),
            "market": metadata.get("market"),
            "scopeLabel": metadata.get("scope_label"),
            "splitWindows": metadata.get("split_windows"),
        }

    return _cached(path, parse)


def _ledger_rows(path: Path) -> list[dict[str, Any]]:
    from quantaalpha.research.trial_ledger import TrialLedger
    return _cached(path, lambda p: TrialLedger(p).read()) or []


def trial_summary(experiment_id: str, data_dir: Path) -> dict[str, Any] | None:
    """Candidates this run tried, from the trial ledger of its scope.

    ``nextBar`` is the |t| the next candidate on the scope must reach: the
    Bonferroni bound over the cumulative count plus one, with the alpha and
    floor of the scope's latest tested trial.
    """
    from quantaalpha.backtest.admission import bonferroni_bar
    from quantaalpha.research.trial_ledger import TrialLedger

    for path in sorted((Path(data_dir) / "ledger").glob("trials_*.jsonl")):
        rows = _ledger_rows(path)
        own = [r for r in rows if r.get("experiment_id") == experiment_id]
        if not own:
            continue
        ledger = TrialLedger(path)
        summary = ledger.summary(experiment_id) if len(own) != len(rows) else None
        outcomes: dict[str, int] = {}
        for row in own:
            outcomes[str(row.get("outcome"))] = outcomes.get(str(row.get("outcome")), 0) + 1
        cumulative = summary["cumulativeTrials"] if summary else ledger.count()
        tested = [r for r in rows if r.get("outcome") == "tested" and r.get("alpha")]
        alpha = float(tested[-1]["alpha"]) if tested else 0.05
        floor = float(tested[-1].get("t_floor") or 3.0) if tested else 3.0
        bars = [r["bar"] for r in own if isinstance(r.get("bar"), (int, float))]
        return {
            "ledger": path.name,
            "scope": path.stem[len("trials_"):],
            "tried": len(own),
            "tested": outcomes.get("tested", 0),
            "admitted": sum(1 for r in own if r.get("admitted") is True),
            "nearPass": sum(1 for r in own if r.get("near_pass") is True),
            "byOutcome": dict(sorted(outcomes.items())),
            "firstTrial": min(r["n"] for r in own if "n" in r) if any("n" in r for r in own) else None,
            "lastTrial": max(r["n"] for r in own if "n" in r) if any("n" in r for r in own) else None,
            # The bar rose with N during the run; these are the lowest and highest it applied.
            "barRange": [min(bars), max(bars)] if bars else None,
            "cumulativeTrials": cumulative,
            "nextBar": bonferroni_bar(cumulative + 1, alpha, floor),
            "alpha": alpha,
            "tFloor": floor,
        }
    return None


_SCOPE_FILE = re.compile(r"^(?:archive|trials)_(?P<scope>.+_(?P<start>\d{6}|unknown)_(?P<end>\d{6}|unknown))\.jsonl?$")


def archive_report(data_dir: Path, market_mode: str, market: str) -> list[dict[str, Any]]:
    """The factor archive and trial count of every admission sample on one market and universe."""
    from quantaalpha.backtest.admission import admission_view, bonferroni_bar
    from quantaalpha.research.factor_archive import FactorArchive
    from quantaalpha.research.trial_ledger import TrialLedger

    data_dir, prefix = Path(data_dir), f"{market_mode}_{market}_"
    scopes: dict[str, dict[str, Any]] = {}
    for folder, kind in (("ledger", "trials"), ("archive", "archive")):
        for path in sorted((data_dir / folder).glob(f"{kind}_{prefix}*")):
            match = _SCOPE_FILE.match(path.name)
            # The universe name may itself contain underscores; the remainder must be the two months.
            if match and match["scope"] == f"{prefix}{match['start']}_{match['end']}":
                scopes.setdefault(match["scope"], {"sample": [match["start"], match["end"]]})[kind] = path
    reports = []
    for scope, found in sorted(scopes.items()):
        rows = _ledger_rows(found["trials"]) if "trials" in found else []
        cumulative = TrialLedger(found["trials"]).count() if "trials" in found else 0
        tested = [r for r in rows if r.get("outcome") == "tested" and r.get("alpha")]
        alpha = float(tested[-1]["alpha"]) if tested else 0.05
        floor = float(tested[-1].get("t_floor") or 3.0) if tested else 3.0
        next_bar = bonferroni_bar(cumulative + 1, alpha, floor)
        outcomes: dict[str, int] = {}
        for row in rows:
            outcomes[str(row.get("outcome"))] = outcomes.get(str(row.get("outcome")), 0) + 1
        entries = FactorArchive(found["archive"]).entries() if "archive" in found else []
        reports.append({
            "scope": scope,
            "sample": found["sample"],
            "cumulativeTrials": cumulative,
            "byOutcome": dict(sorted(outcomes.items())),
            "tested": outcomes.get("tested", 0),
            "admitted": sum(1 for r in rows if r.get("admitted") is True),
            "nextBar": next_bar,
            "alpha": alpha,
            "tFloor": floor,
            "entries": [{
                "name": e.get("name"),
                "expression": e.get("expression"),
                "hypothesis": e.get("hypothesis"),
                "description": e.get("description"),
                "admission": admission_view(e.get("admission")),
                # Whether the t it was recorded with would clear the bar a new candidate faces today.
                "clearsNextBar": abs(float((e.get("admission") or {}).get("t_stat") or 0.0)) >= next_bar,
                "evolutionScore": (e.get("backtest_metrics") or {}).get("evolution_score"),
                "refined": int(e.get("refined", 0)),
                "addedAt": e.get("added_at"),
                "source": e.get("source") or {},
            } for e in entries],
        })
    return reports


def find_library(experiment_id: str, record: dict[str, Any] | None, factorlib_dir: Path) -> Path | None:
    """The run's factor library: the recorded suffix, else the default name."""
    suffix = ((record or {}).get("settings") or {}).get("librarySuffix")
    if suffix:
        candidate = factorlib_dir / f"{LIBRARY_PREFIX}{suffix}.json"
        if candidate.exists():
            return candidate
    # The default suffix is <market>_<universe>_<experiment id>.
    matches = sorted(factorlib_dir.glob(f"{LIBRARY_PREFIX}*_{experiment_id}.json"))
    return matches[0] if matches else None


def _start_from_name(name: str) -> str | None:
    try:
        return datetime.strptime(name, "exp_%Y%m%d_%H%M%S").isoformat()
    except ValueError:
        return None


_SENTENCE_END = re.compile(r"(?<=[.!?。])\s+")
VERDICT_MAX_CHARS = 280


def _verdict(evaluation: str) -> str:
    """Opening sentences of the LLM's hypothesis evaluation, where it states its verdict."""
    text = " ".join(str(evaluation or "").split())
    out = ""
    for sentence in _SENTENCE_END.split(text):
        if out and len(out) + 1 + len(sentence) > VERDICT_MAX_CHARS:
            break
        out = f"{out} {sentence}".strip()
        if len(out) >= VERDICT_MAX_CHARS // 2:
            break
    return out if len(out) <= VERDICT_MAX_CHARS else out[:VERDICT_MAX_CHARS - 1].rstrip() + "…"


def _best_round(rounds: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The round the pipeline itself ranks highest, by evolution score."""
    scored = [r for r in rounds if r["metrics"].get("evolution_score") is not None]
    if not scored:
        return None
    best = max(scored, key=lambda r: r["metrics"]["evolution_score"])
    m = best["metrics"]
    return {
        "directionId": best["directionId"],
        "roundIdx": best["roundIdx"],
        "phase": best["phase"],
        "decision": best["decision"],
        "evolutionScore": m.get("evolution_score"),
        "ic": m.get("IC"),
        "rankIc": m.get("RankIC"),
        "annualizedReturn": m.get("annualized_return"),
        "sharpe": m.get("information_ratio"),
        "maxDrawdown": m.get("max_drawdown"),
    }


def summarize_run(log_root: Path, factorlib_dir: Path, *, detail: bool = False) -> dict[str, Any]:
    log_root = Path(log_root)
    experiment_id = log_root.name
    record = read_run_record(log_root) or {}
    directions = read_json(log_root / DIRECTIONS_FILE) or {}
    state = read_json(log_root / "evolution_state.json") or {}
    rounds = _pool_rounds(log_root)
    library_path = find_library(experiment_id, record, factorlib_dir)
    library = _library_summary(library_path) if library_path else None

    progress = record.get("progress") or {}
    usage = record.get("usage")
    summary: dict[str, Any] = {
        "experimentId": experiment_id,
        "recordSource": record.get("source"),
        "status": record.get("status") or "unknown",
        "statusMessage": record.get("statusMessage"),
        "direction": record.get("direction") or directions.get("userDirection"),
        "startedAt": record.get("startedAt") or _start_from_name(experiment_id),
        "completedAt": record.get("completedAt"),
        "completedAtEstimated": bool(record.get("completedAtEstimated", True)) if record else True,
        "durationSeconds": record.get("durationSeconds"),
        "llm": record.get("llm"),
        "usage": usage,
        "roundsPlanned": progress.get("totalRounds") or (state.get("config") or {}).get("max_rounds"),
        "roundsReached": progress.get("currentRound") or state.get("current_round"),
        "rounds": {
            "total": len(rounds),
            "accepted": sum(1 for r in rounds if r["decision"] is True),
            "rejected": sum(1 for r in rounds if r["decision"] is False),
            # Runs before rejected-round feedback was kept leave these unset.
            "noFeedback": sum(1 for r in rounds if r["decision"] is None),
        } if rounds else None,
        "best": _best_round(rounds) if rounds else None,
        "library": library,
        # None for runs made before the trial ledger existed.
        "trials": trial_summary(experiment_id, Path(factorlib_dir).parent),
        "hasResults": bool(rounds) or bool(library and library["factorCount"]),
    }
    if detail:
        summary["plannedDirections"] = (
            directions.get("plannedDirections") or record.get("plannedDirections") or []
        )
        summary["settings"] = record.get("settings") or {}
        summary["evolutionConfig"] = state.get("config") or {}
        summary["scores"] = [
            {
                "createdAt": r["createdAt"],
                "directionId": r["directionId"],
                "roundIdx": r["roundIdx"],
                "phase": r["phase"],
                "decision": r["decision"],
                "rankIc": r["metrics"].get("RankIC"),
                "evolutionScore": r["metrics"].get("evolution_score"),
                # Same factor as rankIc: the round's best by evolution score.
                "annualizedReturn": r["metrics"].get("annualized_return"),
                "sharpe": r["metrics"].get("information_ratio"),
                "maxDrawdown": r["metrics"].get("max_drawdown"),
                "verdict": _verdict(r.get("hypothesisEvaluation", "")),
                "baseline": r.get("baseline"),
                "mutationMode": r.get("mutationMode"),
            }
            for r in rounds or []
        ]
    return summary


def list_runs(log_dir: Path, factorlib_dir: Path) -> list[dict[str, Any]]:
    """Every run folder, newest first."""
    folders = [p for p in Path(log_dir).glob("exp_*") if p.is_dir() and is_experiment_id(p.name)]
    return [summarize_run(p, factorlib_dir) for p in sorted(folders, key=lambda p: p.name, reverse=True)]


if __name__ == "__main__":  # quick look: python -m quantaalpha.utils.run_history
    for run in list_runs(Path("log"), Path("data/factorlib")):
        print(json.dumps({k: run[k] for k in ("experimentId", "status", "rounds", "best")}, default=str))
