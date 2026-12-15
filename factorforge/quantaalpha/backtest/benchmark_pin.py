"""The pinned benchmark among the saved backtest results.

``pinned.json`` in the results folder names one Kelly-only run as the
benchmark that other runs are compared with. Retention never removes a pinned
run, so the benchmark outlives the newest-N rule that clears the rest.
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

PIN_FILE = "pinned.json"
METRICS_SUFFIX = "_backtest_metrics.json"
PREDICTIONS_SUFFIX = "_predictions.parquet"
# Lasso/PLS coefficients at every refit. Refits inside the test period are fitted
# on test-period returns, so only the backtest modules may name this file.
COEFFICIENTS_SUFFIX = "_coefficients.parquet"
# Files a run writes next to its metrics file; they live and die with it.
COMPANION_SUFFIXES = (PREDICTIONS_SUFFIX, "_cumulative_excess.csv", COEFFICIENTS_SUFFIX)
BENCHMARK_SOURCE = "kelly_jkp"


def read_pins(folder: str | Path) -> dict[str, Any]:
    try:
        payload = json.loads((Path(folder) / PIN_FILE).read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def pinned_stems(folder: str | Path) -> set[str]:
    return {
        entry["stem"] for entry in read_pins(folder).values()
        if isinstance(entry, dict) and isinstance(entry.get("stem"), str)
    }


def benchmark_stem(folder: str | Path) -> Optional[str]:
    entry = read_pins(folder).get("benchmark")
    return entry.get("stem") if isinstance(entry, dict) else None


def pin_benchmark(folder: str | Path, stem: str) -> dict[str, Any]:
    """Pin the saved Kelly-only run ``stem`` as the benchmark; returns the pin."""
    folder = Path(folder)
    metrics = folder / f"{stem}{METRICS_SUFFIX}"
    if not stem or Path(stem).name != stem or not metrics.is_file():
        raise FileNotFoundError(f"No saved run {stem!r} in {folder}")
    payload = json.loads(metrics.read_text(encoding="utf-8"))
    source = payload.get("factor_source")
    if source != BENCHMARK_SOURCE:
        raise ValueError(f"Only a Kelly-only run can be the benchmark; {stem} is {source!r}")
    entry = {
        "stem": stem,
        "run_id": payload.get("run_id"),
        "pinned_at": datetime.now().isoformat(timespec="seconds"),
    }
    pins = read_pins(folder)
    pins["benchmark"] = entry
    staged = folder / f"{PIN_FILE}.tmp.{os.getpid()}"
    staged.write_text(json.dumps(pins, indent=1), encoding="utf-8")
    os.replace(staged, folder / PIN_FILE)
    return entry
