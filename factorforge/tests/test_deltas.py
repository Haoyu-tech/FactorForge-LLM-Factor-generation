"""Delta files: rows of a later data release kept beside the base file."""
from quantaalpha.data.deltas import source_parts


def test_source_parts_lists_same_format_deltas_oldest_first(tmp_path):
    base = tmp_path / "Daily Stock File.zip"
    for name in [
        "Daily Stock File.zip",
        "Daily Stock File_delta_20261112.zip",
        "Daily Stock File_delta_20260515.zip",
        "Daily Stock File_delta_20261112.json",  # its manifest
        "._Daily Stock File_delta_20261112.zip",  # macOS AppleDouble on exFAT
        "Daily Stock File_patch_x_20261112.zip",
        "Other File_delta_20261112.zip",
    ]:
        (tmp_path / name).write_bytes(b"")
    assert [path.name for path in source_parts(base)] == [
        "Daily Stock File.zip",
        "Daily Stock File_delta_20260515.zip",
        "Daily Stock File_delta_20261112.zip",
    ]


def test_source_parts_keeps_parquet_deltas_for_a_parquet_base(tmp_path):
    base = tmp_path / "kelly_factor_153.parquet"
    for name in ["kelly_factor_153.parquet", "kelly_factor_153_delta_20260708.parquet",
                 "kelly_factor_153_delta_20260708.json"]:
        (tmp_path / name).write_bytes(b"")
    assert [path.name for path in source_parts(base)] == [
        "kelly_factor_153.parquet", "kelly_factor_153_delta_20260708.parquet",
    ]


def test_source_parts_handles_glob_characters_in_the_name(tmp_path):
    base = tmp_path / "CRSP Daily Index and Portfolios on S&P 500 [v2].zip"
    delta = tmp_path / "CRSP Daily Index and Portfolios on S&P 500 [v2]_delta_20261112.zip"
    for path in (base, delta):
        path.write_bytes(b"")
    assert source_parts(base) == [base, delta]
