"""Held-out test results live outside the factor libraries, and every opening is logged."""
import asyncio
import importlib.util
import json
from pathlib import Path

import pytest

from quantaalpha.factors import held_out_results as held_out
from quantaalpha.factors import split_evaluation
from quantaalpha.factors.signal_cache import formula_revision

APP_PATH = Path(__file__).resolve().parents[1] / "frontend-v2" / "backend" / "app.py"
NAME = "all_factors_library_us_crsp_all_p5_test.json"
EXPRESSION = "RANK($close)"
METADATA = {"market_mode": "us", "market": "crsp_all_p5",
            "split_windows": {"valid": ["2011-01-01", "2014-12-31"], "test": ["2015-01-01", "2025-12-31"]}}


@pytest.fixture(scope="module")
def app_module():
    spec = importlib.util.spec_from_file_location("factorforge_backend_app_held_out", APP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _library(root, factors):
    path = root / "data" / "factorlib" / NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"metadata": METADATA, "factors": factors}))
    return path


def _result(split, start, end, key="K"):
    # A current saved result carries cost-sensitivity curves; one without them is recomputed.
    return {"split": split, "startDate": start, "endDate": end, "metrics": {"x": 1.0},
            "formulaRevision": formula_revision(EXPRESSION), "settingsKey": key, "costSensitivity": {}}


def test_a_test_result_is_stored_outside_the_library(tmp_path):
    library = _library(tmp_path, {})
    before = library.read_text()
    held_out.write(tmp_path, library, "f1", {"split": "test", "metrics": {"x": 1.0}})
    assert held_out.read(tmp_path, library, "f1") == {"split": "test", "metrics": {"x": 1.0}}
    assert held_out.read(tmp_path, library, "f2") is None
    assert library.read_text() == before
    assert held_out.store_path(tmp_path, library).parent == tmp_path / "data" / "held_out"


def test_every_opening_of_a_test_result_is_logged(tmp_path):
    held_out.log_access(tmp_path, NAME, "f1", cache_hit=False, forced=False)
    held_out.log_access(tmp_path, NAME, "f1", cache_hit=True, forced=False)
    rows = held_out.access_log(tmp_path)
    assert [row["cache_hit"] for row in rows] == [False, True]
    assert rows[0]["library"] == NAME and rows[0]["factor_id"] == "f1" and rows[0]["time"]


def test_legacy_test_results_move_out_of_a_library_payload(tmp_path):
    library = tmp_path / NAME
    payload = {"factors": {
        "f1": {"split_results": {"valid": {"a": 1}, "test": {"b": 2}}},
        "f2": {"split_results": {"valid": {"a": 3}}},
        "f3": "not a factor record",
    }}
    assert held_out.move_out_of_library(payload, tmp_path, library) == 1
    assert payload["factors"]["f1"]["split_results"] == {"valid": {"a": 1}}
    assert held_out.read(tmp_path, library, "f1") == {"b": 2}
    assert held_out.move_out_of_library(payload, tmp_path, library) == 0


def test_split_evaluation_keeps_test_results_out_of_the_library_record(tmp_path):
    library = tmp_path / NAME
    factor = {"split_results": {"test": {"legacy": True}}}
    split_evaluation._keep_result(factor, "f1", "valid", {"v": 1}, library, tmp_path)
    split_evaluation._keep_result(factor, "f1", "test", {"t": 1}, library, tmp_path)
    assert factor["split_results"] == {"valid": {"v": 1}}
    assert held_out.read(tmp_path, library, "f1") == {"t": 1}
    assert split_evaluation._cached_result(factor, "f1", "test", library, tmp_path) == {"t": 1}
    assert split_evaluation._cached_result(factor, "f1", "valid", library, tmp_path) == {"v": 1}


def test_the_app_moves_legacy_test_results_out_of_every_library(app_module, tmp_path, monkeypatch):
    library = _library(tmp_path, {"f1": {
        "factor_id": "f1", "factor_name": "f1", "factor_expression": EXPRESSION,
        "split_results": {"valid": _result("valid", "2011-01-01", "2014-12-31"),
                          "test": _result("test", "2015-01-01", "2025-12-31")},
    }})
    monkeypatch.setattr(app_module, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(app_module, "_find_factor_jsons", lambda: [str(library)])
    app_module._prune_stale_factor_split_caches()
    stored = json.loads(library.read_text())["factors"]["f1"]["split_results"]
    assert set(stored) == {"valid"}
    assert held_out.read(tmp_path, library, "f1")["split"] == "test"


def test_the_app_logs_each_test_split_request_and_reads_its_cache_from_the_store(app_module, tmp_path, monkeypatch):
    library = _library(tmp_path, {"f1": {"factor_id": "f1", "factor_expression": EXPRESSION}})
    held_out.write(tmp_path, library, "f1", _result("test", "2015-01-01", "2025-12-31"))
    monkeypatch.setattr(app_module, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(app_module, "tasks", {})
    monkeypatch.setattr(app_module, "_split_evaluation_env", lambda *_: {
        "TEST_START_DATE": "2015-01-01", "TEST_END_DATE": "2025-12-31",
        "VALID_START_DATE": "2011-01-01", "VALID_END_DATE": "2014-12-31"})
    monkeypatch.setattr(split_evaluation, "split_settings_key", lambda *_, **__: "K")
    monkeypatch.setattr(split_evaluation, "evaluate_factor_split", lambda *_, **__: {"split": "?"})

    response = asyncio.run(app_module.get_factor_split_evaluation("f1", split="test", library=NAME, force=False))
    asyncio.run(app_module.get_factor_split_evaluation("f1", split="valid", library=NAME, force=False))

    assert response.data["cacheHit"] is True
    (row,) = held_out.access_log(tmp_path)
    assert row["factor_id"] == "f1" and row["library"] == NAME and row["cache_hit"] is True


def _test_split_with_tasks(app_module, tmp_path, monkeypatch, running_tasks):
    library = _library(tmp_path, {"f1": {"factor_id": "f1", "factor_expression": EXPRESSION}})
    held_out.write(tmp_path, library, "f1", _result("test", "2015-01-01", "2025-12-31"))
    monkeypatch.setattr(app_module, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(app_module, "tasks", running_tasks)
    monkeypatch.setattr(app_module, "_split_evaluation_env", lambda *_: {
        "TEST_START_DATE": "2015-01-01", "TEST_END_DATE": "2025-12-31"})
    monkeypatch.setattr(split_evaluation, "split_settings_key", lambda *_, **__: "K")
    monkeypatch.setattr(split_evaluation, "evaluate_factor_split", lambda *_, **__: {"split": "test"})
    return asyncio.run(app_module.get_factor_split_evaluation("f1", split="test", library=NAME, force=False))


@pytest.mark.parametrize("task_type", ["backtest", "wrds_build", "benchmark_run"])
def test_a_running_non_mining_task_leaves_the_test_split_open(app_module, tmp_path, monkeypatch, task_type):
    # The lock keeps test results out of LLM feedback and evolution selection;
    # a backtest, data build or benchmark run feeds neither.
    running = {"t1": {"taskId": "t1", "type": task_type, "status": "running", "config": {}}}
    response = _test_split_with_tasks(app_module, tmp_path, monkeypatch, running)
    assert response.data["cacheHit"] is True


@pytest.mark.parametrize("status", ["running", "pending"])
def test_an_active_mining_run_keeps_the_test_split_locked(app_module, tmp_path, monkeypatch, status):
    from fastapi import HTTPException

    mining = {"m1": {"taskId": "m1", "status": status, "config": {"direction": "价量因子挖掘"}}}
    with pytest.raises(HTTPException) as raised:
        _test_split_with_tasks(app_module, tmp_path, monkeypatch, mining)
    assert raised.value.status_code == 409
    assert held_out.access_log(tmp_path) == []
