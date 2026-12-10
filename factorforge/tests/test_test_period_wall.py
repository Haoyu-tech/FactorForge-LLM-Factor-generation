"""Nothing in the mining package can read held-out test results.

Test results are computed only on request, by ``factors.split_evaluation``
(called from the app after mining), and kept in ``factors.held_out_results``,
outside the factor libraries. If mining ever read them, each run would learn
from the test period and the held-out results would stop meaning anything.
"""
import ast
import copy
from pathlib import Path

from quantaalpha.backtest.factor_loader import assess_factor_quality

PACKAGE = Path(__file__).resolve().parents[1] / "quantaalpha"
STORE = "quantaalpha.factors.held_out_results"
REPORT = "quantaalpha.factors.split_evaluation"
# The only modules that may touch the held-out store.
MAY_OPEN_STORE = {"factors/split_evaluation.py", "factors/held_out_results.py"}


def _modules():
    return [path for path in PACKAGE.rglob("*.py") if "__pycache__" not in path.parts]


def _relative(path):
    return path.relative_to(PACKAGE).as_posix()


def _imports(path):
    """Every module name ``path`` imports, with relative imports resolved."""
    package = path.relative_to(PACKAGE.parent).with_suffix("").parts[:-1]
    names = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            parts = list(package[:len(package) - node.level + 1]) if node.level else []
            base = ".".join(parts + ([node.module] if node.module else []))
            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names)
    return names


def _imports_module(path, module):
    return any(name == module or name.startswith(module + ".") for name in _imports(path))


def test_only_the_split_evaluation_opens_the_held_out_store():
    openers = {_relative(path) for path in _modules() if _imports_module(path, STORE)}
    assert openers <= MAY_OPEN_STORE


def test_no_package_module_imports_the_split_evaluation():
    importers = {_relative(path) for path in _modules() if _imports_module(path, REPORT)}
    assert importers <= {"factors/split_evaluation.py"}


def _names_the_folder(value):
    """``held_out`` as a path part, e.g. ``"held_out"`` or ``"data/held_out/x.json"``."""
    return "held_out" in value.replace("\\", "/").split("/")


def test_no_other_module_names_the_held_out_folder():
    naming = set()
    for path in _modules():
        if _relative(path) in MAY_OPEN_STORE:
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and _names_the_folder(node.value):
                naming.add(_relative(path))
    assert naming == set()


def test_the_quality_score_ignores_test_results():
    factor = {
        "backtest_results": {"Rank IC": 0.03, "Rank ICIR": 0.3}, "market_mode": "us",
        "split_results": {
            "train": {"metrics": {"day.long_short.annualized_net_return": 0.08}},
            "valid": {"metrics": {"day.long_short.annualized_net_return": 0.05}},
        },
    }
    with_test = copy.deepcopy(factor)
    with_test["split_results"]["test"] = {"metrics": {"day.long_short.annualized_net_return": -0.9}}
    assert assess_factor_quality(with_test) == assess_factor_quality(factor)
