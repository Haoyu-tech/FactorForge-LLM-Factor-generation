"""Data builds must find Qlib's dump_bin.py in a clean clone."""
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quantaalpha.data import qlib_dump
from quantaalpha.data.qlib_dump import dump_bin_script

PROJECT_ROOT = Path(qlib_dump.__file__).resolve().parents[2]
BUNDLED = PROJECT_ROOT / "tools" / "qlib_scripts" / "dump_bin.py"


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True)
    path.write_text("")
    return path


def test_local_checkout_wins_over_the_bundled_copy(tmp_path):
    with pytest.raises(FileNotFoundError, match="dump_bin.py"):
        dump_bin_script(tmp_path)
    bundled = _touch(tmp_path / "tools" / "qlib_scripts" / "dump_bin.py")
    assert dump_bin_script(tmp_path) == bundled
    checkout = _touch(tmp_path / "tools" / "qlib-source" / "scripts" / "dump_bin.py")
    assert dump_bin_script(tmp_path) == checkout


# The Binance build passes --exclude_fields; the WRDS and A-share builds --include_fields.
@pytest.mark.parametrize("field_args", [
    ["--exclude_fields", "date,symbol"],
    ["--file_suffix", ".csv", "--include_fields", "close,volume"],
])
def test_bundled_script_writes_qlib_binaries(tmp_path, field_args):
    source, store = tmp_path / "csv", tmp_path / "store"
    source.mkdir()
    pd.DataFrame({
        "date": ["2020-01-02", "2020-01-03"], "symbol": "AAA",
        "close": [10.0, 11.0], "volume": [100.0, 200.0],
    }).to_csv(source / "aaa.csv", index=False)
    subprocess.run([
        sys.executable, str(BUNDLED), "dump_all", "--data_path", str(source),
        "--qlib_dir", str(store), "--freq", "day", "--date_field_name", "date",
        "--symbol_field_name", "symbol", *field_args,
    ], check=True)
    assert (store / "calendars" / "day.txt").read_text().split() == ["2020-01-02", "2020-01-03"]
    written = {path.name for path in (store / "features" / "aaa").iterdir()}
    assert written == {"close.day.bin", "volume.day.bin"}
    # The first value is the offset into the calendar.
    close = np.fromfile(store / "features" / "aaa" / "close.day.bin", dtype="<f4")
    assert close.tolist() == [0.0, 10.0, 11.0]
