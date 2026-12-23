import asyncio
import json
import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import api.main as api_main
from application.paper_trading_service import PaperTradingEngine


class _ASGIResponse:
    def __init__(self, status_code: int, body: bytes):
        self.status_code = status_code
        self.body = body

    def json(self):
        return json.loads(self.body.decode("utf-8"))


class _ASGIClient:
    def __init__(self, app):
        self.app = app

    def _request(self, method: str, path: str, json_body=None) -> _ASGIResponse:
        raw_body = b""
        headers = [(b"host", b"testserver")]
        if json_body is not None:
            raw_body = json.dumps(json_body).encode("utf-8")
            headers.append((b"content-type", b"application/json"))
            headers.append((b"content-length", str(len(raw_body)).encode("ascii")))

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }

        done = asyncio.Event()
        sent = False
        status_code = 500
        chunks = []

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": raw_body, "more_body": False}
            await done.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
            elif message["type"] == "http.response.body":
                chunks.append(message.get("body", b""))
                if not message.get("more_body", False):
                    done.set()

        async def _run():
            try:
                await self.app(scope, receive, send)
            finally:
                done.set()

        asyncio.run(_run())
        return _ASGIResponse(status_code=status_code, body=b"".join(chunks))

        asyncio.run(self.app(scope, receive, send))
        return _ASGIResponse(status_code, b"".join(chunks))

    def get(self, path: str) -> _ASGIResponse:
        return self._request("GET", path)

    def post(self, path: str, json=None) -> _ASGIResponse:
        return self._request("POST", path, json_body=json)


class TestStage11DPaperE2E(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "paper_trading_e2e.db")
        PaperTradingEngine._instance = None
        self.pte = PaperTradingEngine.get_instance(db_path=self.db_path)

        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()
        rows = [
            (
                "PAPER-E2E-BUY",
                "INFY.NS",
                "Market",
                "BUY",
                10,
                1500.0,
                1550.0,
                1650.0,
                1600.0,
                1650.0,
                1700.0,
                1450.0,
                0.0,
                None,
                "OPEN",
                "2026-12-13T10:00:00",
                None,
                None,
                500.0,
                0.0,
                500.0,
            ),
            (
                "PAPER-E2E-SELL",
                "HDFCBANK.NS",
                "Market",
                "SELL",
                8,
                1700.0,
                1680.0,
                1600.0,
                1640.0,
                1600.0,
                1560.0,
                1740.0,
                0.0,
                None,
                "OPEN",
                "2026-12-13T10:05:00",
                None,
                None,
                160.0,
                0.0,
                160.0,
            ),
        ]
        c.executemany(
            "INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
        conn.commit()
        conn.close()

        self.client = _ASGIClient(api_main.app)

    def tearDown(self):
        PaperTradingEngine._instance = None
        self.tmpdir.cleanup()

    def test_buy_full_lifecycle_modify_partial_full_exit_and_portfolio_sync(self):
        with patch.object(api_main, "_PORTFOLIO_DB", self.db_path), \
             patch("api.main._validate_trading_token", return_value=True), \
             patch("application.paper_trading_service.PaperTradingEngine.get_instance", return_value=self.pte):

            # 1. Initial portfolio reflects seeded open position
            p0 = self.client.get("/api/v1/portfolio")
            self.assertEqual(p0.status_code, 200)
            open_pos = {p["id"]: p for p in p0.json()["open_positions"]}
            self.assertIn("PAPER-E2E-BUY", open_pos)
            self.assertEqual(open_pos["PAPER-E2E-BUY"]["qty"], 10)
            self.assertEqual(open_pos["PAPER-E2E-BUY"]["sl"], 1450.0)
            self.assertEqual(open_pos["PAPER-E2E-BUY"]["target"], 1650.0)

            # 2. Invalid BUY SL / Target rejected with 400 and DB unchanged
            bad_sl = self.client.post(
                "/api/v1/paper-trading/positions/PAPER-E2E-BUY/modify-levels",
                json={"sl": 1560.0},
            )
            self.assertEqual(bad_sl.status_code, 400)
            bad_tgt = self.client.post(
                "/api/v1/paper-trading/positions/PAPER-E2E-BUY/modify-levels",
                json={"target": 1540.0},
            )
            self.assertEqual(bad_tgt.status_code, 400)

            # 3. Valid Modify SL & Target -> persisted in SQLite & reflected in /portfolio
            mod_sl = self.client.post(
                "/api/v1/paper-trading/positions/PAPER-E2E-BUY/modify-levels",
                json={"sl": 1490.0},
            )
            self.assertEqual(mod_sl.status_code, 200)
            mod_sl_json = mod_sl.json()
            self.assertTrue(mod_sl_json["success"])
            self.assertTrue(mod_sl_json["is_paper_trading"])
            self.assertFalse(mod_sl_json["broker_order_placed"])
            self.assertEqual(mod_sl_json["sl"], 1490.0)

            mod_tgt = self.client.post(
                "/api/v1/paper-trading/positions/PAPER-E2E-BUY/modify-levels",
                json={"target": 1680.0},
            )
            self.assertEqual(mod_tgt.status_code, 200)
            self.assertEqual(mod_tgt.json()["target"], 1680.0)

            p1 = self.client.get("/api/v1/portfolio").json()
            buy_p1 = next(p for p in p1["open_positions"] if p["id"] == "PAPER-E2E-BUY")
            self.assertEqual(buy_p1["sl"], 1490.0)
            self.assertEqual(buy_p1["target"], 1680.0)

            # 4. Partial Exit (close_qty=5) -> remaining_qty=5, status=OPEN
            part = self.client.post(
                "/api/v1/paper-trading/positions/PAPER-E2E-BUY/close",
                json={"exit_price": 1550.0, "reason": "PARTIAL_EXIT", "close_qty": 5},
            )
            self.assertEqual(part.status_code, 200)
            part_json = part.json()
            self.assertTrue(part_json["success"])
            self.assertTrue(part_json["is_partial"])
            self.assertEqual(part_json["closed_qty"], 5)
            self.assertEqual(part_json["remaining_qty"], 5)
            self.assertEqual(part_json["status"], "OPEN")

            p2 = self.client.get("/api/v1/portfolio").json()
            buy_p2 = next(p for p in p2["open_positions"] if p["id"] == "PAPER-E2E-BUY")
            self.assertEqual(buy_p2["qty"], 5)

            # 5. Over-quantity close_qty rejected with 400; non-positive rejected with 422
            over_qty = self.client.post(
                "/api/v1/paper-trading/positions/PAPER-E2E-BUY/close",
                json={"exit_price": 1550.0, "reason": "PARTIAL_EXIT", "close_qty": 9},
            )
            self.assertEqual(over_qty.status_code, 400)
            bad_price = self.client.post(
                "/api/v1/paper-trading/positions/PAPER-E2E-BUY/close",
                json={"exit_price": 0.0, "reason": "MANUAL_EXIT"},
            )
            self.assertEqual(bad_price.status_code, 422)

            # 6. Full Exit -> remaining_qty=0, status=CLOSED, moved to closed_positions
            full = self.client.post(
                "/api/v1/paper-trading/positions/PAPER-E2E-BUY/close",
                json={"exit_price": 1550.0, "reason": "MANUAL_EXIT"},
            )
            self.assertEqual(full.status_code, 200)
            full_json = full.json()
            self.assertTrue(full_json["success"])
            self.assertFalse(full_json["is_partial"])
            self.assertEqual(full_json["closed_qty"], 5)
            self.assertEqual(full_json["remaining_qty"], 0)
            self.assertEqual(full_json["status"], "CLOSED")

            p3 = self.client.get("/api/v1/portfolio").json()
            self.assertFalse(any(p["id"] == "PAPER-E2E-BUY" for p in p3["open_positions"]))
            self.assertTrue(any(p["id"] == "PAPER-E2E-BUY" for p in p3["closed_positions"]))

            # 7. Already-closed / missing position returns 404
            missing_close = self.client.post(
                "/api/v1/paper-trading/positions/PAPER-E2E-BUY/close",
                json={"exit_price": 1550.0, "reason": "MANUAL_EXIT"},
            )
            self.assertEqual(missing_close.status_code, 404)
            missing_mod = self.client.post(
                "/api/v1/paper-trading/positions/PAPER-E2E-BUY/modify-levels",
                json={"sl": 1490.0},
            )
            self.assertEqual(missing_mod.status_code, 404)

    def test_sell_validation_and_persistence(self):
        with patch.object(api_main, "_PORTFOLIO_DB", self.db_path), \
             patch("api.main._validate_trading_token", return_value=True), \
             patch("application.paper_trading_service.PaperTradingEngine.get_instance", return_value=self.pte):

            # SELL: SL must be > CMP (1680), Target must be < CMP (1680)
            bad_sell_sl = self.client.post(
                "/api/v1/paper-trading/positions/PAPER-E2E-SELL/modify-levels",
                json={"sl": 1670.0},
            )
            self.assertEqual(bad_sell_sl.status_code, 400)

            bad_sell_tgt = self.client.post(
                "/api/v1/paper-trading/positions/PAPER-E2E-SELL/modify-levels",
                json={"target": 1690.0},
            )
            self.assertEqual(bad_sell_tgt.status_code, 400)

            good_sell = self.client.post(
                "/api/v1/paper-trading/positions/PAPER-E2E-SELL/modify-levels",
                json={"sl": 1720.0, "target": 1610.0},
            )
            self.assertEqual(good_sell.status_code, 200)
            self.assertEqual(good_sell.json()["sl"], 1720.0)
            self.assertEqual(good_sell.json()["target"], 1610.0)

            p = self.client.get("/api/v1/portfolio").json()
            sell_p = next(x for x in p["open_positions"] if x["id"] == "PAPER-E2E-SELL")
            self.assertEqual(sell_p["sl"], 1720.0)
            self.assertEqual(sell_p["target"], 1610.0)


if __name__ == "__main__":
    unittest.main()
