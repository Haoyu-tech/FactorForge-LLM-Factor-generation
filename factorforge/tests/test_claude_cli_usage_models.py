"""Claude CLI usage must be credited to the model that served it.

On large prompts the CLI adds a small Haiku side request to an Opus call and
lists Haiku first in ``modelUsage``. Taking the first key labelled every
Opus call as Haiku in the run's usage table.
"""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from quantaalpha.llm import client as llm_client
from quantaalpha.llm.client import APIBackend, LLM_USAGE_MARKER

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "frontend-v2" / "backend"))

# Shape and numbers from a real `claude --print --output-format json --model opus` call.
PAYLOAD = {
    "result": "{\"count\": 600}",
    "is_error": False,
    "total_cost_usd": 0.1749788,
    "usage": {"input_tokens": 3, "cache_creation_input_tokens": 20000,
              "cache_read_input_tokens": 2974, "output_tokens": 133},
    "modelUsage": {
        "claude-haiku-5-5": {"inputTokens": 21601, "outputTokens": 17,
                             "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0,
                             "costUSD": 0.0021788},
        "claude-opus-5-5": {"inputTokens": 3, "outputTokens": 133,
                            "cacheReadInputTokens": 2974, "cacheCreationInputTokens": 20000,
                            "costUSD": 0.1728},
    },
}


def _run_cli(monkeypatch, capsys, payload):
    monkeypatch.setattr(APIBackend, "_resolve_claude_cli_command", lambda *a: "claude")
    monkeypatch.setattr(llm_client.LLM_SETTINGS, "claude_cli_model", "opus")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=0, stdout=json.dumps(payload).encode(), stderr=b""))
    backend = object.__new__(APIBackend)
    backend._create_claude_cli_completion([{"role": "user", "content": "hi"}], json_mode=False)
    return [line for line in capsys.readouterr().out.splitlines() if line.startswith(LLM_USAGE_MARKER)]


def test_each_served_model_gets_its_own_tokens_and_cost(monkeypatch, capsys):
    lines = _run_cli(monkeypatch, capsys, PAYLOAD)
    records = [json.loads(line.split(LLM_USAGE_MARKER, 1)[1]) for line in lines]
    by_model = {r["model"]: r for r in records}
    assert set(by_model) == {"claude-opus-5-5", "claude-haiku-5-5"}
    assert by_model["claude-opus-5-5"]["prompt"] == 22977
    assert by_model["claude-opus-5-5"]["completion"] == 133
    assert by_model["claude-opus-5-5"]["costUsd"] == pytest.approx(0.1728)
    assert by_model["claude-haiku-5-5"]["prompt"] == 21601
    assert by_model["claude-haiku-5-5"].get("calls") == 0       # side request
    assert "calls" not in by_model["claude-opus-5-5"]           # the call itself


def test_backend_counts_one_call_and_full_cost(monkeypatch, capsys):
    app = pytest.importorskip("app")
    lines = _run_cli(monkeypatch, capsys, PAYLOAD)
    task = {}
    for line in lines:
        assert app._record_llm_usage(task, line)
    usage = task["usage"]
    assert usage["calls"] == 1
    assert usage["costUsd"] == pytest.approx(PAYLOAD["total_cost_usd"])
    rows = {r["model"]: r for r in usage["byModel"]}
    assert rows["claude-opus-5-5"]["calls"] == 1
    assert rows["claude-haiku-5-5"]["calls"] == 0
    # Lines from older runs carry no "calls" field and still count once.
    old = f'{LLM_USAGE_MARKER} {{"prompt": 10, "completion": 2, "source": "claude_cli", "model": "opus"}}'
    assert app._record_llm_usage(task, old)
    assert task["usage"]["calls"] == 2


def test_without_model_usage_falls_back_to_configured_model(monkeypatch, capsys):
    payload = {k: v for k, v in PAYLOAD.items() if k != "modelUsage"}
    (line,) = _run_cli(monkeypatch, capsys, payload)
    record = json.loads(line.split(LLM_USAGE_MARKER, 1)[1])
    assert record["model"] == "opus"
    assert record["prompt"] == 22977
    assert record["costUsd"] == pytest.approx(0.1749788)
