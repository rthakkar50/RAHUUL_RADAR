"""
Priority 3 Stage 15: Isolated security and contract tests for Admin-only
account-wise Multi-Day Drawdown configuration, state, and audit APIs.
"""

import asyncio
import json
import logging
import os
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from fastapi import HTTPException
from starlette.requests import Request

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import api.main as main_mod
from core.live_risk_engine import DailyRiskTracker, LiveRiskEngine, PositionSizer, RiskConfig


def _make_request(method: str, path: str, *, headers=None, query_string: bytes = b"", raw_body: bytes = b"") -> Request:
    header_list = []
    if raw_body:
        header_list.append((b"content-type", b"application/json"))
    if headers:
        for k, v in headers.items():
            header_list.append((k.lower().encode("latin1"), v.encode("latin1")))

    async def receive():
        return {"type": "http.request", "body": raw_body}

    scope = {
        "type": "http",
        "method": method,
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


def _make_paytm_broker(client_id="PML_ADMIN_15", connected=True):
    b = MagicMock()
    type(b).__name__ = "PaytmBroker"
    b.is_connected = connected
    b.expected_client_id = client_id
    return b


class TestDrawdownAdminAPIStage15(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(prefix="rahuul_stage15_")
        self._orig_admin_tok = os.environ.get("RADAR_ADMIN_TOKEN")
        self._orig_admin_key = os.environ.get("ADMIN_API_KEY")
        self._orig_live = LiveRiskEngine._instance
        self._orig_tracker = DailyRiskTracker._instance

        os.environ["RADAR_ADMIN_TOKEN"] = "admin_secret_stage15"
        os.environ.pop("ADMIN_API_KEY", None)

        cfg_path = os.path.join(self._tmpdir.name, "config.json")
        with open(cfg_path, "w") as f:
            json.dump({"capital": 1000000.0}, f)

        eng = LiveRiskEngine.__new__(LiveRiskEngine)
        eng.config = RiskConfig(cfg_path)
        eng.tracker = DailyRiskTracker(db_path=os.path.join(self._tmpdir.name, "risk.db"))
        eng.sizer = PositionSizer(eng.config)
        eng.logger = logging.getLogger("TestStage15")
        LiveRiskEngine._instance = eng
        DailyRiskTracker._instance = eng.tracker
        self.tracker = eng.tracker

    def tearDown(self):
        LiveRiskEngine._instance = self._orig_live
        DailyRiskTracker._instance = self._orig_tracker
        if self._orig_admin_tok is None:
            os.environ.pop("RADAR_ADMIN_TOKEN", None)
        else:
            os.environ["RADAR_ADMIN_TOKEN"] = self._orig_admin_tok
        if self._orig_admin_key is None:
            os.environ.pop("ADMIN_API_KEY", None)
        else:
            os.environ["ADMIN_API_KEY"] = self._orig_admin_key
        self._tmpdir.cleanup()

    def _admin_headers(self):
        return {"X-Admin-Token": "admin_secret_stage15"}

    def test_01_02_admin_auth_enforced_and_invalid_token_rejected(self):
        broker = _make_paytm_broker("PML_A")
        with patch("broker.broker_manager.BrokerManager", return_value=_FakeBrokerManager(broker)):
            for path, fn, method in (
                ("/api/v1/risk/drawdown/config", main_mod.get_drawdown_config, "GET"),
                ("/api/v1/risk/drawdown/config", main_mod.update_drawdown_config, "PUT"),
                ("/api/v1/risk/drawdown/state", main_mod.get_drawdown_state, "GET"),
                ("/api/v1/risk/drawdown/audit", main_mod.get_drawdown_audit, "GET"),
            ):
                with self.subTest(path=path, method=method, case="missing"):
                    with self.assertRaises(HTTPException) as ctx:
                        asyncio.run(fn(_make_request(method, path)))
                    self.assertEqual(ctx.exception.status_code, 401)
                with self.subTest(path=path, method=method, case="invalid"):
                    with self.assertRaises(HTTPException) as ctx:
                        asyncio.run(fn(_make_request(method, path, headers={"X-Admin-Token": "wrong_tok"})))
                    self.assertEqual(ctx.exception.status_code, 401)

    def test_03_04_12_account_identity_resolved_server_side_and_spoofing_rejected(self):
        broker_a = _make_paytm_broker("PML_A")
        with patch("broker.broker_manager.BrokerManager", return_value=_FakeBrokerManager(broker_a)):
            # Spoofed query account_id rejected
            with self.assertRaises(HTTPException) as ctx_q:
                asyncio.run(
                    main_mod.get_drawdown_config(
                        _make_request("GET", "/api/v1/risk/drawdown/config", headers=self._admin_headers(), query_string=b"account_id=PAYTM:PML_B")
                    )
                )
            self.assertEqual(ctx_q.exception.status_code, 403)

            # Spoofed body account_id rejected
            body = json.dumps({"account_id": "PAYTM:PML_B", "enabled": True, "max_drawdown_pct": 8.0}).encode("utf-8")
            with self.assertRaises(HTTPException) as ctx_b:
                asyncio.run(
                    main_mod.update_drawdown_config(
                        _make_request("PUT", "/api/v1/risk/drawdown/config", headers=self._admin_headers(), raw_body=body)
                    )
                )
            self.assertEqual(ctx_b.exception.status_code, 403)

            # Valid GET returns UNCONFIGURED for PAYTM:PML_A with null percentage
            res = asyncio.run(
                main_mod.get_drawdown_config(_make_request("GET", "/api/v1/risk/drawdown/config", headers=self._admin_headers()))
            )
            self.assertEqual(res["account_id"], "PAYTM:PML_A")
            self.assertEqual(res["config_status"], "UNCONFIGURED")
            self.assertIsNone(res["max_drawdown_pct"])

    def test_05_06_07_08_09_config_validation_audit_and_preservation(self):
        broker_a = _make_paytm_broker("PML_A")
        with patch("broker.broker_manager.BrokerManager", return_value=_FakeBrokerManager(broker_a)):
            # Missing pct when enabled=True -> 400
            bad_missing = json.dumps({"enabled": True, "reason": "Enable without pct"}).encode("utf-8")
            with self.assertRaises(HTTPException) as ctx1:
                asyncio.run(
                    main_mod.update_drawdown_config(
                        _make_request("PUT", "/api/v1/risk/drawdown/config", headers=self._admin_headers(), raw_body=bad_missing)
                    )
                )
            self.assertEqual(ctx1.exception.status_code, 400)

            # Valid enabled config -> 200 OK
            good_en = json.dumps({"enabled": True, "max_drawdown_pct": 7.5, "reason": "Approved 7.5% limit"}).encode("utf-8")
            res_en = asyncio.run(
                main_mod.update_drawdown_config(
                    _make_request("PUT", "/api/v1/risk/drawdown/config", headers=self._admin_headers(), raw_body=good_en)
                )
            )
            self.assertEqual(res_en["status"], "OK")
            self.assertEqual(res_en["account_id"], "PAYTM:PML_A")
            self.assertTrue(res_en["enabled"])
            self.assertEqual(res_en["max_drawdown_pct"], 7.5)

            # Invalid percentages (0, negative, >100, NaN, Inf, bool) -> 400 & preserves 7.5%
            for raw_bad in (
                '{"enabled": true, "max_drawdown_pct": 0.0}',
                '{"enabled": true, "max_drawdown_pct": -5.0}',
                '{"enabled": true, "max_drawdown_pct": 105.0}',
                '{"enabled": true, "max_drawdown_pct": true}',
                '{"enabled": true, "max_drawdown_pct": NaN}',
                '{"enabled": true, "max_drawdown_pct": Infinity}',
            ):
                with self.subTest(raw_bad=raw_bad):
                    with self.assertRaises(HTTPException) as ctx_bad:
                        asyncio.run(
                            main_mod.update_drawdown_config(
                                _make_request("PUT", "/api/v1/risk/drawdown/config", headers=self._admin_headers(), raw_body=raw_bad.encode("utf-8"))
                            )
                        )
                    self.assertEqual(ctx_bad.exception.status_code, 400)

            cfg_preserved = asyncio.run(
                main_mod.get_drawdown_config(_make_request("GET", "/api/v1/risk/drawdown/config", headers=self._admin_headers()))
            )
            self.assertEqual(cfg_preserved["max_drawdown_pct"], 7.5)

            # Explicit disabled config
            good_dis = json.dumps({"enabled": False, "reason": "Temporarily disabled"}).encode("utf-8")
            res_dis = asyncio.run(
                main_mod.update_drawdown_config(
                    _make_request("PUT", "/api/v1/risk/drawdown/config", headers=self._admin_headers(), raw_body=good_dis)
                )
            )
            self.assertFalse(res_dis["enabled"])
            self.assertEqual(res_dis["config_status"], "DISABLED")
            self.assertIsNone(res_dis["max_drawdown_pct"])

            # Audit history recorded
            audit_res = asyncio.run(
                main_mod.get_drawdown_audit(_make_request("GET", "/api/v1/risk/drawdown/audit", headers=self._admin_headers()))
            )
            self.assertEqual(audit_res["account_id"], "PAYTM:PML_A")
            event_types = [r["event_type"] for r in audit_res["audit"]]
            self.assertIn("CONFIG_CREATED", event_types)
            self.assertIn("CONFIG_UPDATED", event_types)
            self.assertIn("PROTECTION_DISABLED", event_types)

    def test_10_13_state_serialization_and_unauthenticated_broker_rejected(self):
        broker_a = _make_paytm_broker("PML_A")
        with patch("broker.broker_manager.BrokerManager", return_value=_FakeBrokerManager(broker_a)):
            st = asyncio.run(
                main_mod.get_drawdown_state(_make_request("GET", "/api/v1/risk/drawdown/state", headers=self._admin_headers()))
            )
        self.assertEqual(st["account_id"], "PAYTM:PML_A")
        self.assertEqual(st["config_status"], "UNCONFIGURED")
        self.assertIsNone(st["high_water_mark"])
        self.assertIsNone(st["current_equity"])
        self.assertIsNone(st["current_drawdown_pct"])
        self.assertEqual(st["drawdown_status"], "UNINITIALIZED")

        # Disconnected Paytm broker -> 503
        unauth_broker = _make_paytm_broker("PML_A", connected=False)
        with patch("broker.broker_manager.BrokerManager", return_value=_FakeBrokerManager(unauth_broker)):
            with self.assertRaises(HTTPException) as ctx_503:
                asyncio.run(
                    main_mod.get_drawdown_state(_make_request("GET", "/api/v1/risk/drawdown/state", headers=self._admin_headers()))
                )
            self.assertEqual(ctx_503.exception.status_code, 503)

    def test_14_no_baseline_or_reset_endpoint_exposed(self):
        route_paths = {getattr(r, "path", "") for r in main_mod.app.routes}
        self.assertNotIn("/api/v1/risk/drawdown/baseline", route_paths)
        self.assertNotIn("/api/v1/risk/drawdown/reset", route_paths)
        self.assertNotIn("/api/v1/risk/drawdown/hwm", route_paths)


if __name__ == "__main__":
    unittest.main()
