import asyncio
import os
import sqlite3
import tempfile
import unittest

from fastapi import HTTPException
from pydantic import ValidationError

from api.main import (
    PaperOrderReq,
    execute_paper_order,
    get_paper_positions,
)
from application.paper_trading_service import PaperTradingEngine


class TestStage14LPaperOrderExecution(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "paper_stage14l.db")
        self._orig_instance = PaperTradingEngine._instance
        PaperTradingEngine._instance = None
        self.pte = PaperTradingEngine.get_instance(db_path=self.db_path)

    def tearDown(self):
        PaperTradingEngine._instance = self._orig_instance
        self.tmpdir.cleanup()

    def test_01_qty_1_and_02_qty_gt_1_persist_in_sqlite_and_survive_reload(self):
        d1 = asyncio.run(
            execute_paper_order(
                PaperOrderReq(
                    symbol="INFY.NS",
                    direction="BUY",
                    quantity=1,
                    price=1800.0,
                    sl=1740.0,
                    target=1900.0,
                    client_order_id="cid-infy-1",
                )
            )
        )
        self.assertTrue(d1["success"])
        self.assertTrue(d1["is_paper_trading"])
        self.assertFalse(d1["broker_order_placed"])
        self.assertEqual(d1["qty"], 1)
        self.assertEqual(d1["sl"], 1740.0)
        self.assertEqual(d1["target"], 1900.0)
        pos_id_1 = d1["position_id"]
        self.assertTrue(pos_id_1)

        d2 = asyncio.run(
            execute_paper_order(
                PaperOrderReq(
                    symbol="TCS.NS",
                    direction="BUY",
                    quantity=12,
                    price=4000.0,
                    sl=3880.0,
                    target=4200.0,
                    client_order_id="cid-tcs-12",
                )
            )
        )
        self.assertEqual(d2["qty"], 12)
        pos_id_2 = d2["position_id"]

        # Verify SQLite persistence directly
        with sqlite3.connect(self.db_path) as conn:
            rows = conn.execute(
                "SELECT id, symbol, qty, entry_price, sl, target, status FROM positions ORDER BY symbol"
            ).fetchall()
        self.assertEqual(len(rows), 2)
        by_sym = {r[1]: r for r in rows}
        self.assertEqual(by_sym["INFY.NS"][0], pos_id_1)
        self.assertEqual(by_sym["INFY.NS"][2], 1)
        self.assertEqual(by_sym["TCS.NS"][0], pos_id_2)
        self.assertEqual(by_sym["TCS.NS"][2], 12)
        self.assertEqual(by_sym["TCS.NS"][4], 3880.0)
        self.assertEqual(by_sym["TCS.NS"][5], 4200.0)

        # Simulate backend restart / DB reconnect
        PaperTradingEngine._instance = None
        PaperTradingEngine.get_instance(db_path=self.db_path)

        pos_res = asyncio.run(get_paper_positions())
        open_positions = pos_res["open_positions"]
        self.assertEqual(len(open_positions), 2)
        tcs = [p for p in open_positions if p["symbol"] == "TCS.NS"][0]
        self.assertEqual(tcs["id"], pos_id_2)
        self.assertEqual(tcs["qty"], 12)

    def test_05_invalid_quantity_and_levels_rejected(self):
        with self.assertRaises(ValidationError):
            PaperOrderReq(symbol="SBIN.NS", direction="BUY", quantity=0, price=800.0)

        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(
                execute_paper_order(
                    PaperOrderReq(
                        symbol="SBIN.NS",
                        direction="BUY",
                        quantity=5,
                        price=800.0,
                        sl=810.0,
                        target=850.0,
                    )
                )
            )
        self.assertEqual(ctx.exception.status_code, 400)

    def test_06_insufficient_capital_rejected_without_partial_db_write(self):
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(
                execute_paper_order(
                    PaperOrderReq(
                        symbol="MRF.NS",
                        direction="BUY",
                        quantity=100,
                        price=120000.0,
                        sl=115000.0,
                        target=125000.0,
                    )
                )
            )
        self.assertEqual(ctx.exception.status_code, 400)
        with sqlite3.connect(self.db_path) as conn:
            cnt = conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
        self.assertEqual(cnt, 0)

    def test_08_duplicate_client_order_id_rejected(self):
        req = PaperOrderReq(
            symbol="RELIANCE.NS",
            direction="BUY",
            quantity=3,
            price=2900.0,
            sl=2820.0,
            target=3050.0,
            client_order_id="dup-check-1",
        )
        res1 = asyncio.run(execute_paper_order(req))
        self.assertTrue(res1["success"])
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(execute_paper_order(req))
        self.assertEqual(ctx.exception.status_code, 409)


if __name__ == "__main__":
    unittest.main()
