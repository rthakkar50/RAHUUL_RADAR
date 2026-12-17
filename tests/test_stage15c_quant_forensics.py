import asyncio
import sqlite3
from unittest.mock import patch

from api.main import get_ai_forensics_analysis, get_quant_backtest_analysis
from application.paper_trading_service import PaperTradingEngine


def test_quant_and_forensics_return_honest_empty_without_fabrication(tmp_path):
    db_file = str(tmp_path / "paper_empty.db")
    svc = PaperTradingEngine(db_path=db_file)

    with patch.object(PaperTradingEngine, "get_instance", return_value=svc):
        q_res = asyncio.run(get_quant_backtest_analysis(request=None))
        f_res = asyncio.run(get_ai_forensics_analysis(request=None))

    assert q_res["metrics"]["totalTrades"] == 0
    assert q_res["metrics"]["winRate"] == 0.0
    assert q_res["confidence_buckets"] == []
    assert q_res["scanner_rankings"] == []
    assert q_res["replays"] == []

    assert f_res["trades"] == []
    assert f_res["analytics"]["total_trades"] == 0
    assert f_res["engine_evolution"] == []
    assert f_res["root_cause_analysis"]["winning_patterns"] == []


def test_quant_and_forensics_compute_real_closed_paper_trades(tmp_path):
    db_file = str(tmp_path / "paper_trades.db")
    svc = PaperTradingEngine(db_path=db_file)

    pid1 = svc.execute_trade("INFY", "BUY", 1500.0, 1450.0, 1600.0, qty=10)
    assert pid1
    svc.close_position(pid1, 1580.0, reason="Target Hit")

    pid2 = svc.execute_trade("TCS", "BUY", 3500.0, 3400.0, 3700.0, qty=5)
    assert pid2
    svc.close_position(pid2, 3420.0, reason="SL Hit")

    with patch.object(PaperTradingEngine, "get_instance", return_value=svc):
        q_res = asyncio.run(get_quant_backtest_analysis(request=None))
        f_res = asyncio.run(get_ai_forensics_analysis(request=None))

    assert q_res["metrics"]["totalTrades"] == 2
    assert q_res["metrics"]["winRate"] == 50.0
    assert len(q_res["confidence_buckets"]) == 1
    assert "BUY Paper Trades (2)" in q_res["confidence_buckets"][0]["bucket"]
    assert len(q_res["scanner_rankings"]) == 2
    assert len(q_res["replays"]) == 2

    assert len(f_res["trades"]) == 2
    assert f_res["analytics"]["total_trades"] == 2
    assert f_res["analytics"]["win_rate"] == 50.0
    assert f_res["engine_evolution"] == []
    assert f_res["root_cause_analysis"]["mistake_distribution"].get("Manual") == 1
