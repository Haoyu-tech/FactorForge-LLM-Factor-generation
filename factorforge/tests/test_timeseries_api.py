"""Routes of the time-series backtest."""
import json
import time

import numpy as np
import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from quantaalpha.timeseries.api import create_router, library_formulas

SEGMENTS = {"train": ["2020-01-01", "2020-04-30"], "valid": ["2020-05-01", "2020-06-30"],
            "test": ["2020-07-01", "2020-08-31"]}
BODY = {"symbol": "BTCUSDT", "interval": "1h", "segments": SEGMENTS,
        "formulas": [{"name": "momentum", "expression": "$close / DELAY($close, 24) - 1"}]}


@pytest.fixture
def client(tmp_path, monkeypatch):
    data = tmp_path / "bars"
    data.mkdir()
    index = pd.date_range("2020-01-01", "2020-10-01", freq="h", inclusive="left")
    close = 100 * np.exp(np.cumsum(np.random.default_rng(1).normal(0, 0.005, len(index))))
    open_ = np.r_[100.0, close[:-1]]
    pd.DataFrame({"timestamp": (index - pd.Timestamp(0)) // pd.Timedelta(milliseconds=1), "open": open_,
                  "high": np.maximum(open_, close), "low": np.minimum(open_, close), "close": close,
                  "volume": 1.0 + np.arange(len(index)) % 5}).to_csv(data / "btc_usdt_perp_1h_x.csv", index=False)
    import quantaalpha
    from pathlib import Path
    monkeypatch.setenv("PYTHONPATH", str(Path(quantaalpha.__file__).resolve().parents[1]))
    app = FastAPI()
    app.include_router(create_router(tmp_path, lambda: {"TIMESERIES_DATA_DIR": str(data)}))
    with TestClient(app) as test_client:
        yield test_client


def test_a_run_completes_and_survives_a_restart(client, tmp_path):
    assert client.get("/api/v1/timeseries/config").json()["data"]["symbols"] == {"BTCUSDT": ["1h"]}
    assert client.get("/api/v1/timeseries/latest").json()["data"]["task"] is None
    task = client.post("/api/v1/timeseries/start", json=BODY).json()["data"]["task"]
    assert client.post("/api/v1/timeseries/start", json=BODY).status_code == 409
    for _ in range(120):
        task = client.get(f"/api/v1/timeseries/{task['taskId']}").json()["data"]["task"]
        if task["status"] != "running":
            break
        time.sleep(0.5)
    assert task["status"] == "completed", task["message"]
    assert task["result"]["metrics"]["curve"][0]["date"] == "2020-07-01"

    app = FastAPI()
    app.include_router(create_router(tmp_path, lambda: {}))
    restored = TestClient(app).get("/api/v1/timeseries/latest").json()["data"]["task"]
    assert (restored["taskId"], restored["result"]) == (task["taskId"], task["result"])


@pytest.mark.parametrize("change, code", [
    ({"symbol": "ETHUSDT"}, 400),
    ({"interval": "5m"}, 422),
    ({"segments": {**SEGMENTS, "valid": ["2020-04-30", "2020-06-30"]}}, 422),
    ({"formulas": BODY["formulas"] * 2}, 422),
])
def test_bad_requests_are_refused(client, change, code):
    assert client.post("/api/v1/timeseries/start", json={**BODY, **change}).status_code == code


def test_only_single_asset_library_formulas_are_offered(tmp_path):
    formulas = {"a": "TS_MEAN($close, 5)", "b": "RANK($close)", "c": "TS_MEAN($funding_rate, 5)", "d": "TS_MEAN($close,  5)"}
    (tmp_path / "all_factors_library_crypto_binance_usdm_exp_1.json").write_text(json.dumps(
        {"factors": {k: {"factor_name": k, "factor_expression": v} for k, v in formulas.items()}}))
    assert library_formulas(tmp_path) == [{"name": "a", "expression": "TS_MEAN($close, 5)"}]


def test_saving_a_windows_data_folder_twice_keeps_its_backslashes(tmp_path, monkeypatch):
    import asyncio
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "frontend-v2" / "backend" / "app.py"
    spec = importlib.util.spec_from_file_location("factorforge_backend_app_timeseries", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    env = tmp_path / ".env"
    env.write_text("DATA_SOURCE=wrds\n")
    monkeypatch.setattr(module, "DOTENV_PATH", env)
    for folder in (r"E:\HFT\old", r"E:\HFT\new"):
        asyncio.run(module.update_system_config(module.SystemConfigUpdate(TIMESERIES_DATA_DIR=folder)))
        assert module._load_dotenv_dict()["TIMESERIES_DATA_DIR"] == folder
    config = TestClient(module.app).get("/api/v1/timeseries/config").json()["data"]
    assert config["dataDir"] == r"E:\HFT\new"


STUB_LLM = '''
import json
import quantaalpha.llm.client as client


class APIBackend:
    def build_messages_and_create_chat_completion(self, user, system, json_mode):
        print("[LLM_USAGE] " + json.dumps({"prompt": 10, "completion": 5}), flush=True)
        return json.dumps({"hypothesis": "h", "factors": [{"name": "a", "expression": "TS_MEAN($return, 6)"}]})


client.APIBackend = APIBackend
'''


def test_mining_runs_through_the_api_and_fills_the_library(client, tmp_path, monkeypatch):
    stub = tmp_path / "stub"
    stub.mkdir()
    # Replace the LLM inside the child process only.
    (stub / "sitecustomize.py").write_text(STUB_LLM)
    import os
    monkeypatch.setenv("PYTHONPATH", str(stub) + os.pathsep + os.environ["PYTHONPATH"])
    body = {key: BODY[key] for key in ("symbol", "interval", "segments")} | {"direction": "d", "rounds": 1}
    started = client.post("/api/v1/timeseries/mining/start", json=body)
    assert started.status_code == 200, started.text
    for _ in range(120):
        task = client.get("/api/v1/timeseries/mining/latest").json()["data"]["task"]
        if task["status"] != "running":
            break
        time.sleep(0.5)
    assert task["status"] == "completed", task["message"]
    assert task["tokens"] == 15 and task["result"]["rounds"][0]["names"] == ["a"]
    data = client.get("/api/v1/timeseries/library", params={"symbol": "BTCUSDT", "interval": "1h"}).json()["data"]
    assert [f["name"] for f in data["factors"]] == ["a"] and data["trials"] == 1
    assert client.get("/api/v1/timeseries/library", params={"symbol": "../x", "interval": "1h"}).status_code == 400
