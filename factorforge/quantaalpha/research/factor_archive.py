"""Persistent archive of the best factors found on one scope, across runs.

Each mining run used to start from nothing. The archive holds what earlier
runs found, so a new run can refine it:

- every factor admitted by the admission test (``backtest.admission``);
- every near-pass, |t| >= ``near_pass_t``, so there is something to refine
  before the first admission.

Entries are ranked admitted first, then by |t|. When the archive is over
capacity the lowest-ranked near-pass is dropped; an admitted factor never is,
and an admission is never revoked by a later retest of the same formula
against a higher bar. A factor's identity is its expression without spaces,
the key the factor zoo uses.

One JSON file per scope (see ``trial_ledger.scope_key``), written under a
file lock and replaced atomically.
"""
from __future__ import annotations

import hashlib
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from quantaalpha.log import logger
from quantaalpha.research.trial_ledger import scope_key


def expression_key(expression: str) -> str:
    return str(expression).replace(" ", "")


def archive_path(data_dir: str | Path, scope: Optional[dict[str, Any]] = None) -> Path:
    return Path(data_dir) / "archive" / f"archive_{scope_key(scope)}.json"


def _abs_t(entry: dict[str, Any]) -> float:
    try:
        return abs(float((entry.get("admission") or {}).get("t_stat")))
    except (TypeError, ValueError):
        return 0.0


def _admitted(entry: dict[str, Any]) -> bool:
    return (entry.get("admission") or {}).get("admitted") is True


def _rank(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(entries, key=lambda e: (not _admitted(e), -_abs_t(e), expression_key(e.get("expression", ""))))


class FactorArchive:
    def __init__(self, path: str | Path, capacity: int = 30, near_pass_t: float = 2.5):
        self.path = Path(path)
        self.capacity = int(capacity)
        self.near_pass_t = float(near_pass_t)

    # -- storage -----------------------------------------------------------

    def _read(self) -> dict[str, dict[str, Any]]:
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        try:
            entries = json.loads(text)["entries"]
            return {expression_key(e["expression"]): e for e in entries}
        except (ValueError, KeyError, TypeError):
            aside = self.path.with_name(f"{self.path.name}.corrupt-{datetime.now():%Y%m%d_%H%M%S}")
            try:
                os.replace(self.path, aside)
                logger.warning(f"Factor archive {self.path} was unreadable; kept as {aside.name}, starting empty")
            except OSError:
                pass
            return {}

    def _write(self, entries: dict[str, dict[str, Any]]) -> None:
        payload = {"updated_at": datetime.now().isoformat(timespec="seconds"), "entries": _rank(list(entries.values()))}
        staged = self.path.with_suffix(self.path.suffix + f".tmp.{os.getpid()}")
        staged.write_text(json.dumps(payload, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        os.replace(staged, self.path)

    def _locked(self, change):
        """Run ``change(entries) -> result`` on the current file contents and save them."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_suffix(self.path.suffix + ".lock"), "a+", encoding="utf-8") as lock:
            try:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            except ImportError:  # pragma: no cover - Windows
                fcntl = None
            try:
                entries = self._read()
                result = change(entries)
                self._write(entries)
                return result
            finally:
                if fcntl is not None:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    # -- reading -----------------------------------------------------------

    def entries(self) -> list[dict[str, Any]]:
        return _rank(list(self._read().values()))

    def refinement_targets(self, k: int) -> list[dict[str, Any]]:
        """Up to ``k`` entries to refine next: fewest refinements first, then rank."""
        if k <= 0:
            return []
        ranked = self.entries()
        order = sorted(range(len(ranked)), key=lambda i: (int(ranked[i].get("refined", 0)), i))
        return [ranked[i] for i in order[:k]]

    # -- writing -----------------------------------------------------------

    def offer(self, entry: dict[str, Any]) -> bool:
        """Insert or update ``entry``; True if it is in the archive afterwards."""
        if not entry.get("expression"):
            return False
        key = expression_key(entry["expression"])
        if not (_admitted(entry) or _abs_t(entry) >= self.near_pass_t):
            return False
        now = datetime.now().isoformat(timespec="seconds")

        def change(entries):
            previous = entries.get(key)
            merged = {**(previous or {}), **entry, "updated_at": now}
            merged["added_at"] = (previous or {}).get("added_at", now)
            merged["refined"] = int((previous or {}).get("refined", 0))
            if previous and _admitted(previous) and not _admitted(entry):
                merged["admission"] = previous["admission"]  # admissions are not revoked
            entries[key] = merged
            ranked = _rank(list(entries.values()))
            while len(ranked) > self.capacity:
                droppable = [e for e in ranked if not _admitted(e)]
                if not droppable:
                    break
                dropped = droppable[-1]
                ranked.remove(dropped)
                del entries[expression_key(dropped["expression"])]
            return key in entries

        return self._locked(change)

    def annotate(self, expression: str, **fields: Any) -> None:
        """Set extra fields (e.g. the evaluator's feedback) on an existing entry."""
        key = expression_key(expression)

        def change(entries):
            if key in entries:
                entries[key].update(fields)

        if self.path.exists():
            self._locked(change)

    def mark_refined(self, expression: str) -> None:
        key = expression_key(expression)

        def change(entries):
            if key in entries:
                entries[key]["refined"] = int(entries[key].get("refined", 0)) + 1
                entries[key]["last_refined_at"] = datetime.now().isoformat(timespec="seconds")

        if self.path.exists():
            self._locked(change)


def entry_to_trajectory(entry: dict[str, Any], slot: int):
    """An archive entry as a seed trajectory: a crossover elite and a refinement parent."""
    from quantaalpha.pipeline.evolution.seeds import SEED_DIRECTION_BASE
    from quantaalpha.pipeline.evolution.trajectory import RoundPhase, StrategyTrajectory

    source = entry.get("source") or {}
    digest = hashlib.md5(expression_key(entry["expression"]).encode()).hexdigest()[:10]
    extra: dict[str, Any] = {
        "seed_from": source.get("experiment_id"),
        "planning_direction_ids": [],
        "admission": dict(entry.get("admission") or {}),
        "archive_expression": entry["expression"],
    }
    if entry.get("best_factor"):
        extra["best_factor"] = entry["best_factor"]
    return StrategyTrajectory(
        trajectory_id=f"archive_{digest}",
        direction_id=SEED_DIRECTION_BASE + slot,
        round_idx=-1,
        phase=RoundPhase.ORIGINAL,
        hypothesis=str(entry.get("hypothesis") or ""),
        factors=[{
            "name": entry.get("name") or "archived_factor",
            "expression": entry["expression"],
            "description": entry.get("description") or "",
        }],
        backtest_metrics=dict(entry.get("backtest_metrics") or {}),
        feedback=str(entry.get("feedback") or ""),
        extra_info=extra,
    )
