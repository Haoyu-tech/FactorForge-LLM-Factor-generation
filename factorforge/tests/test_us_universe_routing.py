"""US universe selection reaches the profile, the backend's store routing and request validation."""
import importlib.util
from pathlib import Path

import pytest

from quantaalpha.market.profile import get_market_profile

APP_PATH = Path(__file__).resolve().parents[1] / "frontend-v2" / "backend" / "app.py"


@pytest.fixture(scope="module")
def app_module():
    spec = importlib.util.spec_from_file_location("factorforge_backend_app", APP_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("market, name", [
    ("crsp_all", "CRSP common stocks"),
    ("crsp_all_p5", "CRSP common stocks, price ≥ $5"),
    ("crsp_top3000", "CRSP top 3000 firms"),
    ("sp500", "S&P 500"),
    ("csi300", "S&P 500"),  # a non-US id in US mode falls back to S&P 500
])
def test_us_profile_uses_the_selected_universe(market, name):
    profile = get_market_profile({"MARKET_MODE": "us", "QLIB_MARKET": market})
    assert profile.name == name
    assert profile.instrument == (market if market != "csi300" else "sp500")
    assert profile.primary_classification == "gsector"


def test_backend_routes_crsp_markets_to_the_all_market_store(app_module):
    env = {"WRDS_QLIB_DATA_DIR": "/sp500", "WRDS_ALL_QLIB_DATA_DIR": "/all"}
    route = app_module._qlib_dir_for_market
    assert route("us", "wrds", env, "sp500") == "/sp500"
    assert route("us", "wrds", env, "crsp_top3000") == "/all"
    # The all-market store is WRDS-only, so it wins even if the source says qlib.
    assert route("us", "qlib", env, "crsp_all") == "/all"
    assert route("us", "qlib", {"QLIB_DATA_DIR": "/q"}, "sp500") == "/q"


def test_backend_labels_and_validates_markets(app_module):
    scope = app_module._factor_library_scope(
        "all_factors_library_us_crsp_all_p5_x.json",
        {"metadata": {"market_mode": "us", "market": "crsp_all_p5"}},
    )
    assert scope == {"marketMode": "us", "market": "crsp_all_p5", "label": "CRSP common stocks, price ≥ $5"}
    assert app_module.MiningStartRequest(direction="d", market="crsp_top3000").market == "crsp_top3000"
    with pytest.raises(Exception):
        app_module.MiningStartRequest(direction="d", market="nasdaq100")
    assert app_module.WrdsBuildRequest(store="crsp_all").store == "crsp_all"
    with pytest.raises(Exception):
        app_module.WrdsBuildRequest(store="crsp_all_p5")
