import json
import os
import time
from pathlib import Path

from quantaalpha.factors.signal_cache import cache_scope, signal_cache_path
from quantaalpha.utils.cache_cleanup import cleanup_mining_artifacts


def _store(path: Path, built_at: str) -> Path:
    (path / "calendars").mkdir(parents=True, exist_ok=True)
    (path / "calendars" / "day.txt").write_text("2025-12-31\n", encoding="utf-8")
    (path / "wrds_manifest.json").write_text(json.dumps({"built_at_utc": built_at}), encoding="utf-8")
    return path


def _age(path: Path, hours: float = 48) -> None:
    old = time.time() - hours * 3600
    os.utime(path, (old, old))


def test_cleanup_keeps_referenced_factor_and_datasets(tmp_path):
    project = tmp_path / "project"
    factorlib = project / "data/factorlib"
    cache = project / "data/results/factor_cache"
    workspace = project / "data/results/workspace_exp_done"
    qlib = _store(project / "data/qlib/wrds_sp500", "2026-11-09T21:24:03+00:00")
    log_cache = project / "log/2026-01-01/pickle_cache_0"
    for path in (factorlib, cache, workspace, log_cache):
        path.mkdir(parents=True, exist_ok=True)
    env = {"WRDS_QLIB_DATA_DIR": str(qlib)}
    expression = "RANK($close)"
    keep = signal_cache_path(cache, cache_scope(qlib, "sp500"), expression)
    orphan = keep.parent / ("f" * 32 + ".pkl")
    legacy = cache / ("e" * 32 + ".pkl")  # retired formula-only key
    keep.parent.mkdir(parents=True)
    for path in (keep, orphan, legacy):
        path.write_bytes(b"x")
    (workspace / "large.tmp").write_bytes(b"workspace")
    (log_cache / "cache.pkl").write_bytes(b"log")
    factorlib.joinpath("all_factors_library_x.json").write_text(json.dumps({
        "metadata": {"market_mode": "us", "market": "sp500"},
        "factors": {"1": {"factor_expression": expression}},
    }), encoding="utf-8")
    for path in (keep, orphan, legacy, log_cache):
        _age(path)
    result = cleanup_mining_artifacts(
        project, finished_workspace=workspace,
        stale_hours=1, log_cache_hours=1,
        orphan_factor_cache_hours=1, environment=env,
    )
    assert not workspace.exists()
    assert not log_cache.exists()
    assert not orphan.exists()
    assert not legacy.exists()
    assert keep.exists()
    assert (qlib / "calendars" / "day.txt").exists()
    assert result["bytes_freed"] > 0


def test_cleanup_drops_old_store_build_and_spares_unmounted_store(tmp_path):
    project = tmp_path / "project"
    factorlib = project / "data/factorlib"
    cache = project / "data/results/factor_cache"
    factorlib.mkdir(parents=True)
    sp500 = _store(tmp_path / "wrds_sp500", "2026-11-09T21:24:03+00:00")
    crsp = _store(tmp_path / "wrds_crsp_all", "2026-12-01T11:20:00+00:00")
    expression = "RANK($close)"
    for market in ("sp500", "crsp_all_p5"):
        factorlib.joinpath(f"all_factors_library_{market}.json").write_text(json.dumps({
            "metadata": {"market_mode": "us", "market": market},
            "factors": {"1": {"factor_expression": expression}},
        }), encoding="utf-8")
    env = {"WRDS_QLIB_DATA_DIR": str(sp500), "WRDS_ALL_QLIB_DATA_DIR": str(crsp)}

    old_sp500 = signal_cache_path(cache, cache_scope(sp500, "sp500"), expression)
    crsp_file = signal_cache_path(cache, cache_scope(crsp, "crsp_all_p5"), expression)
    for path in (old_sp500, crsp_file):
        path.parent.mkdir(parents=True)
        path.write_bytes(b"x")
        _age(path)

    # The S&P 500 store is rebuilt, so the folder of the old build is stale;
    # the CRSP volume is unmounted, so nothing of CRSP's may be judged.
    _store(sp500, "2026-12-08T07:03:58+00:00")
    for path in crsp.rglob("*"):
        if path.is_file():
            path.unlink()

    cleanup_mining_artifacts(project, orphan_factor_cache_hours=1, environment=env)
    assert not old_sp500.exists()
    assert not old_sp500.parent.exists()
    assert crsp_file.exists()
