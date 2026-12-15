"""Locate Qlib's ``dump_bin.py``, which the pyqlib wheel does not ship."""
from pathlib import Path


def dump_bin_script(project_root: str | Path) -> Path:
    """Prefer a local Qlib checkout in tools/qlib-source, else the bundled copy."""
    tools = Path(project_root) / "tools"
    candidates = (
        tools / "qlib-source" / "scripts" / "dump_bin.py",
        tools / "qlib_scripts" / "dump_bin.py",
    )
    for script in candidates:
        if script.is_file():
            return script
    raise FileNotFoundError(
        "Qlib's dump_bin.py was not found; looked in: " + ", ".join(map(str, candidates))
    )
