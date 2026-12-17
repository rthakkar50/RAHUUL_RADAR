import asyncio
import concurrent.futures
import os
import sqlite3
import tempfile
import unittest

from fastapi import HTTPException
from pydantic import ValidationError

from api.main import (
    PaperCloseReq,
    PaperOrderReq,
    close_paper_position,
    execute_paper_order,
)
from application.paper_trading_service import PaperTradingEngine


class TestStage14LBDurableIdempotency(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "paper_stage14lb.db")
        self._orig_instance = PaperTradingEngine._instance
        PaperTradingEngine._instance = None
        self.pte = PaperTradingEngine.get_instance(db_path=self.db_path)

    def tearDown(self):
        PaperTradingEngine._instance = self._orig_instance
        self.tmpdir.cleanup()

    def test_a_same_process_and_b_backend_restart_and_d_different_payload(self):
        req = PaperOrderReq(
            symbol="INFY.NS",
            direction="BUY",
            quantity=4,
            price=1850.0,
            sl=1790.0,
            target=1950.0,
            client_order_id="durable-cid-1",
        )
        res = asyncio.run(execute_paper_order(req))
        self.assertTrue(res["success"])
        self.assertTrue(res["is_paper_trading"])
        self.assertFalse(res["broker_order_placed"])

        # A. Same-process duplicate
        with self.assertRaises(HTTPException) as ctx_dup:
            asyncio.run(execute_paper_order(req))
        self.assertEqual(ctx_dup.exception.status_code, 409)

        # B. Backend restart (reinitialize singleton from same SQLite DB)
        PaperTradingEngine._instance = None
        self.pte = PaperTradingEngine.get_instance(db_path=self.db_path)

        with self.assertRaises(HTTPException) as ctx_restart:
            asyncio.run(execute_paper_order(req))
        self.assertEqual(ctx_restart.exception.status_code, 409)

        # D. Same ID, different payload (symbol, qty, price)
        diff_req = PaperOrderReq(
            symbol="TCS.NS",
            direction="BUY",
            quantity=10,
            price=4000.0,
            sl=3900.0,
            target=4200.0,
            client_order_id="durable-cid-1",
        )
        with self.assertRaises(HTTPException) as ctx_diff:
            asyncio.run(execute_paper_order(diff_req))
        self.assertEqual(ctx_diff.exception.status_code, 409)

        with sqlite3.connect(self.db_path) as conn:
            pos_count = conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
            idem_count = conn.execute("SELECT COUNT(*) FROM paper_order_idempotency").fetchone()[0]
        self.assertEqual(pos_count, 1)
        self.assertEqual(idem_count, 1)

    def test_c_concurrent_duplicate_submissions(self):
        req = PaperOrderReq(
            symbol="HDFCBANK.NS",
            direction="BUY",
            quantity=5,
            price=1600.0,
            sl=1550.0,
            target=1700.0,
            client_order_id="concurrent-cid-1",
        )

        def submit():
            try:
                res = asyncio.run(execute_paper_order(req))
                return ("200", res["position_id"])
            except HTTPException as exc:
                return (str(exc.status_code), exc.detail)

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(submit)
            f2 = pool.submit(submit)
            results = sorted([f1.result()[0], f2.result()[0]])

        self.assertEqual(results, ["200", "409"])
        with sqlite3.connect(self.db_path) as conn:
            pos_count = conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
        self.assertEqual(pos_count, 1)

    def test_e_failed_execution_and_rollback_leave_no_orphans(self):
        # 1. Insufficient capital
        with self.assertRaises(HTTPException) as ctx_cap:
            asyncio.run(
                execute_paper_order(
                    PaperOrderReq(
                        symbol="MRF.NS",
                        direction="BUY",
                        quantity=100,
                        price=120000.0,
                        sl=115000.0,
                        target=125000.0,
                        client_order_id="fail-cap-1",
                    )
                )
            )
        self.assertEqual(ctx_cap.exception.status_code, 400)

        # 2. Invalid quantity
        with self.assertRaises(ValidationError):
            PaperOrderReq(
                symbol="SBIN.NS",
                direction="BUY",
                quantity=0,
                price=800.0,
                client_order_id="fail-qty-1",
            )

        # 3. Invalid SL
        with self.assertRaises(HTTPException) as ctx_sl:
            asyncio.run(
                execute_paper_order(
                    PaperOrderReq(
                        symbol="SBIN.NS",
                        direction="BUY",
                        quantity=2,
                        price=800.0,
                        sl=820.0,
                        target=850.0,
                        client_order_id="fail-sl-1",
                    )
                )
            )
        self.assertEqual(ctx_sl.exception.status_code, 400)

        # 4. Simulated persistence failure mid-transaction (trigger blocks positions insert)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """CREATE TRIGGER fail_pos_insert BEFORE INSERT ON positions
                   BEGIN SELECT RAISE(ABORT, 'simulated_db_failure'); END;"""
            )
            conn.commit()

        with self.assertRaises(HTTPException) as ctx_db:
            asyncio.run(
                execute_paper_order(
                    PaperOrderReq(
                        symbol="SBIN.NS",
                        direction="BUY",
                        quantity=2,
                        price=800.0,
                        sl=780.0,
                        target=840.0,
                        client_order_id="fail-db-1",
                    )
                )
            )
        self.assertEqual(ctx_db.exception.status_code, 500)

        with sqlite3.connect(self.db_path) as conn:
            pos_count = conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
            idem_count = conn.execute("SELECT COUNT(*) FROM paper_order_idempotency").fetchone()[0]
        self.assertEqual(pos_count, 0)
        self.assertEqual(idem_count, 0)
        self.assertEqual(len(self.pte.engine.open_positions), 0)

    def test_f_closed_position_does_not_allow_reusing_client_order_id(self):
        req = PaperOrderReq(
            symbol="ICICIBANK.NS",
            direction="BUY",
            quantity=4,
            price=1200.0,
            sl=1160.0,
            target=1280.0,
            client_order_id="closed-cid-1",
        )
        res = asyncio.run(execute_paper_order(req))
        pos_id = res["position_id"]

        close_res = asyncio.run(
            close_paper_position(
                pos_id,
                PaperCloseReq(exit_price=1250.0, reason="Target Hit"),
            )
        )
        self.assertTrue(close_res["success"])

        with self.assertRaises(HTTPException) as ctx_reuse:
            asyncio.run(execute_paper_order(req))
        self.assertEqual(ctx_reuse.exception.status_code, 409)

    def test_g_backward_compatibility_without_client_order_id(self):
        req = PaperOrderReq(
            symbol="WIPRO.NS",
            direction="BUY",
            quantity=5,
            price=500.0,
            sl=485.0,
            target=530.0,
        )
        r1 = asyncio.run(execute_paper_order(req))
        r2 = asyncio.run(execute_paper_order(req))
        self.assertTrue(r1["success"])
        self.assertTrue(r2["success"])
        self.assertNotEqual(r1["position_id"], r2["position_id"])


if __name__ == "__main__":
    unittest.main()
