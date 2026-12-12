"""Long/short portfolio analytics shared by mining and backtests."""
from __future__ import annotations
import re
from typing import Any
import numpy as np
import pandas as pd

VALID_FREQUENCIES = ("day", "week", "month")

# One-way costs, in basis points per dollar traded, at which every portfolio
# leg's net return is recomputed (see :func:`cost_sensitivity`).
COST_SENSITIVITY_BPS = (3, 5, 10, 20, 30, 50, 75, 100)
COST_SENSITIVITY_LEGS = ("long", "short", "long_short")


def default_periods_per_year(environment=None) -> float:
    """Return observations per year: 252 trading days for equities, 365.25 for crypto.

    Crypto perpetuals trade every calendar day, and 365.25 is the average
    calendar year including leap years. Equity panels hold trading days only.
    """
    import os
    env = os.environ if environment is None else environment
    return 365.25 if str(env.get("MARKET_MODE", "us")).strip().lower() == "crypto" else 252.0

def label_horizon(label_expression) -> int:
    """Sessions from the signal date to the session whose return the label pays.

    ``Ref($ret_total, -2)`` and ``Ref($close, -2) / Ref($close, -1) - 1`` at t
    pay the return from the close of t+1 to the close of t+2, which CRSP and
    the Fama-French files date t+2: horizon 2. A label with no ``Ref`` gives 0.
    """
    offsets = [int(value) for value in re.findall(r"Ref\(\s*\$\w+\s*,\s*-(\d+)\s*\)", str(label_expression or ""))]
    return max(offsets) if offsets else 0


def _earned_sessions(dates, calendar, horizon):
    """The session on which the label booked at each signal date is earned."""
    if not horizon:
        return dates
    if calendar is None:
        raise ValueError(f"A label horizon of {horizon} sessions needs the trading calendar to date P&L")
    sessions = pd.DatetimeIndex(pd.to_datetime(list(calendar))).unique().sort_values()
    positions = sessions.get_indexer(dates)
    if (positions < 0).any():
        missing = dates[positions < 0][0].strftime("%Y-%m-%d")
        raise ValueError(f"Signal date {missing} is not a session of the trading calendar")
    positions = positions + int(horizon)
    if (positions >= len(sessions)).any():
        late = dates[positions >= len(sessions)][0].strftime("%Y-%m-%d")
        raise ValueError(
            f"The trading calendar ends before the return booked at {late} is earned, "
            f"{horizon} sessions later"
        )
    return sessions[positions]


def _is_normalized(index):
    """Whether ``_series`` would rebuild ``index`` into the same values: a sorted,
    unique (datetime, instrument) index of datetime64[ns] dates and str names."""
    if not isinstance(index, pd.MultiIndex) or list(index.names) != ["datetime", "instrument"]:
        return False
    dates, names = index.levels
    if dates.dtype != "datetime64[ns]" or names.dtype != object:
        return False
    if any(type(value) is not str for value in names):
        return False
    if any(len(codes) and codes.min() < 0 for codes in index.codes):
        return False  # a missing date or name
    return index.is_monotonic_increasing and index.is_unique


def _series(data, name):
    s = data if isinstance(data, pd.Series) else data.iloc[:, 0]
    if not isinstance(s.index, pd.MultiIndex) or s.index.nlevels < 2:
        raise ValueError(f"{name} must use a datetime/instrument MultiIndex")
    if _is_normalized(s.index):
        # Rebuilding would give the same index and order; the values are copied
        # as before, so callers still get a series of their own.
        return s.copy()
    names = list(s.index.names)
    di = names.index("datetime") if "datetime" in names else 0
    ii = names.index("instrument") if "instrument" in names else 1
    dt = pd.to_datetime(s.index.get_level_values(di), errors="coerce")
    if dt.isna().any():
        raise ValueError(f"{name} contains invalid datetimes")
    out = s.copy()
    out.index = pd.MultiIndex.from_arrays(
        [dt, s.index.get_level_values(ii).astype(str)], names=["datetime", "instrument"]
    )
    return out[~out.index.duplicated(keep="last")].sort_index()

def _rebalance_dates(dates, frequency):
    unique = pd.DatetimeIndex(dates.unique()).sort_values()
    if frequency == "day":
        return set(unique)
    period = unique.to_period("W-FRI" if frequency == "week" else "M")
    return set(pd.DataFrame({"date": unique, "period": period}).groupby("period", observed=True)["date"].max())

def _weights(group, quantile, minimum):
    group = group.sort_values("score")
    n = min(max(minimum, int(np.ceil(len(group) * quantile))), len(group) // 2)
    if n < 1:
        return {}
    low, high = group.iloc[:n], group.iloc[-n:]
    long = pd.Series(1.0 / n, index=high.index)
    short = pd.Series(-1.0 / n, index=low.index)
    result = {"long": long, "short": short, "long_short": pd.concat([long * .5, short * .5])}
    for i, members in enumerate(np.array_split(group.index.to_numpy(), 10), 1):
        if len(members):
            result[f"group_{i}"] = pd.Series(1.0 / len(members), index=members)
    return result

def _array_weights(scores, quantile, minimum):
    """``_weights`` for one row of a dense score panel (NaN = not scored).

    Returns ``{book: (column positions, weights)}``. Valid scores are sorted
    with the same quicksort pandas' ``sort_values`` uses, in the same
    instrument order, so ties resolve exactly as in ``_weights``.
    """
    columns = np.flatnonzero(~np.isnan(scores))
    ordered = columns[scores[columns].argsort(kind="quicksort")]
    n = min(max(minimum, int(np.ceil(len(ordered) * quantile))), len(ordered) // 2)
    if n < 1:
        return {}
    low, high = ordered[:n], ordered[-n:]
    long = np.full(n, 1.0 / n)
    short = np.full(n, -1.0 / n)
    result = {"long": (high, long), "short": (low, short),
              "long_short": (np.concatenate([high, low]), np.concatenate([long * .5, short * .5]))}
    for i, members in enumerate(np.array_split(ordered, 10), 1):
        if len(members):
            result[f"group_{i}"] = (members, np.full(len(members), 1.0 / len(members)))
    return result

def _summary(rows, rebalances, periods_per_year=252.0):
    if not rows:
        return {}
    frame = pd.DataFrame(rows).set_index("date").sort_index()
    net, gross = frame.net_return.clip(lower=-.999999), frame.gross_return.clip(lower=-.999999)
    ne, ge = (1 + net).cumprod(), (1 + gross).cumprod()
    periods, std = len(frame), float(net.std(ddof=1)) if len(frame) > 1 else 0.0
    ppy = float(periods_per_year)
    annual = lambda e: float(e.iloc[-1] ** (ppy / periods) - 1.0)
    # Wealth starts at 1.0, so a loss on the first day counts toward drawdown.
    dd = ne / np.maximum(ne.cummax(), 1.0) - 1
    active = frame.loc[frame.is_rebalance, "turnover"]
    return {
        "annualized_gross_return": annual(ge), "annualized_net_return": annual(ne),
        "total_net_return": float(ne.iloc[-1] - 1), "annualized_volatility": std * np.sqrt(ppy),
        "sharpe_ratio": float(net.mean() / std * np.sqrt(ppy)) if std > 0 else 0.0,
        "max_drawdown": float(dd.min()), "average_daily_turnover": float(frame.turnover.mean()),
        "average_turnover_per_rebalance": float(active.mean()) if len(active) else 0.0,
        "annualized_turnover": float(frame.turnover.mean() * ppy),
        "total_transaction_cost": float(frame.transaction_cost.sum()),
        "total_borrow_cost": float(frame.borrow_cost.sum()),
        "average_positions": float(frame.positions.mean()), "rebalance_count": int(rebalances),
        # Average share of gross exposure held in names with no return that day.
        "missing_return_exposure": float(frame["missing_return_exposure"].mean())
        if "missing_return_exposure" in frame else 0.0,
        "curve": [{"date": d.strftime("%Y-%m-%d"), "value": float(v - 1)} for d, v in ne.items()],
        "daily_net_returns": [
            {"date": d.strftime("%Y-%m-%d"), "value": float(v)}
            for d, v in net.items()
        ],
    }

def _wealth_path(gross, turnover, borrow, cost):
    """Cumulative wealth when every unit of turnover is charged ``cost``; clipped as in ``_summary``."""
    net = np.clip(gross - turnover * cost - borrow, -.999999, None)
    return net, np.cumprod(1.0 + net)


def cost_sensitivity(rows, periods_per_year=252.0, levels_bps=COST_SENSITIVITY_BPS):
    """Net performance of one portfolio at each one-way cost level in ``levels_bps``.

    Turnover is measured from weights that drift with gross returns, so it does
    not depend on the cost charged. The net return at cost c is therefore
    ``gross - turnover * c - borrow`` on every day, the same formula the
    backtest applies at its configured cost; nothing is re-simulated.

    ``break_even_bps`` is the cost at which the compounded net return over the
    whole sample is zero (None when the portfolio loses money before costs or
    never trades). ``annual_drag_per_10bps`` is the yearly return 10 bp of cost
    removes: annualized turnover x 0.001.
    """
    if not rows:
        return {}
    frame = pd.DataFrame(rows).set_index("date").sort_index()
    gross = frame.gross_return.to_numpy(dtype=float)
    turnover = frame.turnover.to_numpy(dtype=float)
    borrow = frame.borrow_cost.to_numpy(dtype=float)
    dates = [d.strftime("%Y-%m-%d") for d in frame.index]
    periods, ppy = len(frame), float(periods_per_year)
    levels = []
    for bps in levels_bps:
        net, wealth = _wealth_path(gross, turnover, borrow, bps / 1e4)
        std = float(np.std(net, ddof=1)) if periods > 1 else 0.0
        drawdown = wealth / np.maximum(np.maximum.accumulate(wealth), 1.0) - 1
        levels.append({
            "bps": bps,
            "annualized_net_return": float(wealth[-1] ** (ppy / periods) - 1.0),
            "total_net_return": float(wealth[-1] - 1.0),
            "sharpe_ratio": float(net.mean() / std * np.sqrt(ppy)) if std > 0 else 0.0,
            "max_drawdown": float(drawdown.min()),
            "curve": [{"date": d, "value": float(v - 1)} for d, v in zip(dates, wealth)],
        })

    def final_wealth(bps):
        return float(_wealth_path(gross, turnover, borrow, bps / 1e4)[1][-1])

    break_even = None
    if turnover.sum() > 0 and final_wealth(0.0) > 1.0:
        low, high = 0.0, 1e4
        if final_wealth(high) < 1.0:
            for _ in range(80):
                middle = (low + high) / 2
                low, high = (middle, high) if final_wealth(middle) > 1.0 else (low, middle)
            break_even = (low + high) / 2
    return {
        "levels": levels,
        "break_even_bps": break_even,
        "annual_drag_per_10bps": float(turnover.mean() * ppy * 1e-3),
    }


def compact_cost_sensitivity(analytics, max_points=300, base_cost=None, legs=COST_SENSITIVITY_LEGS):
    """The cost-sensitivity results of every frequency and leg, compact enough to store.

    Curves share one sampled date list per leg; the last date is always kept.
    """
    frequencies = {}
    for frequency, payload in (analytics or {}).items():
        blocks = {}
        for leg in legs:
            summary = (payload.get("portfolio_analytics") or {}).get(leg) or {}
            sensitivity = summary.get("cost_sensitivity") or {}
            levels = sensitivity.get("levels") or []
            if not levels or not levels[0].get("curve"):
                continue
            curve_dates = [point["date"] for point in levels[0]["curve"]]
            step = max(1, int(np.ceil(len(curve_dates) / max_points)))
            keep = list(range(0, len(curve_dates), step))
            if keep[-1] != len(curve_dates) - 1:
                keep.append(len(curve_dates) - 1)
            blocks[leg] = {
                "breakEvenBps": sensitivity.get("break_even_bps"),
                "annualDragPer10Bps": sensitivity.get("annual_drag_per_10bps"),
                "averageTurnoverPerRebalance": summary.get("average_turnover_per_rebalance"),
                "annualizedTurnover": summary.get("annualized_turnover"),
                "levels": [{
                    "bps": level["bps"],
                    "annualizedNetReturn": round(level["annualized_net_return"], 8),
                    "totalNetReturn": round(level["total_net_return"], 8),
                    "sharpeRatio": round(level["sharpe_ratio"], 8),
                    "maxDrawdown": round(level["max_drawdown"], 8),
                } for level in levels],
                "dates": [curve_dates[i] for i in keep],
                "curves": {
                    str(level["bps"]): [round(level["curve"][i]["value"], 6) for i in keep]
                    for level in levels
                },
            }
        if blocks:
            frequencies[frequency] = blocks
    if not frequencies:
        return {}
    return {
        "levelsBps": list(COST_SENSITIVITY_BPS),
        "baseBps": round(float(base_cost) * 1e4, 4) if base_cost is not None else None,
        "frequencies": frequencies,
    }


def held_returns(weights, day_returns, missing_return=0.0):
    """Returns earned by held names, and the gross weight whose return is missing.

    A held name earns its realized return whether or not it still has a
    signal. A return that does not exist (suspended, delisted after its final
    return, no data) is booked at ``missing_return``.
    """
    if day_returns is None:
        returns = pd.Series(np.nan, index=weights.index, dtype=float)
    else:
        returns = day_returns.reindex(weights.index).astype(float)
    missing = returns.isna().to_numpy()
    return returns.fillna(float(missing_return)), float(np.abs(weights.to_numpy()[missing]).sum())

def drift_weights(weights, returns, portfolio_return):
    """Weights after one period, as a fraction of the new portfolio value.

    Each position grows by its own return and the residual cash (1 - sum w)
    earns zero, so w_i' = w_i (1 + r_i) / (1 + R_p). This holds for long-only
    and for dollar-neutral long-short books alike.
    """
    nav = 1.0 + float(portfolio_return)
    if weights.empty or not np.isfinite(nav) or nav <= 1e-9:
        return pd.Series(dtype=float)
    return weights * (1.0 + returns) / nav

def calculate_multi_frequency_analytics(signal, realized, frequencies=("day",), *,
        quantile=.1, min_positions=20, transaction_cost=.0005, short_borrow_rate=0.0,
        periods_per_year=None, missing_return=0.0, label_horizon=0, calendar=None):
    """Daily P&L for daily/weekly/monthly rebalancing; long-short is 50/50.

    ``realized`` at date t is the return earned by a position formed from the
    signal at t. That return is earned ``label_horizon`` sessions of
    ``calendar`` after t (2 for the daily labels, see :func:`label_horizon`),
    and each P&L row is dated on that session, as CRSP and the Fama-French
    files date returns; factor regressions join on these dates. With the
    default horizon of 0, rows keep the signal date.

    Portfolios are formed from every name with a finite signal;
    whether its realized return later turns out to be missing is unknown at
    formation and is never used to choose names. Held names keep earning
    their realized return when their signal drops out (``realized`` may
    therefore cover more instruments than ``signal``). Between rebalances
    weights drift with returns, and rebalance turnover is measured from the
    drifted weights to the new targets.
    """
    score = _series(signal, "signal").replace([np.inf, -np.inf], np.nan).dropna()
    returns = _series(realized, "return").replace([np.inf, -np.inf], np.nan).dropna()
    if score.empty or returns.empty:
        raise ValueError("No prediction/return overlap for long-short analytics")
    score_dates = score.index.get_level_values("datetime")
    return_dates = returns.index.get_level_values("datetime")
    returns = returns[(return_dates >= score_dates.min()) & (return_dates <= score_dates.max())]
    if score.index.intersection(returns.index).empty:
        raise ValueError("No prediction/return overlap for long-short analytics")
    frequencies = list(dict.fromkeys(str(f).strip().lower() for f in frequencies)) or ["day"]
    bad = [f for f in frequencies if f not in VALID_FREQUENCIES]
    if bad:
        raise ValueError(f"Unsupported evaluation frequencies: {bad}")

    # Dense (date x instrument) panels. Columns are instruments in the same
    # lexicographic order _series sorts them, so each day's scored names come
    # out in the order the per-date pandas groups had; that keeps sort ties,
    # decile splits and summation order identical to the per-date loop.
    # A P&L date needs at least one observed return. The last sessions of a
    # sample have signals but no realized label yet and are not P&L dates.
    dates = pd.DatetimeIndex(returns.index.get_level_values("datetime").unique()).sort_values()
    instruments = pd.Index(np.unique(np.concatenate([
        score.index.get_level_values("instrument").to_numpy(dtype=object).astype(str),
        returns.index.get_level_values("instrument").to_numpy(dtype=object).astype(str),
    ])))
    ret_panel = np.full((len(dates), len(instruments)), np.nan)
    ret_panel[dates.get_indexer(returns.index.get_level_values("datetime")),
              instruments.get_indexer(returns.index.get_level_values("instrument"))] = returns.to_numpy(dtype=float)
    # Scores keep their own dtype so ties sort exactly as before.
    score_values = score.to_numpy()
    score_panel = np.full((len(dates), len(instruments)), np.nan, dtype=np.result_type(score_values.dtype, np.float32))
    row = dates.get_indexer(score.index.get_level_values("datetime"))
    keep = row >= 0
    score_panel[row[keep], instruments.get_indexer(score.index.get_level_values("instrument")[keep])] = score_values[keep]
    has_score = np.zeros(len(dates), dtype=bool)
    has_score[np.unique(row[keep])] = True
    signal_dates = dates[has_score]
    # Rebalancing runs on signal dates; P&L is booked when the return is earned.
    pnl_dates = _earned_sessions(dates, calendar, label_horizon)

    names = ["long", "short", "long_short", *[f"group_{i}" for i in range(1, 11)]]
    ppy = float(periods_per_year) if periods_per_year else default_periods_per_year()
    output = {}
    for frequency in frequencies:
        rebalance_dates = _rebalance_dates(signal_dates, frequency)
        rebalance_rows = np.zeros(len(dates), dtype=bool)
        if rebalance_dates:
            rebalance_rows[dates.get_indexer(pd.DatetimeIndex(sorted(rebalance_dates)))] = True
        # Each book is (instrument column positions, weights) in holding order.
        empty = (np.empty(0, dtype=np.intp), np.empty(0, dtype=float))
        current = {n: empty for n in names}
        records = {n: [] for n in names}
        scratch = np.zeros(len(instruments))
        count = 0
        for t, date in enumerate(dates):
            target = {}
            if rebalance_rows[t]:
                target = _array_weights(score_panel[t], quantile, min_positions)
                if target:
                    count += 1
            day = ret_panel[t]
            for name in names:
                turnover, rebalanced = 0.0, name in target
                if rebalanced:
                    cols, w = current[name]
                    new_cols, new_w = target[name]
                    scratch[new_cols] += new_w
                    scratch[cols] -= w
                    turnover = float(np.abs(scratch).sum())
                    scratch[new_cols] = 0.0
                    scratch[cols] = 0.0
                    current[name] = target[name]
                cols, weight = current[name]
                if not len(cols):
                    continue
                r = day[cols]
                missing_mask = np.isnan(r)
                missing = float(np.abs(weight[missing_mask]).sum())
                r = np.where(missing_mask, float(missing_return), r)
                gross = float((weight * r).sum())
                cost = turnover * transaction_cost
                exposure = float(np.abs(weight).sum())
                borrow = short_borrow_rate / ppy * float(np.abs(weight[weight < 0]).sum())
                records[name].append({"date": pnl_dates[t], "gross_return": gross,
                    "net_return": gross - cost - borrow, "turnover": turnover,
                    "transaction_cost": cost, "borrow_cost": borrow,
                    "positions": len(cols), "is_rebalance": rebalanced,
                    "missing_return_exposure": missing / exposure if exposure > 0 else 0.0})
                nav = 1.0 + gross
                current[name] = (cols, weight * (1.0 + r) / nav) if np.isfinite(nav) and nav > 1e-9 else empty
        portfolios = {n: _summary(records[n], count, ppy) for n in ("long", "short", "long_short") if records[n]}
        for n, summary in portfolios.items():
            summary["cost_sensitivity"] = cost_sensitivity(records[n], ppy)
        deciles = {n: _summary(records[n], count, ppy) for n in (f"group_{i}" for i in range(1, 11)) if records[n]}
        dr = pd.Series({int(n.split("_")[1]): v["annualized_net_return"] for n, v in deciles.items()})
        output[frequency] = {"portfolio_analytics": portfolios, "decile_analytics": deciles,
            "decile_monotonicity": float(dr.index.to_series().corr(dr, method="spearman")) if len(dr) > 1 else 0.0,
            "top_minus_bottom_annualized_return": float(dr.get(10, 0) - dr.get(1, 0))}
    return output


def calculate_ic_metrics(signal, realized):
    """Cross-sectional daily IC/RankIC means and information ratios."""
    joined = pd.concat([_series(signal, "signal").rename("score"),
                        _series(realized, "return").rename("realized_return")], axis=1, join="inner")
    joined = joined.replace([np.inf, -np.inf], np.nan).dropna()
    pearson, spearman = [], []
    for _, group in joined.groupby(level="datetime", sort=True):
        if len(group) < 3 or group.score.nunique() < 2 or group.realized_return.nunique() < 2:
            continue
        pearson.append(group.score.corr(group.realized_return, method="pearson"))
        spearman.append(group.score.corr(group.realized_return, method="spearman"))

    def summarize(values):
        series = pd.Series(values, dtype=float).dropna()
        if series.empty:
            return 0.0, 0.0
        mean = float(series.mean())
        std = float(series.std(ddof=1)) if len(series) > 1 else 0.0
        return mean, mean / std if std > 0 else 0.0

    ic, icir = summarize(pearson)
    rank_ic, rank_icir = summarize(spearman)
    return {"IC": ic, "ICIR": icir, "Rank IC": rank_ic, "Rank ICIR": rank_icir}

def flatten_analytics(analytics):
    flat = {}
    fields = ("annualized_gross_return", "annualized_net_return", "sharpe_ratio", "max_drawdown",
              "average_turnover_per_rebalance", "annualized_turnover",
              "total_transaction_cost", "total_borrow_cost", "rebalance_count")
    for frequency, payload in analytics.items():
        for portfolio, summary in payload.get("portfolio_analytics", {}).items():
            for field in fields:
                if field in summary:
                    flat[f"{frequency}.{portfolio}.{field}"] = float(summary[field])
        flat[f"{frequency}.decile_monotonicity"] = float(payload.get("decile_monotonicity", 0))
        flat[f"{frequency}.decile_top_minus_bottom_annualized_return"] = float(payload.get("top_minus_bottom_annualized_return", 0))
        for name, summary in payload.get("decile_analytics", {}).items():
            flat[f"{frequency}.{name}.annualized_net_return"] = float(summary["annualized_net_return"])
    return flat



GICS_LEVELS = ("gsector", "ggroup", "gind", "gsubind")


def _classification_levels(classifications, levels=None):
    if levels:
        return tuple(levels)
    if classifications is None:
        return GICS_LEVELS
    detected = tuple(str(column) for column in classifications.columns)
    return detected or GICS_LEVELS


def _normalize_classifications(classifications, levels=None):
    if classifications is None:
        return None
    levels = _classification_levels(classifications, levels)
    columns = [level for level in levels if level in classifications.columns]
    if not columns:
        return pd.DataFrame()
    return pd.concat(
        [_series(classifications[level], level).rename(level) for level in columns],
        axis=1,
    )


def industry_rank_signal(signal, classifications, level="gsector", levels=None):
    """Rank a signal within each date/industry bucket and center it around zero."""
    allowed = _classification_levels(classifications, levels)
    if level not in allowed:
        raise ValueError(f"Unsupported industry level: {level}")
    score = _series(signal, "signal").rename("signal")
    classifications = _normalize_classifications(classifications, allowed)
    if classifications is None or level not in classifications.columns:
        return pd.Series(dtype=float, name=f"{level}_rank")
    joined = pd.concat([score, classifications[[level]]], axis=1, join="inner")
    joined = joined.replace([np.inf, -np.inf], np.nan).dropna()
    if joined.empty:
        return pd.Series(dtype=float, name=f"{level}_rank")
    dates = joined.index.get_level_values("datetime")
    groups = [dates, joined[level]]
    ranked = joined.groupby(groups, observed=True)["signal"].rank(method="average")
    centered = ranked - ranked.groupby(groups, observed=True).transform("mean")
    scale = centered.abs().groupby(groups, observed=True).transform("max").replace(0, np.nan)
    ranked = (centered / scale).fillna(0.0)
    ranked.name = f"{level}_rank"
    return ranked.sort_index()


def calculate_industry_diagnostics(signal, classifications, levels=None):
    """Measure coverage and cross-sectional exposure at every configured level."""
    score = _series(signal, "signal").rename("signal")
    levels = _classification_levels(classifications, levels)
    classifications = _normalize_classifications(classifications, levels)
    output = {}
    for level in levels:
        if classifications is None or level not in classifications.columns:
            continue
        joined = pd.concat([score, classifications[[level]]], axis=1, join="inner")
        finite_score = joined["signal"].replace([np.inf, -np.inf], np.nan)
        valid = finite_score.notna()
        covered = valid & joined[level].notna()
        output[f"industry.{level}.coverage"] = float(covered.sum() / max(valid.sum(), 1))
        frame = joined.loc[covered, ["signal", level]].copy()
        if frame.empty:
            continue
        dates = frame.index.get_level_values("datetime")
        means = frame.groupby(dates)["signal"].transform("mean")
        stds = frame.groupby(dates)["signal"].transform("std").replace(0, np.nan)
        frame["zscore"] = (frame["signal"] - means) / stds
        group_exposure = frame.groupby([dates, frame[level]], observed=True)["zscore"].mean().dropna()
        if group_exposure.empty:
            continue
        output[f"industry.{level}.mean_abs_exposure"] = float(group_exposure.abs().mean())
        output[f"industry.{level}.max_abs_exposure"] = float(group_exposure.abs().max())
        abs_exp = group_exposure.abs()
        shares = abs_exp / abs_exp.groupby(level=0).transform("sum").replace(0, np.nan)
        hhi = shares.pow(2).groupby(level=0).sum().dropna()
        output[f"industry.{level}.exposure_hhi"] = float(hhi.mean()) if len(hhi) else 0.0
        output[f"industry.{level}.group_count"] = float(frame[level].nunique())
    return output


def calculate_industry_aware_analytics(
    signal, realized, classifications, frequencies=("day",), *,
    classification_levels=None, primary_level=None, robustness_level=None, **kwargs
):
    """Evaluate a factor using the selected market's industry hierarchy."""
    levels = _classification_levels(classifications, classification_levels)
    primary_level = primary_level or ("gsector" if "gsector" in levels else levels[0])
    robustness_level = robustness_level or (
        "ggroup" if "ggroup" in levels else (levels[1] if len(levels) > 1 else primary_level)
    )
    # Every step below normalizes its inputs; doing it once here lets each of
    # them take the already-normalized path instead of rebuilding the same
    # index again (returns are used five times, classifications three).
    signal = _series(signal, "signal")
    realized = _series(realized, "return")
    if classifications is not None:
        classifications = _normalize_classifications(classifications, levels)
    primary_signal = industry_rank_signal(signal, classifications, primary_level, levels)
    if primary_signal.empty:
        # Missing classifications must not discard an otherwise valid factor.
        # Evaluate the raw signal and mark the result explicitly as a fallback;
        # callers and the LLM can distinguish it from industry-neutral results.
        raw_signal = _series(signal, "signal").replace([np.inf, -np.inf], np.nan).dropna()
        raw = calculate_multi_frequency_analytics(
            raw_signal, realized, frequencies=frequencies, **kwargs
        )
        metrics = flatten_analytics(raw)
        metrics.update(calculate_ic_metrics(raw_signal, realized))
        metrics.update({f"industry.raw.{key}": value for key, value in calculate_ic_metrics(raw_signal, realized).items()})
        metrics.update(calculate_industry_diagnostics(raw_signal, classifications, levels))
        metrics["industry.neutralization_available"] = 0.0
        metrics[f"industry.primary_level_{primary_level}"] = 0.0
        metrics[f"industry.robustness_level_{robustness_level}"] = 0.0
        return raw_signal, raw, {}, metrics
    primary = calculate_multi_frequency_analytics(
        primary_signal, realized, frequencies=frequencies, **kwargs
    )
    metrics = flatten_analytics(primary)
    metrics.update(calculate_ic_metrics(primary_signal, realized))
    raw_ic = calculate_ic_metrics(signal, realized)
    metrics.update({f"industry.raw.{key}": value for key, value in raw_ic.items()})
    metrics.update(calculate_industry_diagnostics(signal, classifications, levels))
    metrics["industry.neutralization_available"] = 1.0

    robust_signal = industry_rank_signal(signal, classifications, robustness_level, levels)
    robust_analytics = {}
    if not robust_signal.empty:
        robust_analytics = calculate_multi_frequency_analytics(
            robust_signal, realized, frequencies=frequencies, **kwargs
        )
        robust_metrics = flatten_analytics(robust_analytics)
        robust_metrics.update(calculate_ic_metrics(robust_signal, realized))
        metrics.update({f"industry.{robustness_level}.robustness.{key}": value for key, value in robust_metrics.items()})

    metrics[f"industry.primary_level_{primary_level}"] = 1.0
    metrics[f"industry.robustness_level_{robustness_level}"] = 1.0
    return primary_signal, primary, robust_analytics, metrics
