"""
Priority 3 Stage 13: Isolated mocked API tests for account-specific
GET /api/v1/brokers/funds, /holdings, and /positions contracts.
"""

import asyncio
import math
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from starlette.requests import Request

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import api.main as main_mod
from broker.angel.angel_broker import AngelBroker
from broker.models.order import Funds
from broker.paytm.paytm_broker import _PaytmPosition


def _make_get_request(path: str, headers=None, query_string: bytes = b"") -> Request:
    header_list = []
    if headers:
        for k, v in headers.items():
            header_list.append((k.lower().encode("latin1"), v.encode("latin1")))

    async def receive():
        return {"type": "http.request", "body": b""}

    scope = {
        "type": "http",
        "method": "GET",
        "path": path,
        "headers": header_list,
        "query_string": query_string,
    }
    return Request(scope, receive)


class _FakeBrokerManager:
    def __init__(self, broker):
        self._broker = broker

    def get_broker(self):
        return self._broker


def _make_paytm_adapter(client_id="PML_S13_A", connected=True):
    broker = MagicMock()
    type(broker).__name__ = "PaytmBroker"
    broker.supports_live_funds = True
    broker.supports_live_holdings = True
    broker.supports_live_positions = True
    broker.is_connected = connected
    broker.expected_client_id = client_id
    return broker


class TestAPIAccountDataContractStage13(unittest.TestCase):
    def setUp(self):
        self._orig_enforce = os.environ.get("ENFORCE_API_AUTH")
        self._orig_key = os.environ.get("RADAR_API_KEY")
        os.environ["ENFORCE_API_AUTH"] = "false"
        os.environ.pop("RADAR_API_KEY", None)

    def tearDown(self):
        if self._orig_enforce is None:
            os.environ.pop("ENFORCE_API_AUTH", None)
        else:
            os.environ["ENFORCE_API_AUTH"] = self._orig_enforce
        if self._orig_key is None:
            os.environ.pop("RADAR_API_KEY", None)
        else:
            os.environ["RADAR_API_KEY"] = self._orig_key

    def test_01_02_03_06_07_08_funds_preserves_total_capital_nulls_and_provenance(self):
        funds = Funds(available_margin=100000.0, used_margin=20000.0, available_cash=100000.0, collateral=None)
        funds.total_capital = 120000.0
        funds.account_id = "PAYTM:PML_S13_A"
        funds.retrieved_at = "2026-12-11T09:00:00+00:00"
        funds.broker_timestamp = None
        funds.data_availability = "PARTIAL"
        funds.provenance = {"source": "paytm_funds_summary_api", "retrieved_at_source": "local_retrieval_clock"}

        broker = _make_paytm_adapter("PML_S13_A")
        broker.get_funds.return_value = funds

        with patch("broker.broker_manager.BrokerManager", return_value=_FakeBrokerManager(broker)), \
             patch.object(main_mod, "_PORTFOLIO_DB", "/nonexistent/paper.db"):
            res = asyncio.run(main_mod.get_broker_funds(_make_get_request("/api/v1/brokers/funds")))

        self.assertEqual(res["status"], "OK")
        self.assertEqual(res["account_id"], "PAYTM:PML_S13_A")
        self.assertEqual(res["total_capital"], 120000.0)
        self.assertEqual(res["available_cash"], 100000.0)
        self.assertEqual(res["used_margin"], 20000.0)
        self.assertIsNone(res["collateral"])
        self.assertIsNone(res["broker_timestamp"])
        self.assertEqual(res["retrieved_at"], "2026-12-11T09:00:00+00:00")
        self.assertEqual(res["data_availability"], "PARTIAL")
        self.assertEqual(res["provenance"]["retrieved_at_source"], "local_retrieval_clock")
        self.assertNotIn("total_equity", res)

    def test_04_holdings_preserves_null_current_price_and_provenance(self):
        pos = _PaytmPosition(
            symbol="RELIANCE",
            qty=10,
            avg_price=2400.0,
            ltp=None,
            realized_pnl=0.0,
            unrealized_pnl=None,
        )
        pos.account_id = "PAYTM:PML_S13_A"
        pos.price_available = False
        pos.data_availability = "PRICE_UNAVAILABLE"
        pos.retrieved_at = "2026-12-11T09:05:00+00:00"
        pos.broker_timestamp = None
        pos.provenance = {"source": "paytm_holdings_api", "ltp_field": None}

        broker = _make_paytm_adapter("PML_S13_A")
        broker.get_holdings.return_value = [pos]

        with patch("broker.broker_manager.BrokerManager", return_value=_FakeBrokerManager(broker)):
            res = asyncio.run(main_mod.get_broker_holdings(_make_get_request("/api/v1/brokers/holdings")))

        self.assertEqual(res["status"], "OK")
        self.assertEqual(res["account_id"], "PAYTM:PML_S13_A")
        self.assertEqual(len(res["holdings"]), 1)
        h = res["holdings"][0]
        self.assertEqual(h["account_id"], "PAYTM:PML_S13_A")
        self.assertEqual(h["quantity"], 10)
        self.assertEqual(h["avg_price"], 2400.0)
        self.assertIsNone(h["current_price"])
        self.assertIsNone(h["ltp"])
        self.assertIsNone(h["unrealized_pnl"])
        self.assertIsNone(h["total_pnl"])
        self.assertFalse(h["price_available"])
        self.assertEqual(h["data_availability"], "PRICE_UNAVAILABLE")

    def test_05_positions_api_returns_account_identity_and_null_safe_pnl(self):
        p = _PaytmPosition(
            symbol="TCS",
            qty=5,
            avg_price=3800.0,
            ltp=3900.0,
            realized_pnl=None,
            unrealized_pnl=500.0,
        )
        p.account_id = "PAYTM:PML_S13_B"
        p.price_available = True
        p.data_availability = "PARTIAL"
        p.retrieved_at = "2026-12-11T09:10:00+00:00"
        p.broker_timestamp = "2026-12-11T09:09:59+05:30"
        p.provenance = {"source": "paytm_positions_api"}
        p.product = "I"
        p.exchange = "NSE"

        broker = _make_paytm_adapter("PML_S13_B")
        broker.get_positions.return_value = [p]

        with patch("broker.broker_manager.BrokerManager", return_value=_FakeBrokerManager(broker)):
            res = asyncio.run(main_mod.get_broker_positions(_make_get_request("/api/v1/brokers/positions")))

        self.assertEqual(res["status"], "OK")
        self.assertEqual(res["account_id"], "PAYTM:PML_S13_B")
        self.assertEqual(len(res["positions"]), 1)
        item = res["positions"][0]
        self.assertEqual(item["account_id"], "PAYTM:PML_S13_B")
        self.assertEqual(item["symbol"], "TCS")
        self.assertEqual(item["quantity"], 5)
        self.assertEqual(item["buy_price"], 3800.0)
        self.assertEqual(item["ltp"], 3900.0)
        self.assertIsNone(item["realized_pnl"])
        self.assertEqual(item["unrealized_pnl"], 500.0)
        self.assertIsNone(item["total_pnl"])
        self.assertEqual(item["broker_timestamp"], "2026-12-11T09:09:59+05:30")

    def test_09_angel_stub_never_exposes_100000_on_funds_holdings_positions(self):
        angel = AngelBroker()
        with patch("broker.broker_manager.BrokerManager", return_value=_FakeBrokerManager(angel)):
            f_res = asyncio.run(main_mod.get_broker_funds(_make_get_request("/api/v1/brokers/funds")))
            h_res = asyncio.run(main_mod.get_broker_holdings(_make_get_request("/api/v1/brokers/holdings")))
            p_res = asyncio.run(main_mod.get_broker_positions(_make_get_request("/api/v1/brokers/positions")))

        self.assertEqual(f_res["status"], "UNSUPPORTED")
        self.assertIsNone(f_res["available_cash"])
        self.assertIsNone(f_res["total_capital"])
        self.assertNotIn(100000.0, f_res.values())
        self.assertEqual(h_res["status"], "BROKER_UNSUPPORTED")
        self.assertEqual(h_res["holdings"], [])
        self.assertEqual(p_res["status"], "BROKER_UNSUPPORTED")
        self.assertEqual(p_res["positions"], [])

    def test_10_11_account_identity_mismatch_rejected_and_client_query_ignored(self):
        funds = Funds(available_margin=50000.0, used_margin=0.0, available_cash=50000.0, collateral=0.0)
        funds.account_id = "PAYTM:SPOOFED_OTHER"

        broker = _make_paytm_adapter("PML_S13_A")
        broker.get_funds.return_value = funds

        with patch("broker.broker_manager.BrokerManager", return_value=_FakeBrokerManager(broker)):
            res = asyncio.run(
                main_mod.get_broker_funds(
                    _make_get_request("/api/v1/brokers/funds", query_string=b"account_id=PAYTM:EVIL")
                )
            )
        self.assertEqual(res["status"], "ERROR")
        self.assertEqual(res["reason_code"], "ACCOUNT_IDENTITY_MISMATCH")
        self.assertFalse(res["available"])
        self.assertIsNone(res["account_id"])

    def test_12_auth_enforced_on_funds_holdings_positions(self):
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "secret_s13_key"

        for path, fn in (
            ("/api/v1/brokers/funds", main_mod.get_broker_funds),
            ("/api/v1/brokers/holdings", main_mod.get_broker_holdings),
            ("/api/v1/brokers/positions", main_mod.get_broker_positions),
        ):
            with self.subTest(path=path):
                with self.assertRaises(HTTPException) as ctx:
                    asyncio.run(fn(_make_get_request(path)))
                self.assertEqual(ctx.exception.status_code, 401)


if __name__ == "__main__":
    unittest.main()
