"""The factor zoo a mining run's novelty check compares new factors against.

Without a zoo the check had nothing to compare with: ``factor_zoo_path`` was
null, and the in-memory zoo was rebuilt empty for every task. A run now builds
``<log_root>/factor_zoo.csv`` at start from every factor library of the same
market and universe (all earlier runs), and appends each finished round's
factors, so later rounds are checked against earlier ones too.

The CSV has two columns, ``factor_name`` and ``factor_expression``, the format
``FactorRegulator`` reads. The run publishes it through
``FACTOR_COSTEER_SETTINGS.factor_zoo_path`` and the matching environment
variable, so worker processes started for parallel rounds see it as well.
"""
from __future__ import annotations

import csv
import os
from pathlib import Path
from typing import Iterable

from quantaalpha.log import logger
from quantaalpha.utils.run_scope import library_in_scope, run_scope

ZOO_FILENAME = "factor_zoo.csv"
ZOO_ENV = "FACTOR_CoSTEER_FACTOR_ZOO_PATH"
_COLUMNS = ("factor_name", "factor_expression")


def _key(expression: str) -> str:
    return str(expression).replace(" ", "")


def scope_factors(factorlib_dir: Path, scope: dict | None = None) -> list[tuple[str, str]]:
    """(name, expression) of every factor in the scope's libraries, first occurrence of each expression."""
    from quantaalpha.factors.library import _decode_library_text

    scope = scope or run_scope()
    rows, seen = [], set()
    for path in sorted(Path(factorlib_dir).glob("all_factors_library_*.json")):
        try:
            library = _decode_library_text(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            logger.warning(f"Factor zoo: skipping {path.name}: {error}")
            continue
        if not library_in_scope(library.get("metadata") or {}, scope):
            continue
        for factor in (library.get("factors") or {}).values():
            expression = (factor or {}).get("factor_expression")
            if expression and _key(expression) not in seen:
                seen.add(_key(expression))
                rows.append((str(factor.get("factor_name") or ""), str(expression)))
    return rows


def build_run_zoo(log_root: Path, factorlib_dir: Path, scope: dict | None = None) -> Path:
    path = Path(log_root) / ZOO_FILENAME
    rows = scope_factors(factorlib_dir, scope)
    with open(path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(_COLUMNS)
        writer.writerows(rows)
    logger.info(f"Factor zoo: {len(rows)} known factors written to {path}")
    return path


def append_factors(zoo_path: Path, factors: Iterable[dict]) -> int:
    """Add a finished round's factors ({'name', 'expression'}) that the zoo does not have yet."""
    path = Path(zoo_path)
    with open(path, encoding="utf-8", newline="") as handle:
        known = {_key(row["factor_expression"]) for row in csv.DictReader(handle)}
    new = []
    for factor in factors:
        expression = factor.get("expression")
        if expression and _key(expression) not in known:
            known.add(_key(expression))
            new.append((str(factor.get("name") or ""), str(expression)))
    if new:
        with open(path, "a", encoding="utf-8", newline="") as handle:
            csv.writer(handle).writerows(new)
    return len(new)


def activate(zoo_path: Path) -> None:
    """Point this process's novelty checks, and any worker it starts, at ``zoo_path``."""
    from quantaalpha.factors.coder.config import FACTOR_COSTEER_SETTINGS

    os.environ[ZOO_ENV] = str(zoo_path)
    FACTOR_COSTEER_SETTINGS.factor_zoo_path = str(zoo_path)
