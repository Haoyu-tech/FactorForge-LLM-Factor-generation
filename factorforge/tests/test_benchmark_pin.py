"""The pinned benchmark run survives retention, and only a Kelly-only run can be pinned."""
import json
import os

import pytest

from quantaalpha.backtest import benchmark_pin as BP
from quantaalpha.backtest.retention import enforce_backtest_retention


def _run(folder, stem, source="kelly_jkp", mtime=1_000):
    metrics = folder / f"{stem}{BP.METRICS_SUFFIX}"
    metrics.write_text(json.dumps({"factor_source": source, "run_id": f"id-{stem}", "metrics": {}}))
    companions = [folder / f"{stem}{suffix}" for suffix in BP.COMPANION_SUFFIXES]
    for path in companions:
        path.write_bytes(b"x")
    for path in [metrics, *companions]:
        os.utime(path, (mtime, mtime))
    return [metrics, *companions]


def test_a_pinned_run_outlives_the_newest_n_rule(tmp_path):
    old = _run(tmp_path, "kelly_jkp_expanding_old", mtime=1_000)
    middle = _run(tmp_path, "kelly_jkp_expanding_middle", mtime=2_000)
    new = _run(tmp_path, "kelly_jkp_llm_expanding_new", source="kelly_llm", mtime=3_000)
    BP.pin_benchmark(tmp_path, "kelly_jkp_expanding_old")

    enforce_backtest_retention(tmp_path, project_root=tmp_path, keep=1)

    assert all(path.exists() for path in old + new)
    # The unpinned older run goes, coefficients file included.
    assert not any(path.exists() for path in middle)


def test_pinning_replaces_the_previous_benchmark(tmp_path):
    _run(tmp_path, "kelly_jkp_expanding_a")
    _run(tmp_path, "kelly_jkp_expanding_b")
    BP.pin_benchmark(tmp_path, "kelly_jkp_expanding_a")
    entry = BP.pin_benchmark(tmp_path, "kelly_jkp_expanding_b")
    assert entry["stem"] == "kelly_jkp_expanding_b"
    assert entry["run_id"] == "id-kelly_jkp_expanding_b"
    assert BP.benchmark_stem(tmp_path) == "kelly_jkp_expanding_b"
    assert BP.pinned_stems(tmp_path) == {"kelly_jkp_expanding_b"}


def test_only_a_saved_kelly_only_run_can_be_pinned(tmp_path):
    _run(tmp_path, "kelly_jkp_llm_expanding_x", source="kelly_llm")
    with pytest.raises(ValueError, match="Kelly-only"):
        BP.pin_benchmark(tmp_path, "kelly_jkp_llm_expanding_x")
    with pytest.raises(FileNotFoundError):
        BP.pin_benchmark(tmp_path, "missing_run")
    with pytest.raises(FileNotFoundError):
        BP.pin_benchmark(tmp_path, "../kelly_jkp_llm_expanding_x")
    assert BP.benchmark_stem(tmp_path) is None
