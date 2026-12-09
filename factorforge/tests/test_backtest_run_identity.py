"""A finished backtest shows its own metrics, never another run's.

Every run writes into one shared results folder. The app used to load the
newest metrics file there, so run A could display run B's results.
"""
import importlib.util
import json
import os
from pathlib import Path

import pytest
import yaml

APP_PATH = Path(__file__).resolve().parents[1] / "frontend-v2" / "backend" / "app.py"


@pytest.fixture(scope="module")
def app_module():
    spec = importlib.util.spec_from_file_location("factorforge_backend_app_run_identity", APP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _results_folder(tmp_path):
    output = tmp_path / "results"
    output.mkdir()
    config = tmp_path / "backtest.yaml"
    config.write_text(yaml.safe_dump({"experiment": {"output_dir": str(output)}}))
    return output, config


def _write(output, stem, run_id, ic, mtime):
    path = output / f"{stem}_backtest_metrics.json"
    payload = {"metrics": {"IC": ic}, "experiment_name": stem}
    if run_id is not None:
        payload["run_id"] = run_id
    path.write_text(json.dumps(payload))
    os.utime(path, (mtime, mtime))
    return path


def test_a_run_loads_its_own_metrics_not_the_newest(tmp_path, app_module):
    output, config = _results_folder(tmp_path)
    _write(output, "run_a", "task-a", 0.10, 1_000)
    _write(output, "run_b", "task-b", 0.90, 2_000)  # newer, another run
    task = {"taskId": "task-a", "config": {"configPath": str(config)}, "metrics": {}}
    app_module._load_backtest_results(task)
    assert task["metrics"]["IC"] == 0.10


def test_a_run_without_its_own_file_shows_no_metrics(tmp_path, app_module):
    output, config = _results_folder(tmp_path)
    _write(output, "run_b", "task-b", 0.90, 2_000)
    _write(output, "legacy", None, 0.50, 3_000)  # written before run ids
    task = {"taskId": "task-a", "config": {"configPath": str(config)}, "metrics": {}}
    app_module._load_backtest_results(task)
    assert task["metrics"] == {}


def test_the_backtest_runner_records_its_run_id(tmp_path, monkeypatch):
    from quantaalpha.backtest import retention
    from quantaalpha.backtest import runner as R

    monkeypatch.setattr(retention, "enforce_backtest_retention", lambda *args, **kwargs: {})
    backtest = object.__new__(R.BacktestRunner)
    backtest.config = {
        "experiment": {"output_dir": str(tmp_path)},
        "data": {"start_time": "2000-01-01", "end_time": "2020-12-31", "market": "sp500"},
        "dataset": {"segments": {"test": ["2015-01-01", "2020-12-31"]}},
        "backtest": {"backtest": {"start_time": "2015-01-01", "end_time": "2020-12-31", "benchmark": None}},
    }
    backtest._save_results({"IC": 0.1}, "exp", "custom", 3, 1.0, output_name="run_a", run_id="task-a")
    saved = json.loads((tmp_path / "run_a_backtest_metrics.json").read_text())
    assert saved["run_id"] == "task-a"


def test_both_backtest_commands_accept_a_run_id():
    from quantaalpha.backtest import kelly_expanding, run_backtest

    for module in (run_backtest, kelly_expanding):
        assert "--run-id" in Path(module.__file__).read_text(encoding="utf-8")
