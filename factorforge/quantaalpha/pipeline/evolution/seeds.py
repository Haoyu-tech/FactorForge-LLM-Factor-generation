"""Carry the best trajectories of earlier mining runs into a new run.

Every run used to start from an empty pool, so nothing learned in one run
could be built on in the next. ``load_seed_trajectories`` returns the
``top_n`` best trajectories (by evolution score) of earlier runs whose scores
are comparable with this run's:

- same market mode, universe and validation window (from the run's factor
  library metadata), so the scores were computed on the same data split;
- started after the qlib data store was last rebuilt, so a corrected data
  store invalidates results computed on the old one.

The controller offers seeds as crossover elites only (see
``EvolutionController.add_seed_trajectories``); they never join the pool.
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Optional

from quantaalpha.log import logger
from quantaalpha.utils.run_scope import library_in_scope, run_scope

from .trajectory import StrategyTrajectory

# Seeds get branch slots far from this run's own, so crossover's diversity
# scoring treats each seed as its own direction.
SEED_DIRECTION_BASE = 1000


def _data_store_time(data_dir: Optional[str]) -> Optional[datetime]:
    if not data_dir:
        return None
    calendar = Path(os.path.expanduser(data_dir)) / "calendars" / "day.txt"
    try:
        return datetime.fromtimestamp(calendar.stat().st_mtime)
    except OSError:
        return None


def _run_start(name: str) -> Optional[datetime]:
    try:
        return datetime.strptime(name, "exp_%Y%m%d_%H%M%S")
    except ValueError:
        return None


def load_seed_trajectories(
    log_dir: Path,
    factorlib_dir: Path,
    current_run: str,
    top_n: int,
    scope: Optional[dict] = None,
    data_dir: Optional[str] = None,
) -> list[StrategyTrajectory]:
    if top_n <= 0:
        return []
    from quantaalpha.utils.run_history import _library_summary, find_library
    from quantaalpha.utils.run_record import read_run_record

    scope = scope or run_scope()
    data_time = _data_store_time(data_dir if data_dir is not None else os.environ.get("QLIB_DATA_DIR"))
    candidates: list[StrategyTrajectory] = []
    for folder in sorted(Path(log_dir).glob("exp_*")):
        started = _run_start(folder.name)
        if folder.name == current_run or started is None or not (folder / "trajectory_pool.json").is_file():
            continue
        if data_time and started < data_time:
            continue  # scored on a data store that has since been rebuilt
        library_path = find_library(folder.name, read_run_record(folder), Path(factorlib_dir))
        summary = _library_summary(library_path) if library_path else None
        metadata = {
            "market_mode": (summary or {}).get("marketMode"),
            "market": (summary or {}).get("market"),
            "split_windows": (summary or {}).get("splitWindows"),
        }
        if not summary or not library_in_scope(metadata, scope, same_split=True):
            continue
        try:
            pool = json.loads((folder / "trajectory_pool.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for record in (pool.get("trajectories") or {}).values():
            try:
                trajectory = StrategyTrajectory.from_dict(record)
            except (TypeError, ValueError):
                continue
            if trajectory.is_successful():
                trajectory.extra_info = {**trajectory.extra_info, "seed_from": folder.name}
                candidates.append(trajectory)

    candidates.sort(key=lambda t: t.get_evolution_score() or 0, reverse=True)
    seeds = candidates[:top_n]
    for slot, seed in enumerate(seeds):
        seed.direction_id = SEED_DIRECTION_BASE + slot
        seed.round_idx = -1
        # Lineage indices refer to the earlier run's planning directions.
        seed.extra_info["planning_direction_ids"] = []
    logger.info(
        f"Seeds: {len(seeds)} of {len(candidates)} eligible trajectories from earlier runs "
        f"({scope['market_mode']}/{scope['market']}, validation {scope['valid']})"
    )
    return seeds
