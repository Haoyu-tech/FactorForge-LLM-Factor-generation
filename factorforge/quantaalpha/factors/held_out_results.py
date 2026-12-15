"""Held-out test results, kept outside the factor libraries.

Mining reads the factor libraries (the factor zoo, seeds, the quality score).
If test-period results sat in those files, one careless line would let each
run learn from the test period, and the held-out results would stop meaning
anything. So a factor's test result lives here instead, one JSON file per
library under ``data/held_out/``, and only ``factors.split_evaluation`` (run by
the app on request, after mining) opens it; ``tests/test_test_period_wall.py``
enforces that.

Every request for a test result is logged in ``data/held_out/access_log.jsonl``,
so it is known how often the held-out period has been looked at.
"""
from __future__ import annotations

import json
import os
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

FOLDER = "held_out"
ACCESS_LOG = "access_log.jsonl"


def _folder(project_root: str | Path) -> Path:
    return Path(project_root) / "data" / FOLDER


def store_path(project_root: str | Path, library_path: str | Path) -> Path:
    return _folder(project_root) / f"test_results_{Path(library_path).stem}.json"


@contextmanager
def _locked(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(path.suffix + ".lock"), "a+", encoding="utf-8") as lock:
        try:
            import fcntl
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        except ImportError:  # pragma: no cover - Windows
            fcntl = None
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def _read_all(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def read(project_root: str | Path, library_path: str | Path, factor_id: str) -> Optional[dict[str, Any]]:
    result = _read_all(store_path(project_root, library_path)).get(factor_id)
    return result if isinstance(result, dict) else None


def write_many(project_root: str | Path, library_path: str | Path, results: dict[str, dict[str, Any]]) -> None:
    path = store_path(project_root, library_path)
    with _locked(path):
        stored = _read_all(path)
        stored.update(results)
        staged = path.with_suffix(path.suffix + f".tmp.{os.getpid()}")
        staged.write_text(json.dumps(stored, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
        os.replace(staged, path)


def write(project_root: str | Path, library_path: str | Path, factor_id: str, result: dict[str, Any]) -> None:
    write_many(project_root, library_path, {factor_id: result})


def move_out_of_library(payload: dict[str, Any], project_root: str | Path, library_path: str | Path) -> int:
    """Move test results saved inside a library payload into the store.

    Returns how many moved; the caller saves the payload when it is not zero.
    """
    moved = {}
    for factor_id, factor in (payload.get("factors") or {}).items():
        stored = factor.get("split_results") if isinstance(factor, dict) else None
        if isinstance(stored, dict) and "test" in stored:
            moved[factor_id] = stored.pop("test")
    if moved:
        write_many(project_root, library_path, moved)
    return len(moved)


def log_access(project_root: str | Path, library: str, factor_id: str, *, cache_hit: bool, forced: bool) -> None:
    """Record one request for a factor's test result."""
    path = _folder(project_root) / ACCESS_LOG
    row = {"time": datetime.now().isoformat(timespec="seconds"), "library": str(library),
           "factor_id": str(factor_id), "cache_hit": bool(cache_hit), "forced": bool(forced)}
    with _locked(path):
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def access_log(project_root: str | Path) -> list[dict[str, Any]]:
    try:
        lines = (_folder(project_root) / ACCESS_LOG).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return []
    rows = []
    for line in lines:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return rows
