import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.telegram_intelligence import TelegramIntelligence


def test_scanner_summary_shows_entry_sl_targets_and_signal_filter():
    intel = TelegramIntelligence.get_instance()
    sample_payload = {
        "universe_size": 218,
        "total_scanned": 218,
        "qualified_results": [
            {
                "Symbol": "BOSCHLTD.NS",
                "Signal": "STRONG_BUY",
                "Score": 86.17,
                "Confidence": 100.0,
                "Price": 59100.0,
                "Entry": 57950.0,
                "Stop Loss": 55746.07,
                "Target 1": 62357.86,
                "Target 2": 64561.79,
                "Risk Reward": "1:2.0",
                "Entry Decision": "ENTER NOW",
                "Trend": "Strong Bullish",
            },
            {
                "Symbol": "INFY.NS",
                "Signal": "SELL",
                "Score": 79.5,
                "Confidence": 82.0,
                "Price": 1500.0,
                "Entry": 1495.0,
                "Stop Loss": 1525.0,
                "Target 1": 1445.0,
                "Target 2": 1420.0,
                "Risk Reward": "1:1.7",
                "Entry Decision": "RETEST FIRST",
                "Trend": "Bearish",
            },
        ],
    }

    with patch.object(intel, "_fetch_api", return_value=sample_payload):
        swing_out = intel.get_scanner_summary("swing")
        sell_out = intel.get_scanner_summary("swing", signal_filter="SELL")

    assert "BOSCHLTD.NS" in swing_out
    assert "86.17" in swing_out
    assert "Entry: `₹57950.0`" in swing_out
    assert "SL: `₹55746.07`" in swing_out
    assert "T1: `₹62357.86`" in swing_out
    assert "T2: `₹64561.79`" in swing_out
    assert "R:R `1:2.0`" in swing_out
    assert "/explain SYMBOL" in swing_out

    assert "INFY.NS" in sell_out
    assert "BOSCHLTD.NS" not in sell_out
    assert "Entry: `₹1495.0`" in sell_out
    assert "SL: `₹1525.0`" in sell_out
