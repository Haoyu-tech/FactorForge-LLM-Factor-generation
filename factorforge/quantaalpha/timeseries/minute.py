"""Low-frequency factors built from minute bars.

``M_STD($return)`` is the standard deviation of the minute returns inside one
bar. Every ``M_*`` call turns the minutes of a bar into one number known at that
bar's close, so the rest of the formula treats it like any other bar field:
``TS_MEAN(M_STD($return), 24)`` averages it over the last 24 bars.
"""
from __future__ import annotations

import ast
import re
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

from quantaalpha.timeseries.data import load_minutes

MINUTE_FIELDS = ("$open", "$high", "$low", "$close", "$volume", "$return", "$progress")
_CALL = re.compile(r"(?<![A-Za-z0-9_$])M_([A-Za-z0-9_]*)\s*\(", re.IGNORECASE)
PLACEHOLDER = "$minute"


def _moment(x: np.ndarray, order: int) -> np.ndarray:
    deviation = x - np.nanmean(x, axis=1, keepdims=True)
    variance = np.nanmean(deviation ** 2, axis=1)
    # Rounding leaves a tiny variance on constant data; its higher moments mean nothing.
    flat = variance <= 1e-24 * np.nanmax(np.abs(x), axis=1) ** 2
    return np.nanmean(deviation ** order, axis=1) / np.where(flat, np.nan, variance) ** (order / 2)


def _corr(x: np.ndarray, y: np.ndarray) -> np.ndarray:
    missing = np.isnan(x) | np.isnan(y)
    x, y = np.where(missing, np.nan, x), np.where(missing, np.nan, y)
    dx, dy = (v - np.nanmean(v, axis=1, keepdims=True) for v in (x, y))
    scale = np.sqrt(np.nanmean(dx ** 2, axis=1) * np.nanmean(dy ** 2, axis=1))
    flat = scale <= 1e-12 * np.nanmax(np.abs(x), axis=1) * np.nanmax(np.abs(y), axis=1)
    return np.nanmean(dx * dy, axis=1) / np.where(flat, np.nan, scale)


AGGREGATES = {
    "SUM": lambda x: np.where(np.isnan(x).all(axis=1), np.nan, np.nansum(x, axis=1)),
    "MEAN": lambda x: np.nanmean(x, axis=1),
    "STD": lambda x: np.nanstd(x, axis=1),
    "SKEW": lambda x: _moment(x, 3),
    "KURT": lambda x: _moment(x, 4) - 3.0,
    "MAX": lambda x: np.nanmax(x, axis=1),
    "MIN": lambda x: np.nanmin(x, axis=1),
    "FIRST": lambda x: x[:, 0],
    "LAST": lambda x: x[:, -1],
    "CORR": _corr,
}
_FUNCTIONS = {"ABS": (np.abs, 1), "SIGN": (np.sign, 1), "LOG": (np.log, 1), "SQRT": (np.sqrt, 1),
              "MAX": (np.maximum, 2), "MIN": (np.minimum, 2)}
_BINARY = {ast.Add: np.add, ast.Sub: np.subtract, ast.Mult: np.multiply, ast.Div: np.divide}
_COMPARE = {ast.Gt: np.greater, ast.GtE: np.greater_equal, ast.Lt: np.less, ast.LtE: np.less_equal,
            ast.Eq: np.equal, ast.NotEq: np.not_equal}


def extract(expression: str) -> tuple[str, list[tuple[str, str]]]:
    """Replace each ``M_*`` call by a placeholder field. Raises ValueError on a malformed call."""
    if PLACEHOLDER in expression.lower():
        raise ValueError(f"fields not in the bar data: {PLACEHOLDER}")
    calls: list[tuple[str, str]] = []
    outer, position = "", 0
    while match := _CALL.search(expression, position):
        name, depth, end = match.group(1).upper(), 1, match.end()
        while end < len(expression) and depth:
            depth += {"(": 1, ")": -1}.get(expression[end], 0)
            end += 1
        if depth:
            raise ValueError("unbalanced parentheses")
        if name not in AGGREGATES:
            raise ValueError(f"unknown minute function M_{name}; use M_" + ", M_".join(AGGREGATES))
        call = (name, expression[match.end():end - 1])
        _parse(*call)
        if call not in calls:
            calls.append(call)
        outer += f"{expression[position:match.start()]}{PLACEHOLDER}{calls.index(call)}"
        position = end
    return outer + expression[position:], calls


def _parse(name: str, inner: str) -> list[ast.expr]:
    where = f"inside M_{name}"
    if "?" in inner:
        raise ValueError(f"{where}: multiply by a condition such as ($return > 0) instead of using ?:")
    if _CALL.search(inner):
        raise ValueError(f"{where}: minute functions cannot be nested")
    fields = set(re.findall(r"\$\w+", inner))
    if unknown := sorted(fields - set(MINUTE_FIELDS)):
        raise ValueError(f"{where}: unknown fields {', '.join(unknown)}")
    if not fields:
        raise ValueError(f"{where}: no $field")
    source = inner.replace("&&", " and ").replace("||", " or ").replace("$", "F_")
    try:
        arguments = ast.parse(f"f({source})", mode="eval").body.args
    except (SyntaxError, AttributeError) as exc:
        raise ValueError(f"{where}: invalid expression") from exc
    if len(arguments) != (2 if name == "CORR" else 1):
        raise ValueError(f"{where}: wrong number of arguments")
    for argument in arguments:
        _check(argument, where)
    return arguments


def _check(node: ast.expr, where: str) -> None:
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return
    if isinstance(node, ast.Name) and node.id.startswith("F_"):
        return
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY:
        children = [node.left, node.right]
    elif isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        children = [node.operand]
    elif isinstance(node, ast.BoolOp):
        children = node.values
    elif isinstance(node, ast.Compare) and len(node.ops) == 1 and type(node.ops[0]) in _COMPARE:
        children = [node.left, *node.comparators]
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords:
        function = _FUNCTIONS.get(node.func.id.upper())
        if function is None:
            raise ValueError(f"{where}: {node.func.id} is not available; use {', '.join(_FUNCTIONS)}")
        if len(node.args) != function[1]:
            raise ValueError(f"{where}: {node.func.id} takes {function[1]} argument(s)")
        children = node.args
    else:
        raise ValueError(f"{where}: only + - * / comparisons, && || and {', '.join(_FUNCTIONS)} are available")
    for child in children:
        _check(child, where)


def _compute(node: ast.expr, fields: dict[str, np.ndarray]):
    if isinstance(node, ast.Constant):
        return float(node.value)
    if isinstance(node, ast.Name):
        return fields["$" + node.id[2:]]
    if isinstance(node, ast.BinOp):
        return _BINARY[type(node.op)](_compute(node.left, fields), _compute(node.right, fields))
    if isinstance(node, ast.UnaryOp):
        value = _compute(node.operand, fields)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BoolOp):
        combine = np.logical_and if isinstance(node.op, ast.And) else np.logical_or
        values = [np.not_equal(_compute(value, fields), 0) for value in node.values]
        return combine.reduce(np.broadcast_arrays(*values)).astype(float)
    if isinstance(node, ast.Compare):
        left, right = _compute(node.left, fields), _compute(node.comparators[0], fields)
        return np.asarray(_COMPARE[type(node.ops[0])](left, right), dtype=float)
    return _FUNCTIONS[node.func.id.upper()][0](*(_compute(argument, fields) for argument in node.args))


class Minutes:
    """One asset's minute bars, read from disk on first use."""

    def __init__(self, data_dir: str | Path | None = None, symbol: str = "", frame: pd.DataFrame | None = None):
        self.source, self.frame = (data_dir, symbol), frame
        self.index: pd.DatetimeIndex | None = None
        self.fields: dict[str, np.ndarray] = {}

    def _align(self, index: pd.DatetimeIndex) -> None:
        """Lay the minutes out as one row per bar. Minutes after the last bar are never touched."""
        if self.index is not None and self.index.equals(index):
            return
        if self.frame is None:
            print("loading minute bars", flush=True)
            self.frame = load_minutes(*self.source)
        step = index[1] - index[0]
        width = int(step / pd.Timedelta(minutes=1))
        start, stop = self.frame.index.searchsorted([index[0], index[-1] + step])
        rows = self.frame.iloc[start:stop]
        if len(rows) != len(index) * width:
            raise ValueError(f"The minute data ({self.frame.index[0]} to {self.frame.index[-1]}) does not cover "
                             f"the bars ({index[0]} to {index[-1]})")
        # The first minute's return uses the close just before it, which is in the past.
        returns = self.frame["close"].iloc[max(start - 1, 0):stop].pct_change().iloc[start - max(start - 1, 0):]
        shape = (len(index), width)
        self.fields = {f"${name}": rows[name].to_numpy().reshape(shape) for name in rows}
        self.fields["$return"] = returns.to_numpy().reshape(shape)
        self.fields["$progress"] = np.broadcast_to(np.arange(1, width + 1) / width, shape)
        self.index = index

    def add_fields(self, bars: pd.DataFrame, calls: list[tuple[str, str]]) -> pd.DataFrame:
        """``bars`` with one extra column per ``M_*`` call."""
        self._align(bars.index)
        extra = {}
        with warnings.catch_warnings(), np.errstate(all="ignore"):
            warnings.simplefilter("ignore", RuntimeWarning)  # bars whose minutes are all missing
            for number, (name, inner) in enumerate(calls):
                values = [np.broadcast_to(_compute(node, self.fields), self.fields["$close"].shape)
                          for node in _parse(name, inner)]
                values = [np.where(np.isfinite(value), value, np.nan) for value in values]
                extra[f"{PLACEHOLDER[1:]}{number}"] = AGGREGATES[name](*values)
        return bars.assign(**extra)
