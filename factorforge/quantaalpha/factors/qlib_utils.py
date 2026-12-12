import io
import os
import re
import shutil
import sys
from pathlib import Path

import pandas as pd

# render it with jinja
from jinja2 import Environment, StrictUndefined

from quantaalpha.factors.coder.config import FACTOR_COSTEER_SETTINGS
from quantaalpha.utils.env import QTDockerEnv
from quantaalpha.log import logger


def _data_folders_ready() -> bool:
    """True once both factor source files have been published."""
    return all(
        (Path(folder) / "daily_pv.h5").is_file()
        for folder in (FACTOR_COSTEER_SETTINGS.data_folder, FACTOR_COSTEER_SETTINGS.data_folder_debug)
    )


def generate_data_folder_from_qlib(use_local: bool = True):
    """Build the factor source files once per market, even with parallel trajectories.

    Parallel evolution tasks all start by asking for the data folder. Without
    coordination every process ran its own full Qlib export into the shared
    template directory, so N tasks did N identical exports that overwrote
    each other, and a failed export could pick up a previous market's file.
    Now one process builds under an exclusive lock in a private directory and
    publishes with atomic renames; the others wait and then reuse the result.
    """
    import fcntl
    import tempfile

    template_path = Path(__file__).parent / "data_template"
    data_folder = Path(FACTOR_COSTEER_SETTINGS.data_folder)
    debug_folder = Path(FACTOR_COSTEER_SETTINGS.data_folder_debug)
    build_root = data_folder.parent
    build_root.mkdir(parents=True, exist_ok=True)

    with open(build_root / ".generate.lock", "w") as lock:
        logger.info(f"Waiting for the factor data build lock in {build_root}")
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            if _data_folders_ready():
                logger.info("Factor data was built by another task; reusing it")
                return

            qtde = QTDockerEnv(is_local=use_local)
            qtde.prepare()
            with tempfile.TemporaryDirectory(prefix=".generate_", dir=build_root) as work:
                # Use current Python so the subprocess finds installed packages (e.g. qlib).
                logger.info(f"Generating factor data in {'local' if use_local else 'Docker'} at {work}")
                qtde.run(local_path=work, entry=f"{sys.executable} {template_path / 'generate.py'}")

                # The build directory starts empty, so a file here was written by this run.
                daily_pv_all = Path(work) / "daily_pv_all.h5"
                daily_pv_debug = Path(work) / "daily_pv_debug.h5"
                if not daily_pv_all.is_file() or not daily_pv_debug.is_file():
                    raise RuntimeError(f"generate.py did not produce daily_pv_all.h5 and daily_pv_debug.h5 in {work}")

                for source, folder in ((daily_pv_all, data_folder), (daily_pv_debug, debug_folder)):
                    folder.mkdir(parents=True, exist_ok=True)
                    shutil.copy(template_path / "README.md", folder / "README.md")
                    staged = folder / ".daily_pv.h5.partial"
                    shutil.move(str(source), staged)
                    os.replace(staged, folder / "daily_pv.h5")  # atomic publish
            logger.info("Data preparation done")
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
    


def get_file_desc(p: Path, variable_list=[]) -> str:
    """
    Get the description of a file based on its type.

    Parameters
    ----------
    p : Path
        The path of the file.

    Returns
    -------
    str
        The description of the file.
    """
    p = Path(p)

    JJ_TPL = Environment(undefined=StrictUndefined).from_string(
        """
{{file_name}}
```{{type_desc}}
{{content}}
```
"""
    )

    if p.name.endswith(".h5"):
        df = pd.read_hdf(p)
        # get df.head() as string with full width
        pd.set_option("display.max_columns", None)  # or 1000
        pd.set_option("display.max_rows", None)  # or 1000
        pd.set_option("display.max_colwidth", None)  # or 199

        if isinstance(df.index, pd.MultiIndex):
            df_info = f"MultiIndex names:, {df.index.names})\n"
        else:
            df_info = f"Index name: {df.index.name}\n"
        columns = df.dtypes.to_dict()
        filtered_columns = [f"{i, j}" for i, j in columns.items() if i in variable_list]
        if filtered_columns:
            df_info += "Related Data columns: \n"
            df_info += ",".join(filtered_columns)
        else:
            df_info += "Data columns: \n"
            df_info += ",".join(columns)
        df_info += "\n"
        if "REPORT_PERIOD" in df.columns:
            one_instrument = df.index.get_level_values("instrument")[0]
            df_on_one_instrument = df.loc[pd.IndexSlice[:, one_instrument], ["REPORT_PERIOD"]]
            df_info += f"""
A snapshot of one instrument, from which you can tell the distribution of the data:
{df_on_one_instrument.head(5)}
"""
        return JJ_TPL.render(
            file_name=p.name,
            type_desc="h5 info",
            content=df_info,
        )
    elif p.name.endswith(".md"):
        with open(p) as f:
            content = f.read()
            return JJ_TPL.render(
                file_name=p.name,
                type_desc="markdown",
                content=content,
            )
    else:
        raise NotImplementedError(
            f"file type {p.name} is not supported. Please implement its description function.",
        )


def get_data_folder_intro(
    fname_reg: str = ".*",
    flags=0,
    variable_mapping=None,
    use_local: bool = True,
) -> str:
    """
    Directly get the info of the data folder.
    It is for preparing prompting message.

    Parameters
    ----------
    fname_reg : str
        a regular expression to filter the file name.

    flags: str
        flags for re.match

    Returns
    -------
        str
            The description of the data folder.
    """

    if not _data_folders_ready():
        # FIXME: (xiao) I think this is writing in a hard-coded way.
        # get data folder intro does not imply that we are generating the data folder.
        generate_data_folder_from_qlib(use_local=use_local)
    content_l = []
    
    for p in Path(FACTOR_COSTEER_SETTINGS.data_folder_debug).iterdir():
        if re.match(fname_reg, p.name, flags) is not None:
            if variable_mapping:
                content_l.append(get_file_desc(p, variable_mapping.get(p.stem, [])))
            else:
                content_l.append(get_file_desc(p))
    return "\n----------------- file splitter -------------\n".join(content_l)
