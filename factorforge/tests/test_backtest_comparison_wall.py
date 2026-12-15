"""Mining code cannot reach the backtest comparison or the saved coefficients.

Both are computed from test-period (2015-2025) returns: the comparison reads
whole backtest runs, and every Lasso/PLS refit inside the test period fits on
test-period returns. If mining read either one, it would learn from the test
period. Only the backtest modules that write, keep or compare runs may use them.
"""
import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "quantaalpha"
COMPARISON = "quantaalpha.backtest.run_comparison"
PIN = "quantaalpha.backtest.benchmark_pin"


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


def test_nothing_in_the_package_imports_the_backtest_comparison():
    importers = {_relative(path) for path in _modules() if _imports_module(path, COMPARISON)}
    assert importers <= {"backtest/run_comparison.py"}


def test_only_backtest_modules_reach_the_saved_coefficients():
    importers = {_relative(path) for path in _modules() if _imports_module(path, PIN)}
    assert importers <= {"backtest/kelly_expanding.py", "backtest/retention.py", "backtest/run_comparison.py"}
    naming = set()
    for path in _modules():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and "_coefficients.parquet" in node.value:
                naming.add(_relative(path))
    assert naming <= {"backtest/benchmark_pin.py"}
