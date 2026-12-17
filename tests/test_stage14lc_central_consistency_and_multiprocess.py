import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from fastapi import HTTPException

from api.main import (
    PaperCloseReq,
    PaperModifyLevelsReq,
    PaperOrderReq,
    close_paper_position,
    execute_paper_order,
    get_paper_positions,
    get_portfolio,
    modify_paper_position_levels,
)
from application.paper_trading_service import PaperTradingEngine


WORKER_CODE = """
import asyncio, json, os, sys
from fastapi import HTTPException
sys.path.insert(0, sys.argv[1])
from application.paper_trading_service import PaperTradingEngine
from api.main import PaperOrderReq, execute_paper_order

db_path = sys.argv[2]
cid = sys.argv[3]
symbol = sys.argv[4]
qty = int(sys.argv[5])
price = float(sys.argv[6])

PaperTradingEngine._instance = None
PaperTradingEngine.get_instance(db_path=db_path)

req = PaperOrderReq(
    symbol=symbol,
    direction="BUY",
    quantity=qty,
    price=price,
    sl=round(price * 0.96, 2),
    target=round(price * 1.06, 2),
    client_order_id=cid,
)
try:
    res = asyncio.run(execute_paper_order(req))
    print(json.dumps({"status": 200, "position_id": res["position_id"]}))
except HTTPException as exc:
    print(json.dumps({"status": exc.status_code, "detail": exc.detail}))
"""


class TestStage14LCCentralConsistencyAndMultiprocess(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "paper_stage14lc.db")
        self._orig_instance = PaperTradingEngine._instance
        PaperTradingEngine._instance = None
        self.pte = PaperTradingEngine.get_instance(db_path=self.db_path)

    def tearDown(self):
        PaperTradingEngine._instance = self._orig_instance
        self.tmpdir.cleanup()

    def test_phase2_3_4_central_consistency_actions_and_restart_persistence(self):
        res = asyncio.run(
            execute_paper_order(
                PaperOrderReq(
                    symbol="BIOCON.NS",
                    direction="BUY",
                    quantity=10,
                    price=430.0,
                    sl=360.0,
                    target=570.0,
                    client_order_id="stage14lc-central-1",
                )
            )
        )
        pos_id = res["position_id"]

        # Phase 2: Both endpoints return the exact same persisted position
        pt = asyncio.run(get_paper_positions())["open_positions"]
        pf = asyncio.run(get_portfolio())["open_positions"]
        self.assertEqual(len(pt), 1)
        self.assertEqual(len(pf), 1)
        for field in ("id", "symbol", "direction", "qty", "entry_price", "cmp", "sl", "target", "status"):
            self.assertEqual(pt[0][field], pf[0][field], f"Mismatch on {field}")

        # Phase 3: Modify SL, Modify Target, Partial Exit, Full Exit
        asyncio.run(modify_paper_position_levels(pos_id, PaperModifyLevelsReq(sl=375.0)))
        asyncio.run(modify_paper_position_levels(pos_id, PaperModifyLevelsReq(target=590.0)))
        pt_mod = asyncio.run(get_paper_positions())["open_positions"][0]
        pf_mod = asyncio.run(get_portfolio())["open_positions"][0]
        self.assertEqual(pt_mod["sl"], 375.0)
        self.assertEqual(pf_mod["sl"], 375.0)
        self.assertEqual(pt_mod["target"], 590.0)
        self.assertEqual(pf_mod["target"], 590.0)

        # Partial exit 4 of 10
        asyncio.run(close_paper_position(pos_id, PaperCloseReq(exit_price=450.0, reason="Partial", close_qty=4)))
        pt_part = asyncio.run(get_paper_positions())["open_positions"][0]
        pf_part = asyncio.run(get_portfolio())["open_positions"][0]
        self.assertEqual(pt_part["qty"], 6)
        self.assertEqual(pf_part["qty"], 6)

        # Phase 4: Restart persistence before full exit
        PaperTradingEngine._instance = None
        PaperTradingEngine.get_instance(db_path=self.db_path)
        pt_reload = asyncio.run(get_paper_positions())["open_positions"][0]
        pf_reload = asyncio.run(get_portfolio())["open_positions"][0]
        self.assertEqual(pt_reload["id"], pos_id)
        self.assertEqual(pf_reload["id"], pos_id)
        self.assertEqual(pt_reload["qty"], 6)
        self.assertEqual(pf_reload["qty"], 6)
        self.assertEqual(pt_reload["sl"], 375.0)
        self.assertEqual(pf_reload["target"], 590.0)

        # Full exit remaining 6
        asyncio.run(close_paper_position(pos_id, PaperCloseReq(exit_price=460.0, reason="Full Exit")))
        pt_after = asyncio.run(get_paper_positions())
        pf_after = asyncio.run(get_portfolio())
        self.assertEqual(len(pt_after["open_positions"]), 0)
        self.assertEqual(len(pf_after["open_positions"]), 0)
        self.assertEqual(len(pt_after["closed_positions"]), 1)
        self.assertEqual(len(pf_after["closed_positions"]), 1)

    def test_phase5_cross_process_durable_idempotency(self):
        repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        py = sys.executable

        # Spawn two independent worker processes concurrently with identical client_order_id
        p1 = subprocess.Popen(
            [py, "-c", WORKER_CODE, repo_root, self.db_path, "mp-cid-1", "INFY.NS", "3", "1800.0"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        p2 = subprocess.Popen(
            [py, "-c", WORKER_CODE, repo_root, self.db_path, "mp-cid-1", "INFY.NS", "3", "1800.0"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        out1, err1 = p1.communicate(timeout=20)
        out2, err2 = p2.communicate(timeout=20)
        self.assertEqual(p1.returncode, 0, err1)
        self.assertEqual(p2.returncode, 0, err2)

        r1 = json.loads(out1.strip().splitlines()[-1])
        r2 = json.loads(out2.strip().splitlines()[-1])
        statuses = sorted([r1["status"], r2["status"]])
        self.assertEqual(statuses, [200, 409])

        # Different payload from another independent process with same client_order_id -> 409
        p3 = subprocess.Popen(
            [py, "-c", WORKER_CODE, repo_root, self.db_path, "mp-cid-1", "TCS.NS", "5", "4000.0"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        out3, err3 = p3.communicate(timeout=20)
        self.assertEqual(p3.returncode, 0, err3)
        r3 = json.loads(out3.strip().splitlines()[-1])
        self.assertEqual(r3["status"], 409)

        with sqlite3.connect(self.db_path) as conn:
            pos_count = conn.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
            idem_count = conn.execute("SELECT COUNT(*) FROM paper_order_idempotency").fetchone()[0]
        self.assertEqual(pos_count, 1)
        self.assertEqual(idem_count, 1)


if __name__ == "__main__":
    unittest.main()
