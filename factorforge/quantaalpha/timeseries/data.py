"""Intraday bars for the time-series backtest.

Files are named ``<base>_usdt_perp_<interval>_*.csv`` and hold
``timestamp`` (bar open, ms UTC), ``open``, ``high``, ``low``, ``close``, ``volume``.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

import numpy as np
import pandas as pd

BARS_PER_DAY = {"30m": 48, "1h": 24, "4h": 6, "1d": 1}
_FILE = re.compile(r"^([a-z0-9]+)_usdt_perp_(1m|30m|1h|4h|1d)(?:_.*)?\.csv$", re.IGNORECASE)
_COLUMNS = ["timestamp", "open", "high", "low", "close", "volume"]


def resolve_data_dir(value: str) -> Path:
    """Accept a Windows path (``E:\\data``) when the backend runs in WSL."""
    text = str(value or "").strip().strip("'\"")
    drive = re.match(r"^([A-Za-z]):[\\/]*(.*)$", text)
    if drive and os.name != "nt":
        return Path("/mnt") / drive.group(1).lower() / drive.group(2).replace("\\", "/")
    return Path(text).expanduser()


def find_files(data_dir: str | Path) -> dict[str, dict[str, Path]]:
    """``{"BTCUSDT": {"1h": path, "30m": path}}`` for the files under ``data_dir``."""
    if not str(data_dir or "").strip():
        return {}
    root = resolve_data_dir(str(data_dir))
    found: dict[str, dict[str, Path]] = {}
    if root.is_dir():
        for path in sorted(root.rglob("*.csv")):
            match = _FILE.match(path.name)
            if match:
                found.setdefault(match.group(1).upper() + "USDT", {}).setdefault(match.group(2).lower(), path)
    return found


def load_bars(data_dir: str | Path, symbol: str, interval: str) -> pd.DataFrame:
    """OHLCV indexed by bar open time (UTC, naive). Raises on duplicate or missing bars."""
    if interval not in BARS_PER_DAY:
        raise ValueError(f"Unsupported interval {interval!r}; use one of {', '.join(BARS_PER_DAY)}")
    return _read(data_dir, symbol, interval, pd.Timedelta(days=1) / BARS_PER_DAY[interval])


def load_minutes(data_dir: str | Path, symbol: str) -> pd.DataFrame:
    """1-minute OHLCV, checked like :func:`load_bars`."""
    return _read(data_dir, symbol, "1m", pd.Timedelta(minutes=1))


def _read(data_dir: str | Path, symbol: str, interval: str, step: pd.Timedelta) -> pd.DataFrame:
    path = find_files(data_dir).get(symbol.upper(), {}).get(interval)
    if path is None:
        raise FileNotFoundError(f"No {interval} file for {symbol} under {data_dir}")
    frame = pd.read_csv(path, usecols=_COLUMNS)
    index = pd.to_datetime(frame.pop("timestamp"), unit="ms")
    bars = frame.astype(float).set_index(pd.DatetimeIndex(index, name="datetime")).sort_index()
    if bars.index.has_duplicates:
        raise ValueError(f"{path.name}: {int(bars.index.duplicated().sum())} duplicate bars")
    # A shift by one row must always be a shift by one bar.
    steps = bars.index.to_series().diff().dropna()
    if (steps != step).any():
        raise ValueError(f"{path.name}: {int((steps != step).sum())} gaps in the {interval} bars")
    prices = bars[["open", "high", "low", "close"]].to_numpy()
    if not np.isfinite(bars.to_numpy()).all() or (prices <= 0).any():
        raise ValueError(f"{path.name}: missing values or non-positive prices")
    return bars


def load_daily_funding(store: str | Path | None, symbol: str) -> pd.Series | None:
    """Funding summed per UTC day from the daily crypto Qlib store, or None."""
    if not store:
        return None
    root = Path(store)
    calendar = root / "calendars" / "day.txt"
    values = root / "features" / symbol.lower() / "funding_rate.day.bin"
    if not calendar.is_file() or not values.is_file():
        return None
    days = pd.to_datetime(calendar.read_text().split())
    raw = np.fromfile(values, dtype="<f4")
    start = int(raw[0])
    series = pd.Series(raw[1:].astype(float), index=days[start:start + len(raw) - 1])
    return series.dropna()
