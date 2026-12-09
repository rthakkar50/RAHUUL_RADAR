import datetime as dt_mod
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from market.data_provider import OHLCV
from market.market_data_manager import MarketDataManager
from market.paytm_provider import PaytmMoneyProvider


def _bar(ts_iso: str, close: float = 100.0) -> OHLCV:
    dt = dt_mod.datetime.fromisoformat(ts_iso)
    return OHLCV(timestamp=dt, open=close - 1, high=close + 1, low=close - 2, close=close, volume=1000)


# ── Angel One unknown provenance even on reused provider ──────────────────────


def test_7_angel_one_unknown_provenance_on_reused_provider():
    paytm = PaytmMoneyProvider()
    # Prior Paytm success on SBIN.NS
    with patch.object(
        paytm,
        "_fetch_paytm_historical_ohlcv",
        return_value=([_bar("2026-12-01T11:55:00+05:30")], {"http_status": 200, "newest_candle_timestamp": "2026-12-01T11:55:00+05:30"}),
    ):
        paytm.get_ohlcv("SBIN.NS", interval="5m", period="5d")

    angel = MagicMock()
    angel.get_intraday.return_value = [_bar("2026-12-01T11:55:00+05:30")]
    mgr = MarketDataManager(yahoo_provider=MagicMock(), paytm_provider=paytm, angel_provider=angel, config=SimpleNamespace(market_provider="angel"))

    res = mgr.get_intraday("SBIN.NS", interval="5m", period="5d")
    assert res.provenance["provider"] == "AngelOne"
    assert res.provenance["candle_timestamp_type"] is None
