"""Safe cleanup of disposable QuantaAlpha mining artifacts."""
from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path
from typing import Iterable, Mapping


_MD5_FILE = re.compile(r"^[0-9a-f]{32}\.pkl$", re.IGNORECASE)


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (OSError, ValueError):
        return False


def _size(path: Path) -> int:
    if not path.exists():
        return 0
    if path.is_file() or path.is_symlink():
        try:
            return path.stat().st_size
        except OSError:
            return 0
    total = 0
    for child in path.rglob("*"):
        if child.is_file() and not child.is_symlink():
            try:
                total += child.stat().st_size
            except OSError:
                pass
    return total


def _old_enough(path: Path, hours: float, now: float) -> bool:
    try:
        return now - path.stat().st_mtime >= max(hours, 0.0) * 3600
    except OSError:
        return False


def _remove(path: Path, *, allowed_root: Path, dry_run: bool) -> int:
    if not _inside(path, allowed_root) or path.resolve() == allowed_root.resolve():
        return 0
    amount = _size(path)
    if dry_run:
        return amount
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=False)
    else:
        path.unlink(missing_ok=True)
    return amount


def _referenced_factor_caches(
    factorlib_dir: Path, environment: Mapping[str, str], project_root: Path,
) -> tuple[set[str], set[str]]:
    """Return the signals needed by the newest library of each market universe.

    Historical library JSON files already contain their saved charts and
    statistics. Keeping a full daily stock-by-factor signal for every old
    snapshot made disk use grow by roughly one large file per mined factor.
    If an old factor later needs a new split or heatmap, its signal can be
    reconstructed from the stored expression on demand.

    Signals live in one folder per store, universe and store build (see
    ``quantaalpha.factors.signal_cache``). Returns the referenced files as
    ``"<scope>/<md5>.pkl"`` and the universes whose store could not be read
    (for example an unmounted volume); nothing of theirs is removed.
    """
    from quantaalpha.factors.signal_cache import (
        cache_scope, expression_key, library_market, library_store_env,
        store_and_market, store_built_at,
    )

    newest: dict[tuple[str, str], tuple[float, Path, dict]] = {}
    for library in factorlib_dir.glob("all_factors_library*.json"):
        try:
            payload = json.loads(library.read_text(encoding="utf-8"))
        except Exception:
            continue
        scope = library_market(library, payload if isinstance(payload, dict) else {})
        modified = library.stat().st_mtime
        if scope not in newest or modified > newest[scope][0]:
            newest[scope] = (modified, library, payload)

    referenced: set[str] = set()
    unreadable: set[str] = set()
    for _, library, payload in newest.values():
        env = library_store_env(library, payload, environment, project_root)
        store, market = store_and_market(env)
        if not store or store_built_at(store, project_root) is None:
            unreadable.add(market)
            continue
        folder = cache_scope(store, market, project_root)
        for factor in (payload.get("factors", {}) or {}).values():
            expression = str(factor.get("factor_expression", "")).strip()
            if expression:
                referenced.add(f"{folder}/{expression_key(expression)}.pkl")
    return referenced, unreadable


def cleanup_mining_artifacts(
    project_root: str | Path,
    *,
    finished_workspace: str | Path | None = None,
    finished_pickle_cache: str | Path | None = None,
    finished_log_root: str | Path | None = None,
    stale_hours: float = 24.0,
    log_cache_hours: float = 6.0,
    orphan_factor_cache_hours: float = 24.0,
    environment: Mapping[str, str] | None = None,
    dry_run: bool = False,
) -> dict:
    """Remove disposable caches without touching datasets or published results."""
    project = Path(project_root).resolve()
    data_root = project / "data"
    log_root = project / "log"
    now = time.time()
    removed: list[dict] = []

    def remove(path: Path, category: str, allowed_root: Path):
        if not path.exists():
            return
        amount = _remove(path, allowed_root=allowed_root, dry_run=dry_run)
        if amount or not path.exists():
            removed.append({"category": category, "path": str(path), "bytes": amount})

    # The just-finished job is safe to delete immediately: factors needed by
    # the library have already been copied into the stable MD5 factor cache.
    for raw, prefix in (
        (finished_workspace, "workspace_exp_"),
        (finished_pickle_cache, "pickle_cache_exp_"),
    ):
        if not raw:
            continue
        path = Path(raw).resolve()
        if path.name.startswith(prefix) and _inside(path, data_root):
            remove(path, "finished_task", data_root)

    # Sweep abandoned per-experiment workspaces and pickle caches under any
    # configured results root inside project/data.
    for pattern in ("workspace_exp_*", "pickle_cache_exp_*"):
        for path in data_root.glob(f"**/{pattern}"):
            if _old_enough(path, stale_hours, now):
                remove(path, "stale_task", data_root)

    # Immediately clear parallel-worker caches from the just-finished run,
    # while retaining its readable logs, state and trajectory summaries.
    if finished_log_root:
        finished_log = Path(finished_log_root).resolve()
        if _inside(finished_log, log_root):
            for path in finished_log.glob("pickle_cache_*"):
                remove(path, "finished_log_pickle_cache", log_root)

    # Parallel workers place large pickle caches inside dated log folders.
    # Delete only those cache directories; keep readable logs and trajectories.
    if log_root.exists():
        for path in log_root.glob("*/pickle_cache_*"):
            if _old_enough(path, log_cache_hours, now):
                remove(path, "log_pickle_cache", log_root)

    # Keep full signals for each market's newest library, in the folder of the
    # store build it is read from. Historical JSONs keep their compact
    # charts/statistics; a missing old signal is rebuilt lazily. Folders of an
    # earlier store build are no longer read, so their files are orphans.
    # Files directly under factor_cache use the retired formula-only key or
    # the backtest's dataset key and are never referenced.
    from quantaalpha.factors.signal_cache import scope_market

    factor_cache = project / "data" / "results" / "factor_cache"
    referenced, unreadable = _referenced_factor_caches(
        project / "data" / "factorlib",
        os.environ if environment is None else environment,
        project,
    )
    if factor_cache.exists():
        for path in factor_cache.glob("*.pkl"):
            if _MD5_FILE.match(path.name) and _old_enough(path, orphan_factor_cache_hours, now):
                remove(path, "orphan_factor_cache", factor_cache)
        for folder in factor_cache.iterdir():
            if not folder.is_dir() or scope_market(folder.name) in unreadable:
                continue
            for path in folder.glob("*.pkl"):
                if (_MD5_FILE.match(path.name)
                        and f"{folder.name}/{path.name}" not in referenced
                        and _old_enough(path, orphan_factor_cache_hours, now)):
                    remove(path, "orphan_factor_cache", factor_cache)
            if not dry_run and not any(folder.iterdir()):
                folder.rmdir()

    # Split-evaluation inputs live in one folder per store build too. A folder
    # no newest library is read from (an earlier build) is never read again.
    split_inputs = project / "data" / "results" / "split_inputs"
    if split_inputs.exists():
        current = {item.split("/", 1)[0] for item in referenced}
        for folder in split_inputs.iterdir():
            if (folder.is_dir() and folder.name not in current
                    and scope_market(folder.name) not in unreadable
                    and _old_enough(folder, orphan_factor_cache_hours, now)):
                remove(folder, "orphan_split_inputs", split_inputs)

    total = sum(item["bytes"] for item in removed)
    return {
        "dry_run": dry_run,
        "removed_count": len(removed),
        "bytes_freed": total,
        "gigabytes_freed": round(total / (1024 ** 3), 3),
        "items": removed,
    }
