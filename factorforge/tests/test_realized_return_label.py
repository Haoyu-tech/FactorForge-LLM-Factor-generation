"""Mining scores US stocks on total returns, which include delisting losses.

A close-to-close price change misses dividends and the CRSP delisting return,
so a name that delists at a loss looked flat in mining while the backtest
(``Ref($ret_total, -2)``) booked the loss.
"""
from quantaalpha.market.profile import (
    describe_evaluation_protocol,
    get_market_profile,
    realized_return_expression,
)

CLOSE_LABEL = "Ref($close, -2) / Ref($close, -1) - 1"


def _store(tmp_path, ret_total):
    instrument = tmp_path / "store" / "features" / "a"
    instrument.mkdir(parents=True)
    (instrument / "close.day.bin").write_bytes(b"")
    if ret_total:
        (instrument / "ret_total.day.bin").write_bytes(b"")
    return tmp_path / "store"


def test_us_store_with_total_returns_uses_them(tmp_path):
    profile = get_market_profile({"MARKET_MODE": "us"})
    assert realized_return_expression(profile, _store(tmp_path, True)) == "Ref($ret_total, -2)"


def test_us_store_without_total_returns_uses_the_close(tmp_path):
    profile = get_market_profile({"MARKET_MODE": "us"})
    assert realized_return_expression(profile, _store(tmp_path, False)) == CLOSE_LABEL


def test_china_uses_the_adjusted_close(tmp_path):
    profile = get_market_profile({"MARKET_MODE": "cn"})
    assert realized_return_expression(profile, _store(tmp_path, True)) == CLOSE_LABEL


def test_protocol_text_says_us_returns_include_delistings(tmp_path):
    text = describe_evaluation_protocol(
        {"MARKET_MODE": "us", "QLIB_DATA_DIR": str(_store(tmp_path, True))}
    )
    assert "day t+1 to day t+2" in text
    assert "delisting" in text
