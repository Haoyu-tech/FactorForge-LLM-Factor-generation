"""Library of mined single-asset factors, one file per asset and bar interval.

Every candidate ever scored stays in the file, rejected ones included: all of
them were tested on the same validation data, so all of them count when the
significance bar is set.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from statistics import NormalDist

SIGNIFICANCE = 0.05
MAX_CORRELATION = 0.7


def critical_t(trials: int) -> float:
    """Two-sided 5% critical value, Bonferroni-adjusted for every factor tried."""
    return NormalDist().inv_cdf(1.0 - SIGNIFICANCE / (2.0 * max(1, trials)))


def rejection_reasons(factor: dict, trials: int) -> list[str]:
    """Codes of the admission rules a scored factor breaks; empty when admitted."""
    train, valid = factor["train_ic"], factor["valid_ic"]
    if train["ic"] is None or valid["ic"] is None or train["ic"] * valid["ic"] <= 0:
        return ["sign"]
    reasons = []
    if abs(valid["t_stat"]) < critical_t(trials):
        reasons.append("significance")
    if (factor["valid"]["sharpe_ratio"] or 0.0) <= 0:
        reasons.append("cost")
    if (factor.get("max_correlation") or 0.0) >= MAX_CORRELATION:
        reasons.append("correlation")
    return reasons


def library_path(folder: Path, symbol: str, interval: str) -> Path:
    return folder / f"{symbol.upper()}_{interval}.json"


def load(folder: Path, symbol: str, interval: str) -> list[dict]:
    """Stored factors, judged against the number of trials so far."""
    path = library_path(folder, symbol, interval)
    if not path.is_file():
        return []
    return judge(json.loads(path.read_text(encoding="utf-8"))["factors"])


def judge(factors: list[dict]) -> list[dict]:
    judged = []
    for factor in factors:
        reasons = rejection_reasons(factor, len(factors))
        judged.append({**factor, "admitted": not reasons, "reasons": reasons})
    return judged


def save(folder: Path, symbol: str, interval: str, factors: list[dict]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    path = library_path(folder, symbol, interval)
    stored = [{k: v for k, v in f.items() if k not in ("admitted", "reasons")} for f in factors]
    partial = path.with_suffix(".partial")
    partial.write_text(json.dumps({"factors": stored}, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    os.replace(partial, path)
