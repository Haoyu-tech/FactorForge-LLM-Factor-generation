"""Parallel trajectories must share one factor-data build, never a stale file."""
import threading
import time
from pathlib import Path

import pytest

from quantaalpha.factors import qlib_utils


class FakeEnv:
    builds = 0
    lock = threading.Lock()

    def __init__(self, is_local=True):
        pass

    def prepare(self):
        pass

    def run(self, local_path=None, entry=None, **_):
        with FakeEnv.lock:
            FakeEnv.builds += 1
        time.sleep(0.3)  # long enough for the other callers to queue up
        Path(local_path, "daily_pv_all.h5").write_text("all")
        Path(local_path, "daily_pv_debug.h5").write_text("debug")
        return ""


class EmptyEnv(FakeEnv):
    def run(self, local_path=None, entry=None, **_):
        return ""  # export failed silently: writes nothing


@pytest.fixture
def folders(tmp_path, monkeypatch):
    all_dir, debug_dir = tmp_path / "src" / "all", tmp_path / "src" / "debug"
    monkeypatch.setattr(qlib_utils.FACTOR_COSTEER_SETTINGS, "data_folder", str(all_dir))
    monkeypatch.setattr(qlib_utils.FACTOR_COSTEER_SETTINGS, "data_folder_debug", str(debug_dir))
    FakeEnv.builds = 0
    return all_dir, debug_dir


def test_concurrent_callers_build_once(folders, monkeypatch):
    monkeypatch.setattr(qlib_utils, "QTDockerEnv", FakeEnv)
    errors = []

    def call():
        try:
            if not qlib_utils._data_folders_ready():
                qlib_utils.generate_data_folder_from_qlib()
        except Exception as error:  # pragma: no cover - reported below
            errors.append(error)

    threads = [threading.Thread(target=call) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert FakeEnv.builds == 1
    all_dir, debug_dir = folders
    assert (all_dir / "daily_pv.h5").read_text() == "all"
    assert (debug_dir / "daily_pv.h5").read_text() == "debug"
    assert not list(all_dir.parent.glob(".generate_*"))  # temp build dir removed


def test_failed_export_raises_instead_of_using_stale_template(folders, monkeypatch):
    # A stale file from another market sitting in the template directory
    # must never be published.
    monkeypatch.setattr(qlib_utils, "QTDockerEnv", EmptyEnv)
    with pytest.raises(RuntimeError, match="did not produce"):
        qlib_utils.generate_data_folder_from_qlib()
    assert not qlib_utils._data_folders_ready()
