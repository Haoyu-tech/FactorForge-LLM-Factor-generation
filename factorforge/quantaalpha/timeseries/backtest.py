"""Single-asset walk-forward backtest.

Timing. A factor value at bar t uses data up to the close of bar t. The order
fills at the open of bar t+1, and that position earns open[t+2] / open[t+1] - 1.
The forecast target over ``horizon`` bars is open[t+1+horizon] / open[t+1] - 1.

Selection. The trade threshold is chosen on the validation period with a model
fitted on the training period only. In the test period the ridge model is
refitted on all earlier data every ``refit_months`` months, leaving out rows
whose target is not yet known. Test results never enter a choice.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from quantaalpha.timeseries.data import BARS_PER_DAY

DAYS_PER_YEAR = 365.25
THRESHOLD_QUANTILES = (0.0, 0.5, 0.7, 0.8, 0.9, 0.95)
COST_LEVELS_BPS = (0.0, 1.0, 2.0, 5.0, 10.0)
NORMALIZE_DAYS = 30
RIDGE = 0.01
MIN_FIT_ROWS = 1000


def bar_returns(bars: pd.DataFrame) -> pd.Series:
    """Return earned by a position decided at each bar's close."""
    return bars["open"].shift(-2) / bars["open"].shift(-1) - 1.0


def forward_returns(bars: pd.DataFrame, horizon: int) -> pd.Series:
    return bars["open"].shift(-1 - horizon) / bars["open"].shift(-1) - 1.0


def funding_per_bar(index: pd.DatetimeIndex, daily: pd.Series | None, per_day: int) -> pd.Series:
    """Funding paid by a long position decided at each bar.

    That position is held during the next bar; a day's total is spread evenly over its bars.
    """
    if daily is None:
        return pd.Series(0.0, index=index)
    held = (index + (index[1] - index[0])).normalize()
    return pd.Series(daily.reindex(held).to_numpy() / per_day, index=index).fillna(0.0)


def normalize(factors: pd.DataFrame, window: int) -> pd.DataFrame:
    """Trailing z-score, so no value depends on later bars."""
    rolling = factors.rolling(window, min_periods=max(2, window // 4))
    return ((factors - rolling.mean()) / rolling.std().replace(0.0, np.nan)).clip(-3.0, 3.0)


class _Ridge:
    def __init__(self, x: np.ndarray, y: np.ndarray):
        self.center = x.mean(axis=0)
        centered = x - self.center
        gram = centered.T @ centered / len(x)
        self.beta = np.linalg.solve(gram + RIDGE * np.eye(x.shape[1]), centered.T @ (y - y.mean()) / len(x))
        self.level = y.mean()
        self.size = np.sort(np.abs(self.predict(x)))

    def predict(self, x: np.ndarray) -> np.ndarray:
        # The sample mean return is left out: it would turn past drift into a standing long position.
        return (x - self.center) @ self.beta

    def threshold(self, quantile: float) -> float:
        return float(np.quantile(self.size, quantile)) if quantile > 0 else 0.0


def _fit(x: pd.DataFrame, y: pd.Series, start, end: pd.Timestamp, horizon: int) -> _Ridge:
    """Fit on bars in [start, end) whose target was fully known before ``end``."""
    stop = x.index.searchsorted(end) - (horizon + 1)
    first = x.index.searchsorted(pd.Timestamp(start))
    rows = slice(first, max(first, stop))
    features, target = x.iloc[rows], y.iloc[rows]
    keep = features.notna().all(axis=1) & target.notna()
    if int(keep.sum()) < MIN_FIT_ROWS:
        raise ValueError(f"Only {int(keep.sum())} usable training bars before {end.date()}; need {MIN_FIT_ROWS}")
    return _Ridge(features[keep].to_numpy(), target[keep].to_numpy())


def to_positions(forecast: pd.Series, threshold, horizon: int, mode: str) -> pd.Series:
    """Equal slices held ``horizon`` bars each: the average of the last ``horizon`` targets."""
    target = np.sign(forecast).where(forecast.abs() > threshold, 0.0).fillna(0.0)
    if mode == "long":
        target = target.clip(lower=0.0)
    return target.rolling(horizon, min_periods=1).sum() / horizon


def portfolio(position: pd.Series, returns: pd.Series, cost: float, funding: pd.Series) -> pd.DataFrame:
    """Per-bar profit and loss on the capital, starting flat."""
    turnover = position.diff().fillna(position).abs()
    frame = pd.DataFrame({
        "position": position, "turnover": turnover, "gross": position * returns,
        "cost": turnover * cost, "funding": position * funding,
    })
    frame["net"] = frame["gross"] - frame["cost"] - frame["funding"]
    return frame


def _daily(values: pd.Series) -> pd.Series:
    return (1.0 + values).groupby(values.index.normalize()).prod() - 1.0


def summarize(frame: pd.DataFrame) -> dict:
    daily = _daily(frame["net"])
    years = len(daily) / DAYS_PER_YEAR
    equity = (1.0 + frame["net"]).cumprod()
    total = float(equity.iloc[-1])
    deviation = float(daily.std())
    sharpe = float(daily.mean() / deviation * np.sqrt(DAYS_PER_YEAR)) if deviation > 0 else None
    peak = np.maximum(equity.cummax(), 1.0)
    turnover = float(frame["turnover"].sum())
    return {
        "annualized_net_return": float(total ** (1.0 / years) - 1.0) if total > 0 else -1.0,
        "total_net_return": total - 1.0,
        "annualized_volatility": deviation * np.sqrt(DAYS_PER_YEAR),
        "sharpe_ratio": sharpe,
        "sharpe_t_stat": sharpe * np.sqrt(years) if sharpe is not None else None,
        "max_drawdown": float((equity / peak - 1.0).min()),
        "annualized_gross_mean": float(frame["gross"].sum() / years),
        "annualized_cost": float(frame["cost"].sum() / years),
        "annualized_funding": float(frame["funding"].sum() / years),
        "annualized_turnover": turnover / years,
        "breakeven_cost_bps": float((frame["gross"] - frame["funding"]).sum() / turnover * 1e4) if turnover else None,
        "average_exposure": float(frame["position"].abs().mean()),
        "long_share": float((frame["position"] > 0).mean()),
        "short_share": float((frame["position"] < 0).mean()),
    }


def time_series_ic(signal: pd.Series, target: pd.Series, horizon: int) -> dict:
    """Spearman correlation with the forward return; the t value counts non-overlapping bars only."""
    pair = pd.concat([signal, target], axis=1, keys=["signal", "target"]).dropna()
    if len(pair) < 30 or pair["signal"].nunique() < 2:
        return {"ic": None, "t_stat": None, "observations": len(pair)}
    ic = float(pair["signal"].rank().corr(pair["target"].rank()))
    effective = len(pair) / horizon
    t_stat = ic * np.sqrt(max(effective - 2, 1) / max(1.0 - ic * ic, 1e-12))
    return {"ic": ic, "t_stat": float(t_stat), "observations": len(pair)}


def _segment(index: pd.DatetimeIndex, dates) -> slice:
    start, end = pd.Timestamp(dates[0]), pd.Timestamp(dates[1]) + pd.Timedelta(days=1)
    return slice(index.searchsorted(start), index.searchsorted(end))


def run(bars: pd.DataFrame, factors: pd.DataFrame, *, interval: str, segments: dict, horizon: int = 4,
        mode: str = "long_short", cost_bps: float = 5.0, refit_months: int = 3,
        daily_funding: pd.Series | None = None) -> dict:
    if mode not in ("long", "long_short"):
        raise ValueError("mode must be 'long' or 'long_short'")
    if horizon < 1 or factors.empty:
        raise ValueError("Need a horizon of at least one bar and at least one usable factor")
    bounds = [pd.Timestamp(d) for name in ("train", "valid", "test") for d in segments[name]]
    if bounds != sorted(bounds) or bounds[1] == bounds[2] or bounds[3] == bounds[4]:
        raise ValueError("Training, validation and test periods must be ordered and must not overlap")

    index, per_day = bars.index, BARS_PER_DAY[interval]
    x = normalize(factors, NORMALIZE_DAYS * per_day)
    y, returns = forward_returns(bars, horizon), bar_returns(bars)
    funding = funding_per_bar(index, daily_funding, per_day)
    cost = cost_bps / 1e4
    train, valid, test = (_segment(index, segments[name]) for name in ("train", "valid", "test"))
    # The last bars have no later open to trade at.
    test = slice(test.start, min(test.stop, len(index) - 2))
    if valid.stop <= valid.start or test.stop <= test.start:
        raise ValueError("No bars in the validation or test period")

    train_start = segments["train"][0]
    model = _fit(x, y, train_start, index[valid.start], horizon)
    forecast = pd.Series(model.predict(x.iloc[valid].to_numpy()), index=index[valid])
    trials = []
    for quantile in THRESHOLD_QUANTILES:
        position = to_positions(forecast, model.threshold(quantile), horizon, mode)
        # Stop before the test period so that no validation profit uses a test price.
        stop = len(position) - 2
        result = summarize(portfolio(position, returns.iloc[valid], cost, funding.iloc[valid]).iloc[:stop])
        trials.append({"quantile": quantile, "sharpe_ratio": result["sharpe_ratio"],
                       "annualized_net_return": result["annualized_net_return"]})
    chosen = max(trials, key=lambda t: -np.inf if t["sharpe_ratio"] is None else t["sharpe_ratio"])["quantile"]

    predictions, thresholds, refits = [], [], []
    cursor, final = index[test.start], index[test.stop - 1]
    while cursor <= final:
        following = cursor + pd.DateOffset(months=refit_months)
        block = slice(index.searchsorted(cursor), min(index.searchsorted(following), test.stop))
        model = _fit(x, y, train_start, index[block.start], horizon)
        rows = index[block]
        predictions.append(pd.Series(model.predict(x.iloc[block].to_numpy()), index=rows))
        thresholds.append(pd.Series(model.threshold(chosen), index=rows))
        refits.append({"date": str(rows[0].date()), "coefficients": dict(zip(x.columns, map(float, model.beta)))})
        cursor = following
    forecast, threshold = pd.concat(predictions), pd.concat(thresholds)
    position = to_positions(forecast, threshold, horizon, mode)
    test_returns, test_funding = returns.iloc[test], funding.iloc[test]
    strategy = portfolio(position, test_returns, cost, test_funding)
    hold = portfolio(pd.Series(1.0, index=index[test]), test_returns, cost, test_funding)

    def curve(frame):
        return (1.0 + _daily(frame["net"])).cumprod() - 1.0

    curves = pd.concat([curve(strategy), curve(hold)], axis=1, keys=["strategy", "hold"])
    yearly = []
    for year, rows in strategy.groupby(strategy.index.year):
        yearly.append({"year": int(year), "strategy": float((1 + rows["net"]).prod() - 1),
                       "hold": float((1 + hold.loc[rows.index, "net"]).prod() - 1)})
    sign_hits = (np.sign(forecast) == np.sign(y.iloc[test]))[forecast.abs() > threshold]
    return {
        "strategy": summarize(strategy),
        "buy_and_hold": summarize(hold),
        "forecast_ic": time_series_ic(forecast, y.iloc[test], horizon),
        "directional_accuracy": float(sign_hits.mean()) if len(sign_hits) else None,
        "threshold_quantile": chosen,
        "validation_trials": trials,
        "factor_ic": [
            {"name": name, **{part: time_series_ic(x[name].iloc[rows], y.iloc[rows], horizon)
                              for part, rows in (("train", slice(train.start, train.stop - horizon - 1)),
                                                 ("valid", slice(valid.start, valid.stop - horizon - 1)),
                                                 ("test", test))}}
            for name in x.columns
        ],
        "cost_sensitivity": [
            {"cost_bps": level, **{key: value for key, value in summarize(
                portfolio(position, test_returns, level / 1e4, test_funding)).items()
                if key in ("annualized_net_return", "sharpe_ratio", "max_drawdown")}}
            for level in COST_LEVELS_BPS
        ],
        "yearly": yearly,
        "refits": refits,
        "curve": [{"date": str(day.date()), "strategy": float(row.strategy), "hold": float(row.hold)}
                  for day, row in curves.iterrows()],
        "funding_included": daily_funding is not None,
        "test_bars": len(strategy),
    }
