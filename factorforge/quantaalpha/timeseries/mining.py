"""LLM factor mining on one asset's intraday bars.

The bars after the validation period are dropped before anything is computed,
so neither the LLM nor the admission rules can see the test period. Evaluate
admitted factors there with the time-series backtest.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import signal
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

from quantaalpha.timeseries import backtest, library
from quantaalpha.timeseries.data import BARS_PER_DAY, load_bars, load_daily_funding
from quantaalpha.timeseries.factors import compute_factors
from quantaalpha.timeseries.minute import Minutes

MAX_FAILED_ROUNDS = 3
FORMULA_TIMEOUT_SECONDS = 120
HISTORY_LIMIT = 40

SYSTEM_PROMPT = """You are a quantitative researcher mining time-series factors for ONE crypto perpetual contract.
A factor is a formula on past bars whose value predicts that contract's return over the next bars.
There is only one asset: never compare or rank assets on a date.

Fields: $open, $high, $low, $close, $volume, $return (bar return). No other data exists.
Windows count BARS, not days. Use positive constant windows of at most 1000 bars.
Functions (n, m are window lengths):
  DELAY(x,n) DELTA(x,n) TS_PCTCHANGE(x,n) TS_MEAN(x,n) TS_STD(x,n) TS_SUM(x,n) TS_MAX(x,n) TS_MIN(x,n)
  TS_MEDIAN(x,n) TS_RANK(x,n) TS_ZSCORE(x,n) TS_SKEW(x,n) TS_KURT(x,n) TS_CORR(x,y,n) TS_COVARIANCE(x,y,n)
  EMA(x,n) WMA(x,n) COUNT(condition,n) SUMIF(x,n,condition) ABS(x) SIGN(x) LOG(x) SQRT(x) MAX(x,y) MIN(x,y)
  Operators: + - * / > < >= <= && || and (condition)?(a):(b)
Do not use RANK, ZSCORE, MEAN, STD, MEDIAN, SCALE or any other cross-sectional function.
Add a small constant such as 1e-12 to a denominator that can be zero.

How a factor is judged:
- time-series IC: Spearman correlation between the factor and the forward return. The sign may be negative,
  but it must be the same in the training and validation periods.
- net Sharpe after trading cost. High turnover is the usual reason for failure: prefer slowly changing signals.
- low correlation with factors already admitted.
- the significance bar rises with every factor tried, so propose a few well-motivated ideas, not variations.

<minute>Reply with one JSON object and nothing else:
{"hypothesis": "the market mechanism, in the language of the research direction",
 "factors": [{"name": "Short_Identifier", "expression": "formula", "rationale": "one sentence"}]}"""


MINUTE_PROMPT = """You also have the 1-minute bars inside every bar. A minute function reduces them to one number per bar:
  M_SUM(e) M_MEAN(e) M_STD(e) M_SKEW(e) M_KURT(e) M_MAX(e) M_MIN(e) M_FIRST(e) M_LAST(e) M_CORR(e1,e2)
Inside it, $open $high $low $close $volume $return are MINUTE values and $progress runs from 0 to 1 through the bar.
Only + - * / comparisons, && ||, ABS SIGN LOG SQRT MAX(x,y) MIN(x,y) work there: no windows, no ?: and no nesting.
Select minutes by multiplying with a condition. Outside, use the result like any bar field. Examples:
  TS_MEAN(M_STD($return), 24)                                              average intrabar volatility
  M_SUM($volume * ($return > 0)) / (M_SUM($volume) + 1e-12)                share of volume in rising minutes
  M_SUM($volume * ($progress > 0.75)) / (M_SUM($volume) + 1e-12)           volume arriving late in the bar
  $close / (M_SUM($close * $volume) / (M_SUM($volume) + 1e-12)) - 1        close against the bar's VWAP
Every factor you propose must use at least one minute function; they hold what the bar's OHLCV does not.

"""


def system_prompt(use_minutes: bool) -> str:
    return SYSTEM_PROMPT.replace("<minute>", MINUTE_PROMPT if use_minutes else "")


def build_prompt(config: dict, history: list[dict], failures: list[str]) -> str:
    """The request of one round. Holds training and validation figures only."""
    horizon, interval = config["horizon"], config["interval"]
    lines = [
        f"Research direction: {config['direction']}",
        f"Contract: {config['symbol']}, {interval} bars ({BARS_PER_DAY[interval]} bars per day).",
        f"Forecast horizon and holding period: {horizon} bars.",
        f"Trading cost: {config['costBps']} bps per side. "
        + ("Long or flat only." if config["mode"] == "long" else "Long, short or flat."),
        f"Factors tried so far on this data: {len(history)}. "
        f"Required |t| of the validation IC now: {library.critical_t(len(history) + config['factorsPerRound']):.2f}.",
    ]
    if history:
        lines.append("\nEarlier factors, newest last. Build on what worked, and do not repeat formulas:")
        for factor in history[-HISTORY_LIMIT:]:
            valid = factor["valid"]
            lines.append(json.dumps({
                "name": factor["name"], "expression": factor["expression"],
                "train_ic": _round(factor["train_ic"]["ic"]), "valid_ic": _round(factor["valid_ic"]["ic"]),
                "valid_t": _round(factor["valid_ic"]["t_stat"], 2),
                "valid_net_sharpe": _round(valid["sharpe_ratio"], 2),
                "valid_turnover_per_year": _round(valid["annualized_turnover"], 0),
                "valid_breakeven_cost_bps": _round(valid["breakeven_cost_bps"], 2),
                "verdict": "admitted" if factor["admitted"] else "rejected: " + ", ".join(factor["reasons"]),
            }, ensure_ascii=False))
    if failures:
        lines.append("\nFormulas that could not be used in the last round; avoid these mistakes:")
        lines.extend(f"- {failure}" for failure in failures)
    lines.append(f"\nPropose exactly {config['factorsPerRound']} new factors as JSON.")
    return "\n".join(lines)


def _round(value, digits: int = 4):
    return None if value is None else round(float(value), digits)


def parse_reply(text: str, limit: int) -> tuple[str, list[dict]]:
    match = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if not match:
        raise ValueError("the reply holds no JSON object")
    reply = json.loads(match.group(0))
    factors = []
    for item in reply.get("factors") or []:
        expression = " ".join(str(item.get("expression") or "").split())
        name = re.sub(r"[^A-Za-z0-9_一-鿿]+", "_", str(item.get("name") or "")).strip("_")[:80]
        if expression and name:
            factors.append({"name": name, "expression": expression, "rationale": str(item.get("rationale") or "")[:500]})
    if not factors:
        raise ValueError("the reply holds no factor")
    return str(reply.get("hypothesis") or "")[:2000], factors[:limit]


@contextmanager
def _time_limit(seconds: int):
    """Interrupt a formula that runs too long (POSIX main thread; elsewhere no limit)."""
    if not hasattr(signal, "SIGALRM"):
        yield
        return

    def expire(_signum, _frame):
        raise TimeoutError(f"took longer than {seconds} seconds")

    previous = signal.signal(signal.SIGALRM, expire)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def score(bars: pd.DataFrame, values: pd.Series, config: dict, funding: pd.Series) -> dict:
    """Training and validation figures of one factor.

    The model and its trading threshold come from the training period, so the
    validation figures are out of sample for this factor.
    """
    horizon, segments = config["horizon"], config["segments"]
    x = backtest.normalize(values.to_frame("factor"), backtest.NORMALIZE_DAYS * BARS_PER_DAY[config["interval"]])
    y, returns = backtest.forward_returns(bars, horizon), backtest.bar_returns(bars)
    train, valid = (backtest._segment(bars.index, segments[part]) for part in ("train", "valid"))
    valid = slice(valid.start, min(valid.stop, len(bars)) - 2)
    cost = config["costBps"] / 1e4
    model = backtest._fit(x, y, segments["train"][0], bars.index[valid.start], horizon)
    forecast = pd.Series(model.predict(x.to_numpy()), index=bars.index)

    def trade(rows: slice, quantile: float) -> dict:
        position = backtest.to_positions(forecast.iloc[rows], model.threshold(quantile), horizon, config["mode"])
        return backtest.summarize(backtest.portfolio(position, returns.iloc[rows], cost, funding.iloc[rows]))

    fitted = slice(train.start, train.stop - horizon - 1)
    trials = {quantile: trade(fitted, quantile) for quantile in backtest.THRESHOLD_QUANTILES}
    chosen = max(trials, key=lambda q: -np.inf if trials[q]["sharpe_ratio"] is None else trials[q]["sharpe_ratio"])
    return {
        "train_ic": backtest.time_series_ic(x["factor"].iloc[fitted], y.iloc[fitted], horizon),
        "valid_ic": backtest.time_series_ic(x["factor"].iloc[valid], y.iloc[valid], horizon),
        "train": trials[chosen], "valid": trade(valid, chosen), "threshold_quantile": chosen,
    }


def mine(config: dict, bars: pd.DataFrame, folder: Path, ask: Callable[[str, str], str],
         daily_funding: pd.Series | None = None, minutes: Minutes | None = None,
         report: Callable[[dict], None] = lambda _: None) -> dict:
    # Nothing below this line can reach the test period.
    bars = bars[bars.index < pd.Timestamp(config["segments"]["valid"][1]) + pd.Timedelta(days=1)]
    funding = backtest.funding_per_bar(bars.index, daily_funding, BARS_PER_DAY[config["interval"]])
    symbol, interval = config["symbol"], config["interval"]
    factors = library.load(folder, symbol, interval)
    known = {"".join(f["expression"].split()) for f in factors}
    kept = {}
    if any(f["admitted"] for f in factors):
        kept = dict(compute_factors(bars, [f for f in factors if f["admitted"]], minutes)[0].items())
    result = {"config": config, "finished": False, "rounds": [], "trials": len(factors),
              "critical_t": library.critical_t(len(factors)), "funding_included": daily_funding is not None}
    failures: list[str] = []
    failed_rounds = 0

    for number in range(1, config["rounds"] + 1):
        print(f"round {number}/{config['rounds']}: asking the LLM", flush=True)
        entry = {"round": number, "hypothesis": "", "names": [], "skipped": [], "error": None}
        result["rounds"].append(entry)
        scored = []
        try:
            entry["hypothesis"], proposals = parse_reply(
                ask(system_prompt(bool(config.get("useMinutes"))), build_prompt(config, factors, failures)), config["factorsPerRound"])
        except Exception as exc:  # noqa: BLE001 - counted below; three in a row stop the run
            entry["error"], proposals = str(exc)[-500:], []
        for proposal in proposals:
            key = "".join(proposal["expression"].split())
            if key in known:
                entry["skipped"].append({**proposal, "reason": "already tried"})
                continue
            try:
                with _time_limit(FORMULA_TIMEOUT_SECONDS):
                    values, skipped = compute_factors(bars, [proposal], minutes)
                if skipped:
                    entry["skipped"].append({**proposal, "reason": skipped[0]["reason"]})
                    continue
                series = values[proposal["name"]]
                figures = score(bars, series, config, funding)
            except Exception as exc:  # noqa: BLE001 - one bad formula must not end the round
                entry["skipped"].append({**proposal, "reason": str(exc)[:200]})
                continue
            known.add(key)
            names = {f["name"] for f in factors} | {f["name"] for f in scored}
            name, suffix = proposal["name"], 2
            while name in names:
                name, suffix = f"{proposal['name']}_{suffix}", suffix + 1
            correlation = max((abs(series.rank().corr(other.rank())) for other in kept.values()), default=0.0)
            factor = {**proposal, "name": name, **figures,
                      "max_correlation": float(np.nan_to_num(correlation)), "horizon": config["horizon"],
                      "mode": config["mode"], "cost_bps": config["costBps"], "segments": {
                          part: config["segments"][part] for part in ("train", "valid")},
                      "direction": config["direction"], "created_at": datetime.now().isoformat(timespec="seconds")}
            # Two similar factors of one round must not both pass.
            if not library.rejection_reasons(factor, len(factors) + len(scored) + 1):
                kept[name] = series
            scored.append(factor)
            entry["names"].append(name)
        failures = [f"{s['expression']}: {s['reason']}" for s in entry["skipped"]]
        if scored:
            failed_rounds = 0
            factors = library.judge([*factors, *scored])
            library.save(folder, symbol, interval, factors)
        else:
            failed_rounds += 1
            entry["error"] = entry["error"] or "no usable new formula"
        result.update(trials=len(factors), critical_t=library.critical_t(len(factors)))
        report(result)
        print(f"round {number}/{config['rounds']}: {len(scored)} scored, "
              f"{len(entry['skipped'])} skipped{', ' + entry['error'] if entry['error'] else ''}", flush=True)
        if failed_rounds >= MAX_FAILED_ROUNDS:
            raise RuntimeError(f"Stopped after {MAX_FAILED_ROUNDS} failed rounds in a row: {entry['error']}")
    if not any(entry["names"] for entry in result["rounds"]):
        raise RuntimeError(f"No factor could be scored: {result['rounds'][-1]['error']}")
    result["finished"] = True
    report(result)
    return result


def _llm() -> Callable[[str, str], str]:
    from quantaalpha.llm.client import LLM_SETTINGS, APIBackend

    LLM_SETTINGS.max_retry = 1  # mine() counts failures itself
    backend = APIBackend()
    return lambda system, user: backend.build_messages_and_create_chat_completion(user, system, json_mode=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    config = json.loads(Path(args.config).read_text(encoding="utf-8"))
    folder, store = Path(config.pop("libraryDir")), config.pop("fundingStore", None)

    def report(result: dict) -> None:
        partial = Path(args.output + ".partial")
        partial.write_text(json.dumps(result, ensure_ascii=False, allow_nan=False), encoding="utf-8")
        os.replace(partial, args.output)

    bars = load_bars(config["dataDir"], config["symbol"], config["interval"])
    mine(config, bars, folder, _llm(), load_daily_funding(store, config["symbol"]),
         Minutes(config["dataDir"], config["symbol"]), report)


if __name__ == "__main__":
    main()
