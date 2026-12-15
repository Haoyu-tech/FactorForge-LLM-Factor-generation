"""All-market CRSP store: common-stock filter, split adjustment, monthly screens."""
import json
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quantaalpha.data import crsp_universe as C
from quantaalpha.data.wrds_adapter import (
    DERIVED_QUARTERLY_FIELDS, FUNDQ_REL, INDUSTRY_FIELDS, RAW_QUARTERLY_FIELDS, SP500_INDEX_REL,
)
from quantaalpha.market.universes import (
    MARKET_PATTERN, US_MARKET_LABELS, is_crsp_all, us_market, wrds_qlib_dir,
)


def test_cumulative_price_factor_divides_history_before_a_split():
    # CIZ DlyFacPrc is a ratio: 1.0 on ordinary days, 2.0 on a 2-for-1 split's
    # ex-date (day 1). Missing and non-positive values (0 on liquidation) count as 1.
    divisor = C.cumulative_price_factor(pd.Series([np.nan, 2.0, 1.0, 0.0, -1.0]))
    assert divisor.tolist() == [2.0, 1.0, 1.0, 1.0, 1.0]
    raw = np.array([100.0, 50.0, 51.0, 52.0, 53.0])
    assert (raw / divisor).tolist() == [50.0, 50.0, 51.0, 52.0, 53.0]
    assert C.cumulative_price_factor(pd.Series([], dtype=float)).size == 0


def test_ordinary_days_leave_prices_unchanged():
    # Regression: DlyFacPrc = 1.0 on every ordinary day was read as "ratio - 1",
    # doubling the divisor per day, so 1987-2024 prices became 0 and volume inf.
    divisor = C.cumulative_price_factor(pd.Series([1.0] * 2000))
    assert np.all(divisor == 1.0)
    # 4-for-1 split (AAPL 2020) then 2-for-1, with ordinary days around them.
    steps = [1.0] * 5 + [4.0] + [1.0] * 5 + [2.0] + [1.0] * 5
    divisor = C.cumulative_price_factor(pd.Series(steps))
    assert divisor[:5].tolist() == [8.0] * 5
    assert divisor[5:11].tolist() == [2.0] * 6
    assert divisor[11:].tolist() == [1.0] * 6


def test_common_stock_mask_requires_every_rule():
    good = {column: next(iter(sorted(allowed))) for column, allowed in C.COMMON_STOCK_RULES.items()}
    rows = [good, {**good, "SecuritySubType": "ETF"}, {**good, "PrimaryExch": "X"},
            {**good, "ConditionalType": "NT"}, {**good, "IssuerType": "REIT"}]
    assert C.common_stock_mask(pd.DataFrame(rows)).tolist() == [True, False, False, False, False]


def test_monthly_eligibility_ranks_firms_and_applies_to_next_month():
    jan = pd.Period("2020-01", "M")
    snapshots = pd.DataFrame({
        "permno": [1, 4, 2, 5],
        "permco": [11, 11, 22, 55],
        "month": [jan] * 4,
        "price": [100.0, 20.0, 3.0, 5.0],
        # Firm 11 is two share classes (60 + 50 = 110) and outranks firm 55 (100).
        "cap": [60.0, 50.0, 1.0, 100.0],
    })
    screens = C.monthly_eligibility(snapshots, min_price=5.0, top_n=1).set_index("permno")
    assert set(screens["month"]) == {pd.Period("2020-02", "M")}
    assert screens["price_ok"].to_dict() == {1: True, 4: True, 2: False, 5: True}
    assert screens["top_ok"].to_dict() == {1: True, 4: True, 2: False, 5: False}


def test_membership_intervals_split_on_gaps():
    dates = pd.to_datetime(["2020-01-02", "2020-01-03", "2020-01-06", "2020-01-07"])
    assert C.membership_intervals(dates, [True, True, False, True]) == [
        ("2020-01-02", "2020-01-03"), ("2020-01-07", "2020-01-07"),
    ]
    assert C.membership_intervals(dates, [False] * 4) == []


def test_universe_registry_routes_crsp_markets_to_the_all_market_store(tmp_path):
    assert us_market("crsp_top3000") == "crsp_top3000"
    assert us_market("csi300") == "sp500"
    assert is_crsp_all("crsp_all_p5") and not is_crsp_all("sp500")
    env = {"WRDS_QLIB_DATA_DIR": "/a", "WRDS_ALL_QLIB_DATA_DIR": "/b"}
    assert wrds_qlib_dir("sp500", env, tmp_path) == "/a"
    assert wrds_qlib_dir("crsp_all", env, tmp_path) == "/b"
    assert wrds_qlib_dir("crsp_all", {}, tmp_path) == str(tmp_path / "data" / "qlib" / "wrds_crsp_all")
    import re
    assert all(re.match(MARKET_PATTERN, name) for name in US_MARKET_LABELS)


# ---------------------------------------------------------------- end to end

def _zip_csv(path, frame):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(path.stem + ".csv", frame.to_csv(index=False))


def _dsf_row(permno, permco, date, price, cap, facpr=1.0, ret=0.0, vol=1000.0, **overrides):
    row = {column: next(iter(sorted(allowed))) for column, allowed in C.COMMON_STOCK_RULES.items()}
    row.update({
        "PERMNO": permno, "PERMCO": permco, "SecurityNm": "X, INC", "DlyCalDt": date,
        "DlyDelFlg": "N", "DlyPrc": price, "DlyCap": cap, "DlyRet": ret, "DlyVol": vol,
        "DlyClose": price, "DlyLow": price, "DlyHigh": price, "DlyOpen": price, "DlyFacPrc": facpr,
    })
    row.update(overrides)
    return row


def _wrds_tree(root):
    days = ["2020-01-30", "2020-01-31", "2020-02-03", "2020-02-04", "2020-03-02"]
    rows = []
    # PERMNO 1: 2-for-1 split on 2020-02-04, plus a duplicated row on 01-31.
    for day, price, facpr in zip(days, [100, 100, 100, 50, 52], [1.0, 1.0, 1.0, 2.0, 1.0]):
        rows.append(_dsf_row(1, 11, day, price, 600.0, facpr=facpr, vol=1000.0))
    rows.insert(2, _dsf_row(1, 11, "2020-01-31", 100, 600.0))
    # PERMNO 4: a second share class of firm 11.
    rows += [_dsf_row(4, 11, day, 20, 500.0) for day in days]
    # PERMNO 2: a $3 stock that delists after 02-03; the CIZ delisting row must be dropped.
    rows += [_dsf_row(2, 22, day, 3, 1.0, ret=0.01) for day in days[:3]]
    rows.append(_dsf_row(2, 22, "2020-02-04", None, None, ret=-0.5, DlyDelFlg="Y"))
    # PERMNO 3: an ETF, never in any universe.
    rows += [_dsf_row(3, 33, day, 40, 900.0, SecuritySubType="ETF") for day in days]
    _zip_csv(root / C.DSF_REL, pd.DataFrame(rows))

    legacy = root / "CRSP" / "Legacy Data  Stock  Events" / "CRSP Stock Events - Delisting Information.zip"
    _zip_csv(legacy, pd.DataFrame({"PERMNO": [2], "DLSTDT": ["2020-02-03"], "DLSTCD": [550],
                                   "DLRET": [np.nan], "HEXCD": [1]}))
    modern = root / "CRSP" / "Stock - Version 2" / "Delisting Information.zip"
    _zip_csv(modern, pd.DataFrame({"PERMNO": [2], "DelistingDt": ["2020-02-03"], "DelRet": [-0.5],
                                   "PrimaryExch": ["N"]}))

    fundq = {"LPERMNO": [1], "datadate": ["2019-12-31"], "rdq": ["2020-01-30"]}
    for name in ["cheq", "dlttq", "dlcq", "oibdpq", "cogsq", *RAW_QUARTERLY_FIELDS, *INDUSTRY_FIELDS]:
        fundq.setdefault(name, [10.0])
    _zip_csv(root / FUNDQ_REL, pd.DataFrame(fundq))
    _zip_csv(root / SP500_INDEX_REL, pd.DataFrame({
        "DlyCalDt": days, "DlyTotRet": [0.0] * 5, "DlyTotInd": [100.0, 101, 102, 103, 104],
    }))


def _feature(store, symbol, field):
    calendar = pd.read_csv(store / "calendars" / "day.txt", header=None)[0].tolist()
    raw = np.fromfile(store / "features" / symbol / f"{field}.day.bin", dtype=np.float32)
    start = int(raw[0])
    return dict(zip(calendar[start:start + raw.size - 1], raw[1:].astype(float)))


def test_build_writes_three_universes_with_adjusted_prices(tmp_path, monkeypatch):
    pytest.importorskip("pyarrow")
    root = tmp_path / "wrds"
    _wrds_tree(root)
    store = tmp_path / "qlib" / "wrds_crsp_all"
    project_root = Path(C.__file__).resolve().parents[2]
    work = tmp_path / "work"
    real_to_csv = pd.DataFrame.to_csv

    def to_csv_with_apple_double(frame, path=None, *args, **kwargs):
        # Mimic exFAT: macOS writes a "._name" AppleDouble file beside each file.
        result = real_to_csv(frame, path, *args, **kwargs)
        if path is not None and not Path(path).name.startswith("._"):
            Path(path).with_name("._" + Path(path).name).write_bytes(b"\x00\x05\x16\x07")
        return result

    monkeypatch.setattr(pd.DataFrame, "to_csv", to_csv_with_apple_double)
    manifest = C.build_crsp_all_qlib(
        root, store, project_root, "2020-01-01", "2020-12-31", block_size=1 << 12, top_n=1,
        work_dir=work,
    )
    monkeypatch.undo()

    def instruments(name):
        return sorted((store / "instruments" / f"{name}.txt").read_text().split("\n")[:-1])

    assert instruments("crsp_all") == [
        "P1\t2020-01-30\t2020-03-02", "P2\t2020-01-30\t2020-02-03", "P4\t2020-01-30\t2020-03-02",
    ]
    # Screens start in February: January has no prior month-end. P2 trades at $3.
    assert instruments("crsp_all_p5") == ["P1\t2020-02-03\t2020-03-02", "P4\t2020-02-03\t2020-03-02"]
    # top_n=1 at the firm level keeps both share classes of PERMCO 11.
    assert instruments("crsp_top3000") == ["P1\t2020-02-03\t2020-03-02", "P4\t2020-02-03\t2020-03-02"]
    assert not (store / "features" / "p3").exists()

    close = _feature(store, "p1", "close")
    assert [close[d] for d in ["2020-01-30", "2020-01-31", "2020-02-03", "2020-02-04", "2020-03-02"]] == [
        50.0, 50.0, 50.0, 50.0, 52.0]
    volume = _feature(store, "p1", "volume")
    assert volume["2020-01-30"] == 2000.0 and volume["2020-02-04"] == 1000.0
    ret_total = _feature(store, "p2", "ret_total")
    assert ret_total["2020-02-03"] == pytest.approx(1.01 * 0.5 - 1.0)
    assert "2020-02-04" not in ret_total or np.isnan(ret_total["2020-02-04"])
    # Fundamentals reported on 2020-01-30 are first usable on the next session.
    atq = _feature(store, "p1", "atq")
    assert np.isnan(atq["2020-01-30"]) and atq["2020-01-31"] == 10.0
    assert set(DERIVED_QUARTERLY_FIELDS) <= set(manifest["fundamental_fields"])
    assert (store / "features" / "^gspc" / "close.day.bin").exists()

    saved = json.loads((store / "wrds_manifest.json").read_text())
    assert saved["securities"] == 3
    assert saved["membership_intervals"] == {"crsp_all": 3, "crsp_all_p5": 2, "crsp_top3000": 2}
    assert saved["delisting_rows_dropped"] == 1
    assert not (work / "wrds_crsp_all_raw").exists()
    assert not (work / "wrds_crsp_all_staging").exists()
    assert not any(path.name.startswith("._") for path in (store / "features").iterdir())


def _split_export(path, date_column, last_base_date, vintage="20200401"):
    """Move rows after ``last_base_date`` from a zipped export into a delta file beside it."""
    frame = pd.read_csv(path)
    late = frame[date_column] > last_base_date
    _zip_csv(path, frame[~late])
    _zip_csv(path.with_name(f"{path.stem}_delta_{vintage}.zip"), frame[late])


def test_build_reads_delta_files_after_each_export(tmp_path):
    """Rows of a later WRDS release, kept as ``<stem>_delta_<vintage>.zip`` beside the
    daily stock file, the delisting file and the S&P 500 index file, are appended
    when the store is built: the store is the one a single complete file gives."""
    pytest.importorskip("pyarrow")
    from quantaalpha.data.delisting_returns import MODERN_DELISTING_REL

    project_root = Path(C.__file__).resolve().parents[2]
    stores = {}
    for name in ("whole", "split"):
        root = tmp_path / name / "wrds"
        _wrds_tree(root)
        if name == "split":
            _split_export(root / C.DSF_REL, "DlyCalDt", "2020-02-03")
            _split_export(root / SP500_INDEX_REL, "DlyCalDt", "2020-02-03")
            _split_export(root / MODERN_DELISTING_REL, "DelistingDt", "2020-01-31")
            # macOS AppleDouble companions on exFAT must not be read as deltas.
            delta = root / C.DSF_REL
            delta.with_name(f"._{delta.stem}_delta_20200401.zip").write_bytes(b"\x00\x05\x16\x07")
        stores[name] = tmp_path / name / "qlib" / "wrds_crsp_all"
        manifest = C.build_crsp_all_qlib(
            root, stores[name], project_root, "2020-01-01", "2020-12-31", block_size=1 << 12,
            top_n=1, work_dir=tmp_path / name / "work",
        )
    whole, split = stores["whole"], stores["split"]

    for universe in ("crsp_all", "crsp_all_p5", "crsp_top3000"):
        path = Path("instruments") / f"{universe}.txt"
        assert (split / path).read_text() == (whole / path).read_text()
    assert (split / "calendars" / "day.txt").read_text() == (whole / "calendars" / "day.txt").read_text()
    for symbol, field in [("p1", "close"), ("p1", "volume"), ("p2", "ret_total"), ("^gspc", "close")]:
        assert _feature(split, symbol, field) == pytest.approx(_feature(whole, symbol, field), nan_ok=True)
    # The split on 2020-02-04 is in the delta: base-file prices are still adjusted for it.
    assert _feature(split, "p1", "close")["2020-01-30"] == 50.0
    # The delisting return is only in the delisting delta.
    assert _feature(split, "p2", "ret_total")["2020-02-03"] == pytest.approx(1.01 * 0.5 - 1.0)
    assert manifest["source_parts"] == ["Daily Stock File.zip", "Daily Stock File_delta_20200401.zip"]
