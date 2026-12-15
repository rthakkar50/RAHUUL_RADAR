import asyncio
import os
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from api.main import (
    PaperCloseReq,
    PaperModifyLevelsReq,
    close_paper_position,
    modify_paper_position_levels,
)
from application.paper_trading_service import PaperTradingEngine


class TestStage11BPaperActions(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "paper_trading.db")
        PaperTradingEngine._instance = None
        self.pte = PaperTradingEngine.get_instance(db_path=self.db_path)

        # Seed a position directly into SQLite (simulating Portfolio DB row not yet in memory)
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()
        c.execute(
            """INSERT INTO positions VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "PAPER-DB-1",
                "TCS.NS",
                "Market",
                "BUY",
                10,
                4000.0,
                4100.0,
                4300.0,
                4200.0,
                4300.0,
                4400.0,
                3900.0,
                0.0,
                None,
                "OPEN",
                "2026-12-13 10:00:00",
                None,
                None,
                1000.0,
                0.0,
                1000.0,
            ),
        )
        conn.commit()
        conn.close()

    def tearDown(self):
        PaperTradingEngine._instance = None
        self.tmpdir.cleanup()

    def test_01_db_path_is_absolute_and_syncs_portfolio_row(self):
        self.assertTrue(os.path.isabs(self.pte.db_path))
        self.assertNotIn("PAPER-DB-1", self.pte.engine.open_positions)

        with patch("api.main._validate_trading_token", return_value=True), \
             patch("application.paper_trading_service.PaperTradingEngine.get_instance", return_value=self.pte):
            body = asyncio.run(
                modify_paper_position_levels(
                    "PAPER-DB-1",
                    PaperModifyLevelsReq(sl=3950.0, target=4350.0),
                    request=None,
                )
            )
        self.assertTrue(body["success"])
        self.assertTrue(body["is_paper_trading"])
        self.assertFalse(body["broker_order_placed"])
        self.assertEqual(body["sl"], 3950.0)
        self.assertEqual(body["target"], 4350.0)

        conn = sqlite3.connect(self.db_path)
        row = conn.execute(
            "SELECT sl, target FROM positions WHERE id='PAPER-DB-1'"
        ).fetchone()
        conn.close()
        self.assertEqual(row, (3950.0, 4350.0))

    def test_02_partial_exit_and_full_exit_persist_consistently(self):
        with patch("api.main._validate_trading_token", return_value=True), \
             patch("application.paper_trading_service.PaperTradingEngine.get_instance", return_value=self.pte):
            p_body = asyncio.run(
                close_paper_position(
                    "PAPER-DB-1",
                    PaperCloseReq(exit_price=4120.0, reason="Partial", close_qty=4),
                    request=None,
                )
            )
            self.assertTrue(p_body["is_partial"])
            self.assertEqual(p_body["closed_qty"], 4)
            self.assertEqual(p_body["remaining_qty"], 6)
            self.assertEqual(p_body["status"], "OPEN")
            self.assertFalse(p_body["broker_order_placed"])

            conn = sqlite3.connect(self.db_path)
            row = conn.execute(
                "SELECT qty, status FROM positions WHERE id='PAPER-DB-1'"
            ).fetchone()
            conn.close()
            self.assertEqual(row, (6, "OPEN"))

            f_body = asyncio.run(
                close_paper_position(
                    "PAPER-DB-1",
                    PaperCloseReq(exit_price=4150.0, reason="Full Exit"),
                    request=None,
                )
            )
            self.assertFalse(f_body["is_partial"])
            self.assertEqual(f_body["closed_qty"], 6)
            self.assertEqual(f_body["remaining_qty"], 0)
            self.assertEqual(f_body["status"], "CLOSED")
            self.assertNotIn("PAPER-DB-1", self.pte.engine.open_positions)

    def test_03_missing_position_returns_404_not_500(self):
        with patch("api.main._validate_trading_token", return_value=True), \
             patch("application.paper_trading_service.PaperTradingEngine.get_instance", return_value=self.pte):
            with self.assertRaises(HTTPException) as cm_close:
                asyncio.run(
                    close_paper_position(
                        "NON-EXISTENT",
                        PaperCloseReq(exit_price=100.0),
                        request=None,
                    )
                )
            self.assertEqual(cm_close.exception.status_code, 404)

            with self.assertRaises(HTTPException) as cm_mod:
                asyncio.run(
                    modify_paper_position_levels(
                        "NON-EXISTENT",
                        PaperModifyLevelsReq(sl=95.0),
                        request=None,
                    )
                )
            self.assertEqual(cm_mod.exception.status_code, 404)

    def test_04_invalid_qty_and_invalid_levels_rejected(self):
        with patch("api.main._validate_trading_token", return_value=True), \
             patch("application.paper_trading_service.PaperTradingEngine.get_instance", return_value=self.pte):
            with self.assertRaises(HTTPException) as cm_qty:
                asyncio.run(
                    close_paper_position(
                        "PAPER-DB-1",
                        PaperCloseReq(exit_price=4100.0, close_qty=25),
                        request=None,
                    )
                )
            self.assertEqual(cm_qty.exception.status_code, 400)

            with self.assertRaises(HTTPException) as cm_sl:
                asyncio.run(
                    modify_paper_position_levels(
                        "PAPER-DB-1",
                        PaperModifyLevelsReq(sl=4200.0),
                        request=None,
                    )
                )
            self.assertEqual(cm_sl.exception.status_code, 400)

            with self.assertRaises(HTTPException) as cm_tgt:
                asyncio.run(
                    modify_paper_position_levels(
                        "PAPER-DB-1",
                        PaperModifyLevelsReq(target=4050.0),
                        request=None,
                    )
                )
            self.assertEqual(cm_tgt.exception.status_code, 400)
