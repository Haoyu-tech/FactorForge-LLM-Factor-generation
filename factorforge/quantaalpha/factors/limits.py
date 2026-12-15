"""The limits a proposed factor must meet, from one place.

They come from the `factor` section of configs/experiment.yaml. The same values
are stated in the construction and feedback prompts, enforced by the factor
regulator and the quality gate, and travel to parallel workers inside the
quality-gate settings as a plain dict.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, fields
from typing import Any, Mapping


@dataclass(frozen=True)
class FactorLimits:
    symbol_length: int = 300
    """Longest expression allowed, in characters."""
    base_features: int = 6
    """Most distinct $fields one expression may use."""
    free_args_ratio: float = 0.5
    """Numeric constants must be fewer than this share of the expression's nodes."""
    factors_per_hypothesis: int = 3
    """Factors kept from each construction step."""

    @classmethod
    def from_run_config(cls, run_cfg: Mapping[str, Any] | None) -> "FactorLimits":
        factor = (run_cfg or {}).get("factor") or {}
        complexity = factor.get("complexity") or {}
        values = {
            "symbol_length": complexity.get("symbol_length_threshold"),
            "base_features": complexity.get("base_features_threshold"),
            "free_args_ratio": complexity.get("free_args_ratio_threshold"),
            "factors_per_hypothesis": factor.get("factors_per_hypothesis"),
        }
        return cls.from_dict(values)

    @classmethod
    def from_dict(cls, values: Mapping[str, Any] | None) -> "FactorLimits":
        values = values or {}
        kwargs = {}
        for field in fields(cls):
            value = values.get(field.name)
            if value is not None:
                kwargs[field.name] = type(field.default)(value)
        return cls(**kwargs)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
