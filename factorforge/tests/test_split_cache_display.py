"""The app shows a saved split result only while its evaluation settings still hold."""
import importlib.util
import json
from pathlib import Path

import pytest

from quantaalpha.factors.signal_cache import formula_revision

APP_PATH = Path(__file__).resolve().parents[1] / "frontend-v2" / "backend" / "app.py"
EXPRESSION = "RANK($close)"


@pytest.fixture(scope="module")
def app_module():
    spec = importlib.util.spec_from_file_location("factorforge_backend_app_split_display", APP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _result(settings_key, split="valid", sharpe=1.0):
    return {
        "split": split, "startDate": "2011-01-01", "endDate": "2014-12-31",
        "metrics": {"day.long_short.sharpe_ratio": sharpe},
        "formulaRevision": formula_revision(EXPRESSION),
        "settingsKey": settings_key,
    }


def _factor(settings_key):
    return {"factor_id": "f1", "factor_name": "f1", "factor_expression": EXPRESSION,
            "split_results": {"valid": _result(settings_key)}}


METADATA = {"market_mode": "us", "market": "crsp_all_p5",
            "split_windows": {"valid": ["2011-01-01", "2014-12-31"]}}


def test_results_under_other_settings_are_hidden(app_module):
    valid = app_module._valid_factor_split_results(_factor("A"), METADATA, "us", settings_key="A")
    assert set(valid) == {"valid"}
    hidden = app_module._valid_factor_split_results(_factor("A"), METADATA, "us", settings_key="B")
    assert hidden == {}
    legacy = _factor("A")
    legacy["split_results"]["valid"].pop("settingsKey")
    assert app_module._valid_factor_split_results(legacy, METADATA, "us", settings_key="A") == {}


def test_library_rows_follow_a_settings_change_without_a_file_change(app_module, tmp_path, monkeypatch):
    library = tmp_path / "all_factors_library_us_crsp_all_p5_test.json"
    library.write_text(json.dumps({"metadata": METADATA, "factors": {"f1": _factor("A")}}))
    current = {"key": "A"}
    monkeypatch.setattr(app_module, "_library_split_settings_key", lambda *_args: current["key"])

    def split_results():
        rows = app_module._library_summary(library)["rows"]
        return rows[0][1]["splitResults"]

    assert set(split_results()) == {"valid"}
    current["key"] = "B"  # e.g. a new transaction cost or a rebuilt store
    assert split_results() == {}
    current["key"] = "A"
    assert set(split_results()) == {"valid"}


def test_quality_ignores_stale_split_results(app_module, monkeypatch):
    seen = {}
    real = app_module._assess_quality

    def capture(info):
        seen["split_results"] = info.get("split_results")
        return real(info)

    monkeypatch.setattr(app_module, "_assess_quality", capture)
    scope = {"marketMode": "us", "market": "crsp_all_p5"}
    app_module._factor_list_entry("f1", _factor("A"), "lib.json", scope, METADATA, split_settings_key="B")
    assert not seen["split_results"]
