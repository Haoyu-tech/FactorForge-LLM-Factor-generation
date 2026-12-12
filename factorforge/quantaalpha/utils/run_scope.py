"""The market scope a mining run evaluates on, read from the environment the backend sets.

Factor libraries record the same fields in their metadata, so results from two
runs are comparable only when these match.
"""
from __future__ import annotations

import os
from typing import Any


def run_scope() -> dict[str, Any]:
    raw = os.environ.get("MARKET_MODE", "us").lower()
    market_mode = raw if raw in {"us", "cn", "crypto"} else "us"
    default_market = {"us": "sp500", "cn": "csi300", "crypto": "binance_usdm"}[market_mode]
    return {
        "market_mode": market_mode,
        "market": os.environ.get("QLIB_MARKET", default_market),
        "valid": [os.environ.get("VALID_START_DATE"), os.environ.get("VALID_END_DATE")],
    }


def library_in_scope(metadata: dict[str, Any], scope: dict[str, Any], *, same_split: bool = False) -> bool:
    """True if a library's metadata is for the same market (and, optionally, validation window)."""
    if metadata.get("market_mode") != scope["market_mode"] or metadata.get("market") != scope["market"]:
        return False
    if same_split:
        return list((metadata.get("split_windows") or {}).get("valid") or []) == list(scope["valid"])
    return True
