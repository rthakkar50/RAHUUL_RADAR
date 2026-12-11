"""
Priority 3 Stage 02: Isolated API unit tests for OrderExecutionReq stop_loss
validation and forwarding in POST /api/v1/orders/execute.
"""

import asyncio
import json
import math
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from pydantic import ValidationError
from starlette.requests import Request

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from api.main import OrderExecutionReq, execute_order


def _make_request(
    headers=None,
    raw_body: bytes = b"",
    path: str = "/api/v1/orders/execute",
) -> Request:
    header_list = [(b"content-type", b"application/json")]
    if headers:
        for k, v in headers.items():
            header_list.append((k.lower().encode("latin1"), v.encode("latin1")))

    async def receive():
        return {"type": "http.request", "body": raw_body}

    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "headers": header_list,
        "query_string": b"",
    }
    return Request(scope, receive)


def _json_request(payload: dict, headers=None) -> Request:
    return _make_request(headers=headers, raw_body=json.dumps(payload).encode("utf-8"))


class TestOrderExecutionStopLossAPI(unittest.TestCase):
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

    def _base_buy_payload(self):
        return {
            "symbol": "RELIANCE",
            "action": "BUY",
            "quantity": 10,
            "order_type": "LIMIT",
            "price": 2500.0,
            "trigger_price": 0.0,
            "product": "I",
            "stop_loss": 2450.5,
            "confirmed": True,
        }

    def _base_sell_payload(self):
        return {
            "symbol": "RELIANCE",
            "action": "SELL",
            "quantity": 10,
            "order_type": "MARKET",
            "price": 0.0,
            "trigger_price": 0.0,
            "product": "I",
            "confirmed": True,
        }

    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_buy_forwards_exact_stop_loss(self, mock_engine_cls):
        mock_engine = MagicMock()
        mock_engine.execute_live_order.return_value = {
            "order_id": "ORD_SL_001",
            "status": "SUBMITTED",
        }
        mock_engine_cls.return_value = mock_engine

        payload = self._base_buy_payload()
        res = asyncio.run(execute_order(_json_request(payload)))

        self.assertEqual(res["order_id"], "ORD_SL_001")
        mock_engine.execute_live_order.assert_called_once()
        kwargs = mock_engine.execute_live_order.call_args.kwargs
        self.assertEqual(kwargs["stop_loss"], 2450.5)
        self.assertEqual(kwargs["symbol"], "RELIANCE")
        self.assertEqual(kwargs["action"], "BUY")

    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_buy_rejects_missing_zero_negative_bool_stop_loss(self, mock_engine_cls):
        mock_engine = MagicMock()
        mock_engine_cls.return_value = mock_engine

        invalid_variants = [
            ("missing", lambda p: p.pop("stop_loss", None)),
            ("none", lambda p: p.__setitem__("stop_loss", None)),
            ("zero", lambda p: p.__setitem__("stop_loss", 0.0)),
            ("zero_int", lambda p: p.__setitem__("stop_loss", 0)),
            ("negative", lambda p: p.__setitem__("stop_loss", -10.0)),
            ("bool_true", lambda p: p.__setitem__("stop_loss", True)),
            ("bool_false", lambda p: p.__setitem__("stop_loss", False)),
        ]

        for label, mutator in invalid_variants:
            with self.subTest(case=label):
                payload = self._base_buy_payload()
                mutator(payload)
                with self.assertRaises(HTTPException) as ctx:
                    asyncio.run(execute_order(_json_request(payload)))
                self.assertEqual(ctx.exception.status_code, 400)
                mock_engine.execute_live_order.assert_not_called()

    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_buy_rejects_nan_and_infinite_stop_loss(self, mock_engine_cls):
        mock_engine = MagicMock()
        mock_engine_cls.return_value = mock_engine

        for raw_token in ("NaN", "Infinity", "-Infinity", '"nan"', '"inf"', '"-inf"'):
            with self.subTest(raw_token=raw_token):
                raw_json = (
                    '{"symbol":"RELIANCE","action":"BUY","quantity":10,'
                    '"order_type":"MARKET","price":0.0,"trigger_price":0.0,'
                    f'"product":"I","stop_loss":{raw_token},"confirmed":true}}'
                ).encode("utf-8")
                with self.assertRaises(HTTPException) as ctx:
                    asyncio.run(execute_order(_make_request(raw_body=raw_json)))
                self.assertEqual(ctx.exception.status_code, 400)
                mock_engine.execute_live_order.assert_not_called()

        for bad_float in (math.nan, math.inf, -math.inf):
            with self.subTest(bad_float=bad_float):
                with self.assertRaises(ValidationError):
                    OrderExecutionReq(
                        symbol="RELIANCE",
                        action="BUY",
                        quantity=10,
                        stop_loss=bad_float,
                    )

    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_sell_exit_preserves_omitted_or_zero_stop_loss(self, mock_engine_cls):
        mock_engine = MagicMock()
        mock_engine.execute_live_order.return_value = {
            "order_id": "ORD_EXIT_001",
            "status": "SUBMITTED",
        }
        mock_engine_cls.return_value = mock_engine

        # Omitted stop_loss on SELL exit -> normalized to 0.0
        payload_omitted = self._base_sell_payload()
        res1 = asyncio.run(execute_order(_json_request(payload_omitted)))
        self.assertEqual(res1["order_id"], "ORD_EXIT_001")
        self.assertEqual(mock_engine.execute_live_order.call_args.kwargs["stop_loss"], 0.0)

        # Explicit 0.0 on SELL exit -> forwarded as 0.0
        mock_engine.execute_live_order.reset_mock()
        payload_zero = self._base_sell_payload()
        payload_zero["stop_loss"] = 0.0
        res2 = asyncio.run(execute_order(_json_request(payload_zero)))
        self.assertEqual(res2["order_id"], "ORD_EXIT_001")
        self.assertEqual(mock_engine.execute_live_order.call_args.kwargs["stop_loss"], 0.0)

        # Positive stop_loss on SELL -> forwarded exactly
        mock_engine.execute_live_order.reset_mock()
        payload_pos = self._base_sell_payload()
        payload_pos["stop_loss"] = 2550.25
        res3 = asyncio.run(execute_order(_json_request(payload_pos)))
        self.assertEqual(res3["order_id"], "ORD_EXIT_001")
        self.assertEqual(mock_engine.execute_live_order.call_args.kwargs["stop_loss"], 2550.25)

    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_sell_rejects_negative_nan_inf_bool_stop_loss(self, mock_engine_cls):
        mock_engine = MagicMock()
        mock_engine_cls.return_value = mock_engine

        for bad_val in (-1.0, True, False):
            with self.subTest(bad_val=bad_val):
                payload = self._base_sell_payload()
                payload["stop_loss"] = bad_val
                with self.assertRaises(HTTPException) as ctx:
                    asyncio.run(execute_order(_json_request(payload)))
                self.assertEqual(ctx.exception.status_code, 400)
                mock_engine.execute_live_order.assert_not_called()

        for raw_token in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(raw_token=raw_token):
                raw_json = (
                    '{"symbol":"RELIANCE","action":"SELL","quantity":10,'
                    '"order_type":"MARKET","price":0.0,"trigger_price":0.0,'
                    f'"product":"I","stop_loss":{raw_token},"confirmed":true}}'
                ).encode("utf-8")
                with self.assertRaises(HTTPException) as ctx:
                    asyncio.run(execute_order(_make_request(raw_body=raw_json)))
                self.assertEqual(ctx.exception.status_code, 400)
                mock_engine.execute_live_order.assert_not_called()

    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_auth_runs_before_stop_loss_body_validation(self, mock_engine_cls):
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "secret_stage02_key"

        payload = self._base_buy_payload()
        payload.pop("stop_loss")  # Invalid body, but unauthenticated request must fail 401 first
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(execute_order(_json_request(payload, headers={})))
        self.assertEqual(ctx.exception.status_code, 401)
        mock_engine_cls.assert_not_called()


if __name__ == "__main__":
    unittest.main()
