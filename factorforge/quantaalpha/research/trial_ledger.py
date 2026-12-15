"""Append-only record of every candidate factor a mining run tries.

The admission test's multiple-testing bar depends on how many factors have
been tried, so every candidate the LLM proposes is written here once, at its
final outcome, whether or not it ever reached a backtest:

    gate_rejected    rejected by the quality gate before any code was written
    code_failed      the generated code produced no values
    unusable_values  values with no finite entries or no cross-sectional variation
    tested           went through the admission test (see ``backtest.admission``)
    untested         evaluated by the run, but the admission test was unavailable

One file per scope: market mode, universe and the admission sample (training
start to validation end). Runs on the same scope share the file, so the count
N is cumulative across runs. Lines are numbered under a file lock, because
parallel rounds write from several processes.
"""
from __future__ import annotations

import json
import os
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

import pandas as pd

OUTCOMES = ("gate_rejected", "code_failed", "unusable_values", "tested", "untested")


def admission_scope(env: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    env = os.environ if env is None else env
    raw = str(env.get("MARKET_MODE", "us")).lower()
    market_mode = raw if raw in {"us", "cn", "crypto"} else "us"
    default_market = {"us": "sp500", "cn": "csi300", "crypto": "binance_usdm"}[market_mode]
    return {
        "market_mode": market_mode,
        "market": env.get("QLIB_MARKET") or default_market,
        "sample": [env.get("TRAIN_START_DATE"), env.get("VALID_END_DATE")],
    }


def _month(value: Any) -> str:
    try:
        return pd.Timestamp(value).strftime("%Y%m")
    except (TypeError, ValueError):
        return "unknown"


def scope_key(scope: Optional[dict[str, Any]] = None) -> str:
    scope = scope or admission_scope()
    start, end = (list(scope.get("sample") or []) + [None, None])[:2]
    key = f"{scope['market_mode']}_{scope['market']}_{_month(start)}_{_month(end)}"
    return "".join(c if c.isalnum() or c in "_-" else "_" for c in key)


def ledger_path(data_dir: str | Path, scope: Optional[dict[str, Any]] = None) -> Path:
    return Path(data_dir) / "ledger" / f"trials_{scope_key(scope)}.jsonl"


class TrialLedger:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _count_lines(self) -> int:
        try:
            with open(self.path, "rb") as handle:
                return sum(1 for line in handle if line.strip())
        except FileNotFoundError:
            return 0

    def count(self) -> int:
        """Every trial recorded so far. An unreadable line is still a trial."""
        return self._count_lines()

    def record(self, trial: dict[str, Any],
               decide: Optional[Callable[[int], dict[str, Any]]] = None) -> dict[str, Any]:
        """Append one trial and return it with its number ``n``.

        ``decide(n)`` runs under the lock with the count that includes this
        trial, so an admission decision is made against exactly the N it is
        recorded with.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_suffix(self.path.suffix + ".lock"), "a+", encoding="utf-8") as lock:
            try:
                import fcntl
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            except ImportError:  # pragma: no cover - Windows
                fcntl = None
            try:
                n = self._count_lines() + 1
                row = {**trial, "n": n, "recorded_at": datetime.now().isoformat(timespec="seconds")}
                if decide is not None:
                    row.update(decide(n))
                with open(self.path, "a", encoding="utf-8") as handle:
                    handle.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
                return row
            finally:
                if fcntl is not None:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)

    def read(self) -> list[dict[str, Any]]:
        rows = []
        try:
            with open(self.path, encoding="utf-8") as handle:
                for line in handle:
                    if not line.strip():
                        continue
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if isinstance(row, dict):
                        rows.append(row)
        except FileNotFoundError:
            pass
        return rows

    def summary(self, experiment_id: Optional[str] = None) -> dict[str, Any]:
        """Counts for one run (or the whole scope) plus the scope's cumulative N."""
        rows = self.read()
        own = [r for r in rows if experiment_id is None or r.get("experiment_id") == experiment_id]
        outcomes = Counter(str(r.get("outcome")) for r in own)
        return {
            "tried": len(own),
            "tested": outcomes.get("tested", 0),
            "admitted": sum(1 for r in own if r.get("admitted") is True),
            "byOutcome": dict(sorted(outcomes.items())),
            "cumulativeTrials": self.count(),
        }
