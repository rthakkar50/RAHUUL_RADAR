import math
import os
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

DB_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "data",
    "radar_locks.db",
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _to_finite(val) -> Optional[float]:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
        return num if math.isfinite(num) else None
    except (TypeError, ValueError):
        return None


def _normalize_symbol(symbol: str) -> str:
    return (symbol or "").strip().upper()


class RadarLockManager:
    """
    SQLite-backed 24x7 Radar Signal Lock & Price Alert Manager.
    - Locks qualifying BUY/SELL signals with their Entry, SL, and Targets.
    - Preserves locked Entry/SL/Target across subsequent scanner runs.
    - Unlocks/closes a locked signal ONLY when Target or Stop Loss is hit.
    - Manages user-configured Price Alerts for app + Telegram notifications.
    """

    def __init__(self, db_path: str = DB_PATH):
        self.db_path = db_path
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        db_dir = os.path.dirname(self.db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS radar_locked_signals (
                        id TEXT PRIMARY KEY,
                        symbol TEXT NOT NULL,
                        mode TEXT NOT NULL,
                        signal TEXT NOT NULL,
                        entry_price REAL NOT NULL,
                        stop_loss REAL NOT NULL,
                        target_1 REAL NOT NULL,
                        target_2 REAL,
                        target_3 REAL,
                        confidence REAL,
                        score REAL,
                        status TEXT NOT NULL DEFAULT 'ACTIVE',
                        locked_at TEXT NOT NULL,
                        closed_at TEXT,
                        close_price REAL
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS price_alerts (
                        id TEXT PRIMARY KEY,
                        symbol TEXT NOT NULL,
                        condition TEXT NOT NULL,
                        target_price REAL NOT NULL,
                        notify_telegram INTEGER NOT NULL DEFAULT 1,
                        status TEXT NOT NULL DEFAULT 'ACTIVE',
                        created_at TEXT NOT NULL,
                        triggered_at TEXT,
                        triggered_price REAL
                    )
                    """
                )
                conn.commit()
            finally:
                conn.close()

    @staticmethod
    def _check_hit(signal: str, ltp: float, target: float, stop_loss: float) -> Optional[str]:
        sig_u = (signal or "").upper()
        if "BUY" in sig_u:
            if target > 0 and ltp >= target:
                return "TARGET_HIT"
            if stop_loss > 0 and ltp <= stop_loss:
                return "SL_HIT"
        elif "SELL" in sig_u:
            if target > 0 and ltp <= target:
                return "TARGET_HIT"
            if stop_loss > 0 and ltp >= stop_loss:
                return "SL_HIT"
        return None

    def process_scan_results(
        self,
        results: List[Dict],
        mode: str = "SWING",
    ) -> Tuple[List[Dict], List[Dict]]:
        """
        Reconciles scanner results against active SQLite locks.
        Returns (updated_results, events).
        """
        clean_mode = (mode or "SWING").strip().upper()
        updated_results: List[Dict] = []
        events: List[Dict] = []

        with self._lock:
            conn = self._connect()
            try:
                for raw in results:
                    if not isinstance(raw, dict):
                        continue
                    item = dict(raw)
                    sym = _normalize_symbol(item.get("symbol") or item.get("Symbol") or "")
                    if not sym:
                        updated_results.append(item)
                        continue

                    lock_id = f"{sym}_{clean_mode}"
                    row = conn.execute(
                        "SELECT * FROM radar_locked_signals WHERE id = ? AND status = 'ACTIVE'",
                        (lock_id,),
                    ).fetchone()

                    ltp = _to_finite(
                        item.get("ltp")
                        or item.get("price")
                        or item.get("Price")
                        or item.get("cmp")
                    )

                    if row is not None:
                        hit_status = (
                            self._check_hit(
                                row["signal"],
                                ltp,
                                float(row["target_1"]),
                                float(row["stop_loss"]),
                            )
                            if ltp is not None and ltp > 0
                            else None
                        )
                        if hit_status is not None:
                            closed_at = _utc_now_iso()
                            conn.execute(
                                """
                                UPDATE radar_locked_signals
                                SET status = ?, closed_at = ?, close_price = ?
                                WHERE id = ?
                                """,
                                (hit_status, closed_at, ltp, lock_id),
                            )
                            item["lock_status"] = hit_status
                            item["locked_at"] = row["locked_at"]
                            item["closed_at"] = closed_at
                            events.append(
                                {
                                    "event_type": hit_status,
                                    "symbol": sym,
                                    "mode": clean_mode,
                                    "signal": row["signal"],
                                    "entry_price": float(row["entry_price"]),
                                    "stop_loss": float(row["stop_loss"]),
                                    "target_1": float(row["target_1"]),
                                    "close_price": ltp,
                                    "timestamp": closed_at,
                                }
                            )
                        else:
                            # Preserve locked Entry, SL, Targets, and Signal (both snake_case & Title Case)
                            item["signal"] = row["signal"]
                            item["Signal"] = row["signal"]
                            item["entry"] = float(row["entry_price"])
                            item["entry_price"] = float(row["entry_price"])
                            item["Entry"] = float(row["entry_price"])
                            item["stop_loss"] = float(row["stop_loss"])
                            item["Stop Loss"] = float(row["stop_loss"])
                            item["target"] = float(row["target_1"])
                            item["target_1"] = float(row["target_1"])
                            item["Target 1"] = float(row["target_1"])
                            if row["target_2"] is not None:
                                item["target_2"] = float(row["target_2"])
                                item["Target 2"] = float(row["target_2"])
                            if row["target_3"] is not None:
                                item["target_3"] = float(row["target_3"])
                                item["Target 3"] = float(row["target_3"])
                            item["lock_status"] = "LOCKED"
                            item["locked_at"] = row["locked_at"]
                        updated_results.append(item)
                        continue

                    # No active lock: check if qualifying directional signal
                    sig = str(item.get("signal") or item.get("Signal") or "").strip().upper()
                    is_directional = ("BUY" in sig) or ("SELL" in sig)
                    entry = _to_finite(
                        item.get("entry")
                        or item.get("entry_price")
                        or item.get("Entry")
                        or ltp
                    )
                    sl = _to_finite(
                        item.get("stop_loss")
                        or item.get("sl")
                        or item.get("Stop Loss")
                    )
                    t1 = _to_finite(
                        item.get("target")
                        or item.get("target_1")
                        or item.get("Target 1")
                    )
                    t2 = _to_finite(item.get("target_2") or item.get("Target 2"))
                    t3 = _to_finite(item.get("target_3") or item.get("Target 3"))

                    if (
                        is_directional
                        and entry is not None and entry > 0
                        and sl is not None and sl > 0
                        and t1 is not None and t1 > 0
                    ):
                        locked_at = _utc_now_iso()
                        conf = _to_finite(item.get("confidence") or item.get("Confidence"))
                        score = _to_finite(
                            item.get("score")
                            or item.get("Score")
                            or item.get("elite_score")
                        )
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO radar_locked_signals (
                                id, symbol, mode, signal, entry_price, stop_loss,
                                target_1, target_2, target_3, confidence, score,
                                status, locked_at, closed_at, close_price
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?, NULL, NULL)
                            """,
                            (
                                lock_id,
                                sym,
                                clean_mode,
                                sig,
                                entry,
                                sl,
                                t1,
                                t2,
                                t3,
                                conf,
                                score,
                                locked_at,
                            ),
                        )
                        item["lock_status"] = "LOCKED"
                        item["locked_at"] = locked_at
                        events.append(
                            {
                                "event_type": "LOCKED",
                                "symbol": sym,
                                "mode": clean_mode,
                                "signal": sig,
                                "entry_price": entry,
                                "stop_loss": sl,
                                "target_1": t1,
                                "confidence": conf,
                                "score": score,
                                "timestamp": locked_at,
                            }
                        )
                    updated_results.append(item)

                conn.commit()
            finally:
                conn.close()

        return updated_results, events

    def check_active_locks_with_prices(self, prices_by_symbol: Dict[str, float]) -> List[Dict]:
        """Checks all ACTIVE locks against latest LTPs and closes any hitting Target or SL."""
        norm_prices = {
            _normalize_symbol(k): float(v)
            for k, v in prices_by_symbol.items()
            if _to_finite(v) is not None and float(v) > 0
        }
        if not norm_prices:
            return []

        events: List[Dict] = []
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM radar_locked_signals WHERE status = 'ACTIVE'"
                ).fetchall()
                for row in rows:
                    sym = row["symbol"]
                    ltp = norm_prices.get(sym)
                    if ltp is None:
                        continue
                    hit_status = self._check_hit(
                        row["signal"],
                        ltp,
                        float(row["target_1"]),
                        float(row["stop_loss"]),
                    )
                    if hit_status is None:
                        continue
                    closed_at = _utc_now_iso()
                    conn.execute(
                        """
                        UPDATE radar_locked_signals
                        SET status = ?, closed_at = ?, close_price = ?
                        WHERE id = ?
                        """,
                        (hit_status, closed_at, ltp, row["id"]),
                    )
                    events.append(
                        {
                            "event_type": hit_status,
                            "symbol": sym,
                            "mode": row["mode"],
                            "signal": row["signal"],
                            "entry_price": float(row["entry_price"]),
                            "stop_loss": float(row["stop_loss"]),
                            "target_1": float(row["target_1"]),
                            "close_price": ltp,
                            "timestamp": closed_at,
                        }
                    )
                conn.commit()
            finally:
                conn.close()
        return events

    def get_locks(self, status: Optional[str] = "ACTIVE") -> List[Dict]:
        with self._lock:
            conn = self._connect()
            try:
                if status:
                    rows = conn.execute(
                        "SELECT * FROM radar_locked_signals WHERE status = ? ORDER BY locked_at DESC",
                        (status,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM radar_locked_signals ORDER BY locked_at DESC"
                    ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def create_price_alert(
        self,
        symbol: str,
        condition: str,
        target_price: float,
        notify_telegram: bool = True,
    ) -> Dict:
        sym = _normalize_symbol(symbol)
        cond = (condition or "").strip().upper()
        if not sym:
            raise ValueError("Symbol is required.")
        if cond not in ("ABOVE", "BELOW"):
            raise ValueError("Condition must be ABOVE or BELOW.")
        tp = _to_finite(target_price)
        if tp is None or tp <= 0:
            raise ValueError("Target price must be positive.")

        alert_id = f"pa_{uuid.uuid4().hex[:12]}"
        created_at = _utc_now_iso()
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    """
                    INSERT INTO price_alerts (
                        id, symbol, condition, target_price, notify_telegram,
                        status, created_at, triggered_at, triggered_price
                    ) VALUES (?, ?, ?, ?, ?, 'ACTIVE', ?, NULL, NULL)
                    """,
                    (alert_id, sym, cond, tp, 1 if notify_telegram else 0, created_at),
                )
                conn.commit()
                row = conn.execute(
                    "SELECT * FROM price_alerts WHERE id = ?", (alert_id,)
                ).fetchone()
                return dict(row)
            finally:
                conn.close()

    def list_price_alerts(self, symbol: Optional[str] = None) -> List[Dict]:
        with self._lock:
            conn = self._connect()
            try:
                if symbol:
                    sym = _normalize_symbol(symbol)
                    rows = conn.execute(
                        "SELECT * FROM price_alerts WHERE symbol = ? ORDER BY created_at DESC",
                        (sym,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM price_alerts ORDER BY created_at DESC"
                    ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def delete_price_alert(self, alert_id: str) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM price_alerts WHERE id = ?", (alert_id,))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def evaluate_price_alerts(self, prices_by_symbol: Dict[str, float]) -> List[Dict]:
        norm_prices = {
            _normalize_symbol(k): float(v)
            for k, v in prices_by_symbol.items()
            if _to_finite(v) is not None and float(v) > 0
        }
        if not norm_prices:
            return []

        triggered: List[Dict] = []
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM price_alerts WHERE status = 'ACTIVE'"
                ).fetchall()
                for row in rows:
                    sym = row["symbol"]
                    ltp = norm_prices.get(sym)
                    if ltp is None:
                        continue
                    cond = row["condition"]
                    tp = float(row["target_price"])
                    hit = (cond == "ABOVE" and ltp >= tp) or (cond == "BELOW" and ltp <= tp)
                    if not hit:
                        continue
                    ts = _utc_now_iso()
                    conn.execute(
                        """
                        UPDATE price_alerts
                        SET status = 'TRIGGERED', triggered_at = ?, triggered_price = ?
                        WHERE id = ?
                        """,
                        (ts, ltp, row["id"]),
                    )
                    item = dict(row)
                    item["status"] = "TRIGGERED"
                    item["triggered_at"] = ts
                    item["triggered_price"] = ltp
                    triggered.append(item)
                conn.commit()
            finally:
                conn.close()
        return triggered
