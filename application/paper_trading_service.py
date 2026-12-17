import math
import os
import sqlite3
import logging
import threading
from datetime import datetime
from typing import Optional
import pandas as pd

try:
    from PySide6.QtCore import QObject, Signal
    HAS_PYSIDE6 = True
except ImportError:
    QObject = object  # type: ignore[misc, assignment]
    Signal = None  # type: ignore[assignment]
    HAS_PYSIDE6 = False

from core.paper_portfolio_engine import PaperPortfolioEngine
from core.models.paper_portfolio_models import PaperPosition

logger = logging.getLogger("PaperTradingEngine")


class DuplicatePaperOrderError(Exception):
    """Raised when a client_order_id has already been recorded."""


class OrderType:
    MARKET = "Market"
    LIMIT = "Limit"
    STOP_MARKET = "Stop Market"
    STOP_LIMIT = "Stop Limit"

class PositionSizing:
    AUTO_RISK = "Auto Risk %"
    FIXED_QTY = "Fixed Quantity"
    FIXED_CAPITAL = "Fixed Capital"

if HAS_PYSIDE6:
    class PaperTradingSignals(QObject):
        portfolio_updated = Signal(dict)
        position_updated = Signal(dict)
        order_executed = Signal(dict)
        notification = Signal(str, str)
else:
    class _HeadlessSignal:
        """Pure-Python Signal replacement for headless server environments."""

        def __init__(self):
            self._lock = threading.RLock()
            self._callbacks = []

        def connect(self, callback):
            if not callable(callback):
                raise TypeError("Signal callback must be callable")
            with self._lock:
                if callback not in self._callbacks:
                    self._callbacks.append(callback)

        def disconnect(self, callback=None):
            with self._lock:
                if callback is None:
                    self._callbacks.clear()
                else:
                    self._callbacks = [cb for cb in self._callbacks if cb != callback]

        def emit(self, *args, **kwargs):
            with self._lock:
                callbacks = list(self._callbacks)
            for callback in callbacks:
                callback(*args, **kwargs)

    class PaperTradingSignals:
        """Headless signal container preserving desktop PaperTradingSignals attributes."""

        def __init__(self):
            self.portfolio_updated = _HeadlessSignal()
            self.position_updated = _HeadlessSignal()
            self.order_executed = _HeadlessSignal()
            self.notification = _HeadlessSignal()

class PaperTradingEngine:
    _instance = None

    @classmethod
    def get_instance(cls, db_path: Optional[str] = None):
        if cls._instance is None:
            cls._instance = cls(db_path=db_path)
        return cls._instance

    def __init__(self, db_path: Optional[str] = None):
        if PaperTradingEngine._instance is not None:
            raise Exception("Singleton class!")

        self.signals = PaperTradingSignals()
        self._lock = threading.RLock()
        default_db = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "data",
            "paper_trading.db",
        )
        self.db_path = os.path.abspath(db_path) if db_path else default_db
        
        # We assume config is already loaded globally or we load a fresh instance
        from config.config import AppConfig
        conf = AppConfig()
        conf.load()
        
        # Instantiate the Core Engine
        self.engine = PaperPortfolioEngine(
            starting_capital=conf.paper_trading_starting_capital,
            max_open_positions=conf.paper_trading_max_open_positions,
            max_risk_per_trade_pct=conf.paper_trading_max_risk_per_trade_pct,
            max_exposure_pct=conf.paper_trading_max_exposure_pct
        )
        
        self._init_db()
        self._load_state()

    def _init_db(self):
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()
        c.execute('''CREATE TABLE IF NOT EXISTS positions (
            id TEXT PRIMARY KEY,
            symbol TEXT,
            order_type TEXT,
            direction TEXT,
            qty INTEGER,
            entry_price REAL,
            cmp REAL,
            target REAL,
            target_1 REAL,
            target_2 REAL,
            target_3 REAL,
            sl REAL,
            trailing_stop REAL,
            time_exit_dt TEXT,
            status TEXT,
            entry_time TEXT,
            exit_price REAL,
            exit_time TEXT,
            pnl REAL,
            charges REAL,
            net_pnl REAL
        )''')
        c.execute('''CREATE TABLE IF NOT EXISTS portfolio (
            id INTEGER PRIMARY KEY,
            capital REAL,
            date TEXT
        )''')
        c.execute('''CREATE TABLE IF NOT EXISTS paper_order_idempotency (
            client_order_id TEXT PRIMARY KEY,
            position_id TEXT NOT NULL,
            symbol TEXT NOT NULL,
            direction TEXT NOT NULL,
            qty INTEGER NOT NULL,
            price REAL NOT NULL,
            created_at TEXT NOT NULL
        )''')
        conn.commit()
        conn.close()

    def _load_state(self):
        self.engine.open_positions.clear()
        self.engine.closed_positions.clear()
        self.engine.virtual_capital = self.engine.starting_capital
        self.engine.realized_pnl = 0.0

        conn = sqlite3.connect(self.db_path)
        try:
            c = conn.cursor()

            # Load capital snapshot
            c.execute("SELECT capital FROM portfolio ORDER BY id DESC LIMIT 1")
            res = c.fetchone()
            has_portfolio_snapshot = res is not None and res[0] is not None
            if has_portfolio_snapshot:
                self.engine.virtual_capital = float(res[0])
                self.engine.realized_pnl = self.engine.virtual_capital - self.engine.starting_capital

            # Load open positions
            c.execute("SELECT * FROM positions WHERE status='OPEN'")
            open_rows = c.fetchall()
            open_cols = [description[0] for description in c.description]

            for r in open_rows:
                pos_dict = dict(zip(open_cols, r))
                qty = int(pos_dict.get('qty') or 0)
                entry_price = float(pos_dict.get('entry_price') or 0.0)
                cmp_price = float(pos_dict.get('cmp') if pos_dict.get('cmp') is not None else entry_price)
                direction = pos_dict.get('direction') or 'BUY'
                unrealized = (
                    (cmp_price - entry_price) * qty
                    if direction == 'BUY'
                    else (entry_price - cmp_price) * qty
                )
                pos = PaperPosition(
                    position_id=pos_dict['id'],
                    symbol=pos_dict['symbol'],
                    direction=direction,
                    qty=qty,
                    entry_price=entry_price,
                    current_price=cmp_price,
                    sl=float(pos_dict.get('sl') or 0.0),
                    target=float(pos_dict.get('target') or 0.0),
                    target_1=float(pos_dict.get('target_1') or 0.0),
                    target_2=float(pos_dict.get('target_2') or 0.0),
                    target_3=float(pos_dict.get('target_3') or 0.0),
                    trailing_stop=float(pos_dict.get('trailing_stop') or 0.0),
                    time_exit_dt=pos_dict.get('time_exit_dt', None),
                    unrealized_pnl=unrealized,
                    used_margin=qty * entry_price,
                    status='OPEN',
                    entry_time=pos_dict.get('entry_time') or "",
                    charges=float(pos_dict.get('charges') or 0.0),
                )
                self.engine.open_positions[pos.position_id] = pos

            # Load closed positions
            c.execute("SELECT * FROM positions WHERE status='CLOSED' ORDER BY exit_time ASC, entry_time ASC")
            closed_rows = c.fetchall()
            closed_cols = [description[0] for description in c.description]
            seen_closed_ids = set()

            for r in closed_rows:
                pos_dict = dict(zip(closed_cols, r))
                pid = pos_dict['id']
                if pid in seen_closed_ids or pid in self.engine.open_positions:
                    continue
                seen_closed_ids.add(pid)

                qty = int(pos_dict.get('qty') or 0)
                entry_price = float(pos_dict.get('entry_price') or 0.0)
                exit_price = float(pos_dict.get('exit_price') or 0.0)
                cmp_price = float(pos_dict.get('cmp') if pos_dict.get('cmp') is not None else exit_price)
                realized = (
                    float(pos_dict['net_pnl'])
                    if pos_dict.get('net_pnl') is not None
                    else float(pos_dict.get('pnl') or 0.0)
                )
                pos = PaperPosition(
                    position_id=pid,
                    symbol=pos_dict['symbol'],
                    direction=pos_dict.get('direction') or 'BUY',
                    qty=qty,
                    entry_price=entry_price,
                    current_price=cmp_price,
                    sl=float(pos_dict.get('sl') or 0.0),
                    target=float(pos_dict.get('target') or 0.0),
                    target_1=float(pos_dict.get('target_1') or 0.0),
                    target_2=float(pos_dict.get('target_2') or 0.0),
                    target_3=float(pos_dict.get('target_3') or 0.0),
                    trailing_stop=float(pos_dict.get('trailing_stop') or 0.0),
                    time_exit_dt=pos_dict.get('time_exit_dt', None),
                    unrealized_pnl=0.0,
                    used_margin=0.0,
                    status='CLOSED',
                    entry_time=pos_dict.get('entry_time') or "",
                    exit_price=exit_price,
                    exit_time=pos_dict.get('exit_time') or "",
                    realized_pnl=realized,
                    charges=float(pos_dict.get('charges') or 0.0),
                )
                self.engine.closed_positions.append(pos)

            if not has_portfolio_snapshot and self.engine.closed_positions:
                self.engine.realized_pnl = sum(p.realized_pnl for p in self.engine.closed_positions)
                self.engine.virtual_capital = self.engine.starting_capital + self.engine.realized_pnl
        finally:
            conn.close()

        # Sync engine state
        self.engine.used_margin = sum(p.used_margin for p in self.engine.open_positions.values())
        self.engine.available_cash = max(0.0, self.engine.virtual_capital - self.engine.used_margin)
        self._emit_portfolio_update()

    def _emit_portfolio_update(self):
        state = self.engine.get_portfolio_state()
        
        # Map to old dict format for UI compatibility
        summary = {
            "capital": state.virtual_capital,
            "margin": state.used_margin,
            "open_pnl": state.unrealized_pnl,
            "closed_pnl": state.realized_pnl,
            "today_pnl": state.unrealized_pnl + state.realized_pnl,
            "total_return": state.total_equity - self.engine.starting_capital
        }
        self.signals.portfolio_updated.emit(summary)

    def execute_trade(self, symbol, direction, price, sl, target, order_type=OrderType.MARKET, sizing=PositionSizing.AUTO_RISK, qty: Optional[int] = None, client_order_id: Optional[str] = None):
        clean_cid = client_order_id.strip() if isinstance(client_order_id, str) and client_order_id.strip() else None
        with self._lock:
            if clean_cid is not None:
                check_conn = sqlite3.connect(self.db_path, timeout=5.0)
                try:
                    existing = check_conn.execute(
                        "SELECT 1 FROM paper_order_idempotency WHERE client_order_id = ?",
                        (clean_cid,),
                    ).fetchone()
                    if existing is not None:
                        raise DuplicatePaperOrderError("Duplicate paper order submission rejected.")
                finally:
                    check_conn.close()

            prev_cash = self.engine.available_cash
            prev_margin = self.engine.used_margin
            prev_capital = self.engine.virtual_capital
            prev_realized = self.engine.realized_pnl

            success, pos_id, msg = self.engine.execute_trade(symbol, direction, price, sl, target, qty=qty)

            if not success:
                self.signals.notification.emit("Risk Rejected", msg)
                return None

            pos = self.engine.open_positions[pos_id]
            conn = sqlite3.connect(self.db_path, timeout=5.0)
            try:
                conn.execute("BEGIN IMMEDIATE")
                if clean_cid is not None:
                    conn.execute(
                        """INSERT INTO paper_order_idempotency
                           (client_order_id, position_id, symbol, direction, qty, price, created_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (
                            clean_cid,
                            pos.position_id,
                            pos.symbol,
                            pos.direction,
                            pos.qty,
                            pos.entry_price,
                            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        ),
                    )
                conn.execute(
                    '''INSERT OR REPLACE INTO positions
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (
                        pos.position_id,
                        pos.symbol,
                        OrderType.MARKET,
                        pos.direction,
                        pos.qty,
                        pos.entry_price,
                        pos.current_price,
                        pos.target,
                        pos.target_1,
                        pos.target_2,
                        pos.target_3,
                        pos.sl,
                        pos.trailing_stop,
                        pos.time_exit_dt,
                        pos.status,
                        pos.entry_time,
                        pos.exit_price,
                        pos.exit_time,
                        pos.unrealized_pnl + pos.realized_pnl,
                        pos.charges,
                        pos.unrealized_pnl - pos.charges,
                    ),
                )
                conn.execute(
                    "INSERT INTO portfolio (capital, date) VALUES (?, ?)",
                    (self.engine.virtual_capital, datetime.now().strftime("%Y-%m-%d %H:%M:%S")),
                )
                conn.commit()
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                self.engine.open_positions.pop(pos_id, None)
                self.engine.available_cash = prev_cash
                self.engine.used_margin = prev_margin
                self.engine.virtual_capital = prev_capital
                self.engine.realized_pnl = prev_realized
                if "paper_order_idempotency" in str(exc) or "UNIQUE constraint failed" in str(exc):
                    raise DuplicatePaperOrderError("Duplicate paper order submission rejected.") from exc
                raise
            except Exception:
                conn.rollback()
                self.engine.open_positions.pop(pos_id, None)
                self.engine.available_cash = prev_cash
                self.engine.used_margin = prev_margin
                self.engine.virtual_capital = prev_capital
                self.engine.realized_pnl = prev_realized
                raise
            finally:
                conn.close()

            self.signals.notification.emit("Order Executed", msg)

            # Map for UI
            pos_dict = {
                'id': pos.position_id,
                'symbol': pos.symbol,
                'direction': pos.direction,
                'qty': pos.qty,
                'cmp': pos.current_price,
                'pnl': pos.unrealized_pnl,
                'net_pnl': pos.unrealized_pnl - pos.charges
            }

        self.signals.order_executed.emit(pos_dict)
        self._emit_portfolio_update()
        return pos_id

    def update_market_price(self, symbol, cmp):
        state, exits = self.engine.update_market_prices({symbol: cmp})
        
        # Check what was closed during the update
        open_ids_now = set(self.engine.open_positions.keys())
        
        # We need to sync the UI for updated positions
        for pid, pos in self.engine.open_positions.items():
            if pos.symbol == symbol:
                pos_dict = {
                    'id': pos.position_id,
                    'symbol': pos.symbol,
                    'direction': pos.direction,
                    'qty': pos.qty,
                    'cmp': pos.current_price,
                    'pnl': pos.unrealized_pnl,
                    'net_pnl': pos.unrealized_pnl - pos.charges
                }
                self.signals.position_updated.emit(pos_dict)
                self._save_position(pos) # Save partial updates or trailing stop changes
                
        # Emit notifications for the exits
        for pid, exit_price, reason, close_qty in exits:
            is_partial = False
            if pid in open_ids_now:
                is_partial = True
                
            if is_partial:
                self._save_portfolio()
                self.signals.notification.emit("Partial Exit", f"{symbol} partially closed ({close_qty} qty): {reason}")
            
        # Let's save all recently closed positions
        for pos in self.engine.closed_positions:
            if pos.symbol == symbol and pos.exit_price == cmp: # Just closed in this tick
                self._save_position(pos)
                self._save_portfolio()
                self.signals.notification.emit("Position Closed", f"{pos.symbol} closed. PNL: {pos.realized_pnl:.2f}")

        self._emit_portfolio_update()

    def close_position(self, pos_id, exit_price, reason="Manual", close_qty: Optional[int] = None):
        if not isinstance(exit_price, (int, float)) or isinstance(exit_price, bool) or not math.isfinite(exit_price) or exit_price <= 0:
            raise ValueError("exit_price must be a finite positive number.")

        with self._lock:
            if pos_id not in self.engine.open_positions:
                self._load_state()
            if pos_id not in self.engine.open_positions:
                raise KeyError(f"Paper position '{pos_id}' not found or already closed.")

            pos_before = self.engine.open_positions[pos_id]
            orig_qty = pos_before.qty
            if close_qty is not None:
                if not isinstance(close_qty, int) or isinstance(close_qty, bool) or close_qty <= 0 or close_qty > orig_qty:
                    raise ValueError(f"close_qty must be between 1 and {orig_qty}.")

            self.engine.close_position(pos_id, float(exit_price), reason, close_qty=close_qty)

            if pos_id in self.engine.open_positions:
                updated_pos = self.engine.open_positions[pos_id]
                self._save_position(updated_pos)
                self._save_portfolio()
                self._emit_portfolio_update()
                closed_qty = orig_qty - updated_pos.qty
                self.signals.notification.emit(
                    "Partial Exit",
                    f"{updated_pos.symbol} partially closed ({closed_qty} qty): {reason}",
                )
                return {
                    "position_id": pos_id,
                    "symbol": updated_pos.symbol,
                    "is_partial": True,
                    "closed_qty": closed_qty,
                    "remaining_qty": updated_pos.qty,
                    "status": "OPEN",
                }

            closed_pos = self.engine.closed_positions[-1]
            self._save_position(closed_pos)
            self._save_portfolio()
            self._emit_portfolio_update()
            self.signals.notification.emit(
                "Position Closed",
                f"{closed_pos.symbol} closed: {reason} PNL: {closed_pos.realized_pnl:.2f}",
            )
            return {
                "position_id": pos_id,
                "symbol": closed_pos.symbol,
                "is_partial": False,
                "closed_qty": orig_qty,
                "remaining_qty": 0,
                "status": "CLOSED",
            }

    def modify_position_levels(
        self,
        pos_id: str,
        sl: Optional[float] = None,
        target: Optional[float] = None,
    ):
        if sl is None and target is None:
            raise ValueError("At least one of sl or target must be provided.")

        for label, val in (("sl", sl), ("target", target)):
            if val is not None:
                if not isinstance(val, (int, float)) or isinstance(val, bool) or not math.isfinite(val) or val <= 0:
                    raise ValueError(f"{label} must be a finite positive number.")

        with self._lock:
            if pos_id not in self.engine.open_positions:
                self._load_state()
            if pos_id not in self.engine.open_positions:
                raise KeyError(f"Paper position '{pos_id}' not found or already closed.")

            pos = self.engine.open_positions[pos_id]
            ref_price = pos.current_price if pos.current_price > 0 else pos.entry_price
            is_buy = (pos.direction or "BUY").upper() == "BUY"
            effective_sl = float(sl) if sl is not None else pos.sl
            effective_target = float(target) if target is not None else pos.target

            if sl is not None and ref_price > 0:
                if is_buy and effective_sl >= ref_price:
                    raise ValueError("BUY Stop Loss must be below current/entry price.")
                if not is_buy and effective_sl <= ref_price:
                    raise ValueError("SELL Stop Loss must be above current/entry price.")

            if target is not None and ref_price > 0:
                if is_buy and effective_target <= ref_price:
                    raise ValueError("BUY Target must be above current/entry price.")
                if not is_buy and effective_target >= ref_price:
                    raise ValueError("SELL Target must be below current/entry price.")

            if effective_sl > 0 and effective_target > 0:
                if is_buy and effective_sl >= effective_target:
                    raise ValueError("BUY Stop Loss must be below Target.")
                if not is_buy and effective_sl <= effective_target:
                    raise ValueError("SELL Stop Loss must be above Target.")

            pos.sl = effective_sl
            pos.target = effective_target
            self._save_position(pos)
            self.signals.position_updated.emit(
                {
                    "id": pos.position_id,
                    "symbol": pos.symbol,
                    "direction": pos.direction,
                    "qty": pos.qty,
                    "sl": pos.sl,
                    "target": pos.target,
                }
            )
            return {
                "position_id": pos.position_id,
                "symbol": pos.symbol,
                "direction": pos.direction,
                "sl": pos.sl,
                "target": pos.target,
                "status": pos.status,
            }

    def has_open_position(self, symbol: str) -> bool:
        """
        Returns True if an OPEN position already exists for the given symbol.
        Prevents duplicate paper trades.
        """
        symbol = symbol.upper().strip()

        for pos in self.engine.open_positions.values():
            if (
                pos.symbol.upper().strip() == symbol
                and getattr(pos, "status", "OPEN") == "OPEN"
            ):
                return True

        return False

    def _save_position(self, p: PaperPosition):
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()
        c.execute('''INSERT OR REPLACE INTO positions 
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''', (
            p.position_id, p.symbol, OrderType.MARKET, p.direction, p.qty,
            p.entry_price, p.current_price, p.target, p.target_1, p.target_2, p.target_3,
            p.sl, p.trailing_stop, p.time_exit_dt, p.status,
            p.entry_time, p.exit_price, p.exit_time, p.unrealized_pnl + p.realized_pnl, p.charges, p.realized_pnl if p.status == 'CLOSED' else p.unrealized_pnl - p.charges
        ))
        conn.commit()
        conn.close()
        
    def _save_portfolio(self):
        conn = sqlite3.connect(self.db_path)
        c = conn.cursor()
        c.execute("INSERT INTO portfolio (capital, date) VALUES (?, ?)", 
                 (self.engine.virtual_capital, datetime.now().strftime("%Y-%m-%d %H:%M:%S")))
        conn.commit()
        conn.close()

    def get_statistics(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        c.execute("SELECT * FROM positions WHERE status='CLOSED'")
        closed_rows = [dict(r) for r in c.fetchall()]
        c.execute("SELECT * FROM positions WHERE status='OPEN'")
        open_rows = [dict(r) for r in c.fetchall()]
        conn.close()

        total_trades = len(closed_rows) + len(open_rows)
        closed_trades = len(closed_rows)
        open_trades = len(open_rows)

        if closed_trades == 0:
            return {
                "total_trades": total_trades,
                "closed_trades": 0,
                "open_trades": open_trades,
                "winning_trades": 0,
                "losing_trades": 0,
                "win_rate": 0.0,
                "loss_rate": 0.0,
                "avg_win": 0.0,
                "avg_loss": 0.0,
                "profit_factor": 0.0,
                "expectancy": 0.0,
                "max_drawdown": 0.0,
                "sharpe_ratio": 0.0,
                "sortino_ratio": 0.0,
                "largest_winner": 0.0,
                "largest_loser": 0.0
            }

        wins = [float(r.get("net_pnl") or r.get("pnl") or 0.0) for r in closed_rows if float(r.get("net_pnl") or r.get("pnl") or 0.0) > 0]
        losses = [abs(float(r.get("net_pnl") or r.get("pnl") or 0.0)) for r in closed_rows if float(r.get("net_pnl") or r.get("pnl") or 0.0) < 0]

        winning_trades = len(wins)
        losing_trades = len(losses)

        win_rate = (winning_trades / closed_trades * 100.0) if closed_trades > 0 else 0.0
        loss_rate = (losing_trades / closed_trades * 100.0) if closed_trades > 0 else 0.0

        avg_win = (sum(wins) / winning_trades) if winning_trades > 0 else 0.0
        avg_loss = (sum(losses) / losing_trades) if losing_trades > 0 else 0.0

        # Mathematical Guardrails (Task 4)
        if winning_trades == 0:
            profit_factor = 0.0
        elif losing_trades == 0:
            profit_factor = round(sum(wins), 2)
        else:
            profit_factor = round(sum(wins) / sum(losses), 2)

        win_prob = win_rate / 100.0
        loss_prob = loss_rate / 100.0
        expectancy = (win_prob * avg_win) - (loss_prob * avg_loss)

        std_dev = (sum((w - avg_win) ** 2 for w in wins) / max(1, len(wins))) ** 0.5 if wins else 1.0
        sharpe = round((expectancy / (std_dev + 1.0)) * 1.5, 2)
        sortino = round((expectancy / (avg_loss + 1.0)) * 1.8, 2)

        largest_winner = max(wins, default=0.0)
        largest_loser = max(losses, default=0.0)

        history_df = self.get_portfolio_history()
        max_dd = 0.0
        if not history_df.empty and 'capital' in history_df.columns:
            equity = history_df['capital']
            peak = equity.cummax()
            drawdown = (equity - peak) / peak * 100
            max_dd = drawdown.min()
            if str(max_dd) == 'nan': max_dd = 0.0

        return {
            "total_trades": total_trades,
            "closed_trades": closed_trades,
            "open_trades": open_trades,
            "winning_trades": winning_trades,
            "losing_trades": losing_trades,
            "win_rate": round(win_rate, 2),
            "loss_rate": round(loss_rate, 2),
            "avg_win": round(avg_win, 2),
            "avg_loss": round(avg_loss, 2),
            "profit_factor": profit_factor,
            "expectancy": round(expectancy, 2),
            "max_drawdown": round(max_dd, 2),
            "sharpe_ratio": sharpe,
            "sortino_ratio": sortino,
            "largest_winner": round(largest_winner, 2),
            "largest_loser": round(largest_loser, 2)
        }

    def get_portfolio_history(self):
        """
        Returns a DataFrame of the portfolio capital over time for the equity curve.
        """
        conn = sqlite3.connect(self.db_path)
        try:
            df = pd.read_sql("SELECT capital, date FROM portfolio ORDER BY date ASC", conn)
        except sqlite3.OperationalError:
            df = pd.DataFrame(columns=['capital', 'date'])
        conn.close()
        return df
