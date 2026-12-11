"""
Priority 3 Stage 14: Isolated unit, concurrency, and persistence tests for
account-wise Multi-Day Drawdown Core in LiveRiskEngine and DailyRiskTracker.
Uses temporary SQLite databases and synthetic equity snapshots only.
"""

import json
import logging
import math
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from core.live_risk_engine import (
    DailyRiskTracker,
    LiveRiskEngine,
    OrderRiskRequest,
    PositionSizer,
    RiskConfig,
    RiskDecision,
    VerifiedEquitySnapshot,
)


def _make_engine(tmp_dir: str) -> LiveRiskEngine:
    cfg_path = os.path.join(tmp_dir, "config.json")
    with open(cfg_path, "w") as f:
        json.dump(
            {
                "capital": 1000000.0,
                "risk_pct": 1.0,
                "daily_loss_limit": 5000.0,
                "daily_profit_target": 15000.0,
                "max_consecutive_losses": 3,
                "max_open_trades": 5,
                "max_orders_per_day": 20,
                "total_exposure_limit_pct": 80.0,
                "sector_exposure_limit_pct": 30.0,
                "intraday_margin_pct": 20.0,
                "delivery_margin_pct": 100.0,
                "max_position_size_pct": 10.0,
                "kill_switch_active": False,
                "auto_trading_enabled": True,
            },
            f,
        )
    eng = LiveRiskEngine.__new__(LiveRiskEngine)
    eng.config = RiskConfig(cfg_path)
    eng.tracker = DailyRiskTracker(db_path=os.path.join(tmp_dir, "risk.db"))
    eng.sizer = PositionSizer(eng.config)
    eng.logger = logging.getLogger("TestStage14Drawdown")
    eng._get_available_margin_checked = MagicMock(return_value=(500000.0, None))
    return eng


def _snap(account_id: str, equity: float, *, age_sec: float = 0.0, source: str = "SYNTHETIC_TEST_EQUITY", availability: str = "AVAILABLE", prov=None) -> VerifiedEquitySnapshot:
    ts = (datetime.now(timezone.utc) - timedelta(seconds=age_sec)).isoformat()
    return VerifiedEquitySnapshot(
        account_id=account_id,
        equity_value=equity,
        source=source,
        retrieved_at=ts,
        broker_timestamp=ts,
        provenance=prov if prov is not None else {"provider": "synthetic_test"},
        data_availability=availability,
        validation_status="VERIFIED",
        max_staleness_seconds=60.0,
    )


class TestMultiDayDrawdownStage14(unittest.TestCase):
    def setUp(self):
        self._tmpdir = tempfile.TemporaryDirectory(prefix="rahuul_stage14_")
        self._orig_live = LiveRiskEngine._instance
        self._orig_tracker = DailyRiskTracker._instance
        self.engine = _make_engine(self._tmpdir.name)
        self.tracker = self.engine.tracker
        self.acc_a = "PAYTM:CLIENT_A"
        self.acc_b = "PAYTM:CLIENT_B"

    def tearDown(self):
        LiveRiskEngine._instance = self._orig_live
        DailyRiskTracker._instance = self._orig_tracker
        self._tmpdir.cleanup()

    def test_01_02_03_04_unconfigured_blocks_and_accounts_independent(self):
        # 3 & 4: No default threshold; missing config blocks new entry
        res_unconf = self.engine.validate_order(
            OrderRiskRequest(symbol="RELIANCE", action="BUY", quantity=5, price=2500.0, stop_loss=2450.0, account_id=self.acc_a)
        )
        self.assertEqual(res_unconf.decision, RiskDecision.REJECTED)
        self.assertTrue(any("DRAWDOWN_NOT_CONFIGURED" in r for r in res_unconf.reasons))

        # 1 & 2: Configure different percentages for Account A (5%) and Account B (12%)
        self.tracker.configure_account_drawdown(self.acc_a, enabled=True, max_drawdown_pct=5.0, updated_by="ADMIN", reason="Account A limit")
        self.tracker.configure_account_drawdown(self.acc_b, enabled=True, max_drawdown_pct=12.0, updated_by="ADMIN", reason="Account B limit")

        self.tracker.initialize_account_drawdown_baseline(self.acc_a, 100000.0, authorized_by="ADMIN", reason="Initial A")
        self.tracker.initialize_account_drawdown_baseline(self.acc_b, 200000.0, authorized_by="ADMIN", reason="Initial B")

        # Account A drops 6% (breaches 5%); Account B drops 6% (within 12%)
        self.tracker.record_verified_equity_snapshot(_snap(self.acc_a, 94000.0))
        self.tracker.record_verified_equity_snapshot(_snap(self.acc_b, 188000.0))

        res_a = self.engine.validate_order(
            OrderRiskRequest(symbol="TCS", action="BUY", quantity=2, price=3500.0, stop_loss=3450.0, account_id=self.acc_a)
        )
        res_b = self.engine.validate_order(
            OrderRiskRequest(symbol="TCS", action="BUY", quantity=2, price=3500.0, stop_loss=3450.0, account_id=self.acc_b)
        )
        self.assertEqual(res_a.decision, RiskDecision.REJECTED)
        self.assertTrue(any("DRAWDOWN_LIMIT_BREACHED" in r for r in res_a.reasons))
        self.assertTrue(res_b.is_approved)

    def test_05_06_invalid_percentage_rejected_and_explicit_disabled_preserved(self):
        for bad_pct in (None, True, False, 0.0, -5.0, 100.1, math.nan, math.inf, -math.inf):
            with self.subTest(bad_pct=bad_pct):
                with self.assertRaises(ValueError):
                    self.tracker.configure_account_drawdown(
                        self.acc_a, enabled=True, max_drawdown_pct=bad_pct, updated_by="ADMIN", reason="Bad pct test"
                    )

        # Explicit disabled is distinguishable from unconfigured (None) and warns
        self.assertIsNone(self.tracker.get_account_drawdown_config(self.acc_a))
        self.tracker.configure_account_drawdown(
            self.acc_a, enabled=False, updated_by="ADMIN", reason="Explicitly disabled for test"
        )
        cfg = self.tracker.get_account_drawdown_config(self.acc_a)
        self.assertEqual(cfg["config_status"], "DISABLED")
        self.assertFalse(cfg["enabled"])
        res = self.engine.validate_order(
            OrderRiskRequest(symbol="INFY", action="BUY", quantity=2, price=1500.0, stop_loss=1450.0, account_id=self.acc_a)
        )
        self.assertTrue(res.is_approved)
        self.assertTrue(any("DISABLED" in w for w in res.warnings))

    def test_07_08_09_10_11_12_hwm_lifecycle_rollover_formula_and_boundary(self):
        self.tracker.configure_account_drawdown(self.acc_a, enabled=True, max_drawdown_pct=10.0, updated_by="ADMIN", reason="10% limit")

        # 7: Uninitialized HWM blocks both snapshot recording and new entries
        with self.assertRaises(ValueError):
            self.tracker.record_verified_equity_snapshot(_snap(self.acc_a, 100000.0))
        res_uninit = self.engine.validate_order(
            OrderRiskRequest(symbol="RELIANCE", action="BUY", quantity=2, price=2500.0, stop_loss=2450.0, account_id=self.acc_a)
        )
        self.assertEqual(res_uninit.decision, RiskDecision.REJECTED)
        self.assertTrue(any("DRAWDOWN_BASELINE_NOT_INITIALIZED" in r for r in res_uninit.reasons))

        # Explicit baseline
        self.tracker.initialize_account_drawdown_baseline(self.acc_a, 100000.0, authorized_by="ADMIN", reason="Baseline")

        # 8: HWM increases when equity exceeds peak
        st1 = self.tracker.record_verified_equity_snapshot(_snap(self.acc_a, 120000.0))
        self.assertEqual(st1["high_water_mark"], 120000.0)
        self.assertEqual(st1["current_drawdown_pct"], 0.0)

        # 9 & 11: HWM does NOT decrease when equity falls; formula ((120000 - 114000)/120000)*100 = 5.0%
        st2 = self.tracker.record_verified_equity_snapshot(_snap(self.acc_a, 114000.0))
        self.assertEqual(st2["high_water_mark"], 120000.0)
        self.assertAlmostEqual(st2["current_drawdown_pct"], 5.0, places=4)
        self.assertEqual(st2["drawdown_status"], "NORMAL")

        # 10: Daily IST rollover does NOT reset HWM
        with self.tracker._lock:
            acc_daily = self.tracker._get_or_init_account_daily_locked(self.acc_a)
            acc_daily["trade_date"] = "2026-12-10"
            acc_daily["daily_realized_pnl"] = -2000.0
        snap_after_rollover = self.tracker.get_snapshot(account_id=self.acc_a)
        self.assertEqual(snap_after_rollover["daily_realized_pnl"], 0.0)
        self.assertEqual(self.tracker.get_account_drawdown_state(self.acc_a)["high_water_mark"], 120000.0)

        # 12: Exact threshold boundary (10.0% of 120000 -> 108000) triggers BREACHED
        st3 = self.tracker.record_verified_equity_snapshot(_snap(self.acc_a, 108000.0))
        self.assertAlmostEqual(st3["current_drawdown_pct"], 10.0, places=4)
        self.assertEqual(st3["drawdown_status"], "BREACHED")
        res_breach = self.engine.validate_order(
            OrderRiskRequest(symbol="RELIANCE", action="BUY", quantity=2, price=2500.0, stop_loss=2450.0, account_id=self.acc_a)
        )
        self.assertEqual(res_breach.decision, RiskDecision.REJECTED)
        self.assertTrue(any("DRAWDOWN_LIMIT_BREACHED" in r for r in res_breach.reasons))

        # Audit history recorded all events
        audit_events = [a["event_type"] for a in self.tracker.get_account_drawdown_audit(self.acc_a)]
        for expected in ("CONFIG_CREATED", "BASELINE_INITIALIZED", "HWM_INCREASED", "DRAWDOWN_UPDATED", "DRAWDOWN_BREACHED"):
            self.assertIn(expected, audit_events)

    def test_13_14_15_16_stale_missing_invalid_provenance_and_spoofing_rejected(self):
        self.tracker.configure_account_drawdown(self.acc_a, enabled=True, max_drawdown_pct=10.0, updated_by="ADMIN", reason="Enabled")
        self.tracker.initialize_account_drawdown_baseline(self.acc_a, 100000.0, authorized_by="ADMIN", reason="Baseline")

        # 14: Stale snapshot in DB blocks new entries with DRAWDOWN_EQUITY_UNAVAILABLE
        stale_ts = (datetime.now(timezone.utc) - timedelta(seconds=300)).isoformat()
        conn = self.tracker._get_connection()
        conn.execute("UPDATE account_drawdown_state SET latest_snapshot_timestamp = ? WHERE account_id = ?", (stale_ts, self.acc_a))
        conn.commit()
        conn.close()

        res_stale = self.engine.validate_order(
            OrderRiskRequest(symbol="RELIANCE", action="BUY", quantity=2, price=2500.0, stop_loss=2450.0, account_id=self.acc_a)
        )
        self.assertEqual(res_stale.decision, RiskDecision.REJECTED)
        self.assertTrue(any("DRAWDOWN_EQUITY_UNAVAILABLE" in r for r in res_stale.reasons))

        # 15 & 16: Reject stale, uncertified source, missing provenance, PRIMARY, and account mismatch
        bad_snapshots = [
            _snap(self.acc_a, 100000.0, age_sec=120.0),
            _snap(self.acc_a, 100000.0, source="CLIENT_PROVIDED"),
            _snap(self.acc_a, 100000.0, availability="UNAVAILABLE"),
            _snap(self.acc_a, 100000.0, prov={}),
            _snap(self.acc_a, math.nan),
            _snap("PRIMARY", 100000.0),
        ]
        for bad in bad_snapshots:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.tracker.record_verified_equity_snapshot(bad)

    def test_17_18_19_protective_exit_permitted_when_breached_and_legacy_preserved(self):
        self.tracker.configure_account_drawdown(self.acc_a, enabled=True, max_drawdown_pct=5.0, updated_by="ADMIN", reason="5% limit")
        self.tracker.initialize_account_drawdown_baseline(self.acc_a, 100000.0, authorized_by="ADMIN", reason="Baseline")
        self.tracker.record_verified_equity_snapshot(_snap(self.acc_a, 90000.0))  # 10% > 5% breached

        # Seed verified open position for Account A
        self.tracker._account_open_positions[self.acc_a] = {
            "RELIANCE": {"qty": 10, "entry_price": 2500.0, "stop_loss": 2450.0, "sector": "ENERGY", "product": "I"}
        }

        # New BUY entry is blocked
        res_buy = self.engine.validate_order(
            OrderRiskRequest(symbol="TCS", action="BUY", quantity=2, price=3500.0, stop_loss=3450.0, account_id=self.acc_a)
        )
        self.assertEqual(res_buy.decision, RiskDecision.REJECTED)

        # Protective SELL exit on Account A's confirmed position remains permitted
        res_sell = self.engine.validate_order(
            OrderRiskRequest(symbol="RELIANCE", action="SELL", quantity=5, price=2480.0, account_id=self.acc_a)
        )
        self.assertTrue(res_sell.is_approved)
        res_prot = self.engine.authorize_protective_exit(
            OrderRiskRequest(symbol="RELIANCE", action="SELL", quantity=5, price=2480.0, account_id=self.acc_a)
        )
        self.assertTrue(res_prot.is_approved)

    def test_20_21_restart_persistence_and_concurrent_atomic_updates(self):
        self.tracker.configure_account_drawdown(self.acc_a, enabled=True, max_drawdown_pct=15.0, updated_by="ADMIN", reason="15% limit")
        self.tracker.initialize_account_drawdown_baseline(self.acc_a, 100000.0, authorized_by="ADMIN", reason="Baseline")

        errors = []

        def _worker(eq):
            try:
                self.tracker.record_verified_equity_snapshot(_snap(self.acc_a, eq))
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=_worker, args=(v,)) for v in (105000.0, 112000.0, 108000.0, 115000.0, 110000.0)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)
        self.assertEqual(errors, [])

        # Restart persistence: HWM must be exact max (115000.0)
        restarted = DailyRiskTracker(db_path=self.tracker.db_path)
        st = restarted.get_account_drawdown_state(self.acc_a)
        self.assertEqual(st["high_water_mark"], 115000.0)
        cfg = restarted.get_account_drawdown_config(self.acc_a)
        self.assertEqual(cfg["max_drawdown_pct"], 15.0)


if __name__ == "__main__":
    unittest.main()
