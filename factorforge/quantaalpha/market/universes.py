"""US stock universes and the Qlib store that serves each one.

``sp500`` lives in the historical S&P 500 store (WRDS_QLIB_DATA_DIR). The
CRSP universes share one all-market store (WRDS_ALL_QLIB_DATA_DIR) and differ
only by their instrument file, built by ``quantaalpha.data.crsp_universe``.
"""
from __future__ import annotations

from pathlib import Path
from typing import Mapping

US_MARKET_LABELS = {
    "sp500": "S&P 500",
    "crsp_all": "CRSP common stocks",
    "crsp_all_p5": "CRSP common stocks, price ≥ $5",
    "crsp_top3000": "CRSP top 3000 firms",
}
CRSP_ALL_MARKETS = ("crsp_all", "crsp_all_p5", "crsp_top3000")

MARKET_LABELS = {
    **US_MARKET_LABELS,
    "csi300": "沪深300",
    "csi500": "中证500",
    "sme_composite": "中小综指",
    "binance_usdm": "Binance USDT 永续",
}

# Regex alternation for request validation in the backend.
MARKET_PATTERN = "^(" + "|".join(MARKET_LABELS) + ")$"

US_UNIVERSE_DESCRIPTIONS = {
    "sp500": (
        "US equities with historical S&P 500 membership (CRSP MbrStartDt/MbrEndDt); "
        "never backfill current constituents into history."
    ),
    "crsp_all": (
        "All US common stocks in CRSP (share type NS, EQTY/COM, US-incorporated corporations "
        "listed on NYSE, NYSE American or NASDAQ); a stock is in the universe on each day it meets "
        "these rules. Includes micro-caps and low-priced stocks."
    ),
    "crsp_all_p5": (
        "US common stocks in CRSP whose unadjusted price was at least $5 at the previous "
        "month-end; membership is reset monthly using only prior-month data."
    ),
    "crsp_top3000": (
        "The 3000 largest US firms in CRSP by total market capitalisation (all share classes of a "
        "PERMCO) at the previous month-end; membership is reset monthly using only prior-month data."
    ),
}


def us_market(value: object) -> str:
    """Return ``value`` if it names a US universe, else ``sp500``."""
    market = str(value or "").strip().lower()
    return market if market in US_MARKET_LABELS else "sp500"


def is_crsp_all(market: object) -> bool:
    return str(market or "").strip().lower() in CRSP_ALL_MARKETS


def wrds_qlib_dir(market: object, env: Mapping[str, str], project_root: str | Path) -> str:
    """The Qlib store that holds ``market``'s instrument file."""
    root = Path(project_root)
    if is_crsp_all(market):
        return env.get("WRDS_ALL_QLIB_DATA_DIR") or str(root / "data" / "qlib" / "wrds_crsp_all")
    return env.get("WRDS_QLIB_DATA_DIR") or str(root / "data" / "qlib" / "wrds_sp500")
