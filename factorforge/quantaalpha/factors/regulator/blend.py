"""Detect signals blended with unequal hand-picked weights, e.g. 0.6*RANK(A) + 0.4*RANK(B).

Such weights are fitted to the validation window. Crossover rounds produced
them in a third of their factors (47 of 143 in the S&P 500 runs of 21 Nov-1 Dec 2026,
against about one in six for original and mutation rounds), so crossover
factors that contain one are sent back for regeneration.

A sum is flagged when it has at least two non-constant terms and their weights
are not all equal. A term's weight is its numeric multiplier (``c*X``,
``X*c``) or reciprocal divisor (``X/c``); an unscaled term has weight 1.
Equal-weight sums such as ``RANK(A) + RANK(B)`` or ``(A + B)/2`` pass, and so
do constant offsets such as ``RANK(A) - 0.5``.
"""
from __future__ import annotations

from quantaalpha.factors.coder.factor_ast import (
    BinaryOpNode,
    ConditionalNode,
    FunctionNode,
    Node,
    NumberNode,
    UnaryOpNode,
    parse_expression,
)


def _terms(node: Node) -> list[Node]:
    if isinstance(node, BinaryOpNode) and node.op in ("+", "-"):
        return _terms(node.left) + _terms(node.right)
    return [node]


def _const(node: Node) -> float | None:
    """The value of a numeric literal; the parser writes -0.5 as unary minus on 0.5."""
    if isinstance(node, NumberNode):
        return node.value
    if isinstance(node, UnaryOpNode) and node.op == "-" and isinstance(node.operand, NumberNode):
        return -node.operand.value
    return None


def _weight(node: Node) -> float:
    if isinstance(node, BinaryOpNode) and node.op == "*":
        left, right = _const(node.left), _const(node.right)
        if left is not None and right is None:
            return abs(left)
        if right is not None and left is None:
            return abs(right)
    if isinstance(node, BinaryOpNode) and node.op == "/":
        divisor = _const(node.right)
        if divisor and _const(node.left) is None:
            return abs(1 / divisor)
    if isinstance(node, UnaryOpNode):
        return _weight(node.operand)
    return 1.0


def _children(node: Node) -> list[Node]:
    if isinstance(node, FunctionNode):
        return list(node.args)
    if isinstance(node, BinaryOpNode):
        return [node.left, node.right]
    if isinstance(node, ConditionalNode):
        return [node.condition, node.true_expr, node.false_expr]
    if isinstance(node, UnaryOpNode):
        return [node.operand]
    return []


def _blends(node: Node) -> list[str]:
    if isinstance(node, BinaryOpNode) and node.op in ("+", "-"):
        terms = _terms(node)
        signals = [t for t in terms if _const(t) is None]
        found = []
        if len(signals) >= 2 and len({round(_weight(t), 9) for t in signals}) > 1:
            found.append(str(node))
        for term in terms:  # terms are never +/- nodes themselves
            found += [c for child in _children(term) for c in _blends(child)]
        return found
    return [c for child in _children(node) for c in _blends(child)]


def fixed_weight_blends(expression: str) -> list[str]:
    """Sub-expressions that sum signals with unequal fixed weights; [] if none or unparsable."""
    try:
        return _blends(parse_expression(expression))
    except Exception:
        return []
