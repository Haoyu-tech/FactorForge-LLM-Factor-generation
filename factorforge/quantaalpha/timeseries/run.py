"""``python -m quantaalpha.timeseries.run --config request.json --output result.json``"""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime
from pathlib import Path

from quantaalpha.timeseries import backtest
from quantaalpha.timeseries.data import load_bars, load_daily_funding
from quantaalpha.timeseries.factors import compute_factors
from quantaalpha.timeseries.minute import Minutes


def execute(config: dict) -> dict:
    started = time.time()
    print(f"loading {config['symbol']} {config['interval']} bars", flush=True)
    bars = load_bars(config["dataDir"], config["symbol"], config["interval"])
    segments = config["segments"]
    if bars.index[0] > datetime.fromisoformat(segments["test"][0]):
        raise ValueError(f"The bars start at {bars.index[0]}, after the test period begins")
    factors, skipped = compute_factors(bars, config["formulas"], Minutes(config["dataDir"], config["symbol"]))
    if factors.empty:
        raise ValueError("No usable formula: " + "; ".join(f"{s['name']}: {s['reason']}" for s in skipped))
    funding = load_daily_funding(config.get("fundingStore"), config["symbol"])
    print(f"backtesting {factors.shape[1]} factors", flush=True)
    result = backtest.run(
        bars, factors, interval=config["interval"], segments=segments, horizon=int(config["horizon"]),
        mode=config["mode"], cost_bps=float(config["costBps"]), refit_months=int(config["refitMonths"]),
        daily_funding=funding,
    )
    public = {key: value for key, value in config.items() if key != "fundingStore"}
    return {
        "config": public, "metrics": result, "skipped": skipped,
        "data_range": [str(bars.index[0]), str(bars.index[-1])],
        "elapsed_seconds": round(time.time() - started, 1),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    result = execute(json.loads(Path(args.config).read_text(encoding="utf-8")))
    partial = Path(args.output + ".partial")
    partial.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    os.replace(partial, args.output)


if __name__ == "__main__":
    main()
