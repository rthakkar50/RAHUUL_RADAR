import os
import copy
import csv
import json
import logging
import time
import threading
from datetime import datetime
from typing import List, Dict, Any, Optional, Sequence, Tuple

from config.config import AppConfig
import market.yahoo_provider as _yahoo_provider_mod
from market.yahoo_provider import YahooFinanceProvider
from market.dhan_provider import DhanProvider
from market.paytm_provider import PaytmMoneyProvider
from strategy.intraday_engine import IntradayEngine
from core.trade_lock_engine import TradeLockEngine
import market.universe as _universe_mod
from market.universe import (
    get_all_symbols,
    get_fno_symbols,
)

get_nifty50_symbols = getattr(_universe_mod, "get_nifty50_symbols", None)
get_nifty_bank_symbols = getattr(_universe_mod, "get_nifty_bank_symbols", None)
get_bse_symbols = getattr(_universe_mod, "get_bse_symbols", None)

_DEFAULT_MIN_CANDLES_INTRADAY = 20


def _resolve_min_candles_intraday() -> int:
    """
    Resolve MIN_CANDLES_INTRADAY from market.yahoo_provider if exported,
    falling back to 20 when absent. Rejects invalid types/values (including bool, <= 0).
    """
    if not hasattr(_yahoo_provider_mod, "MIN_CANDLES_INTRADAY"):
        return _DEFAULT_MIN_CANDLES_INTRADAY
    raw_val = getattr(_yahoo_provider_mod, "MIN_CANDLES_INTRADAY")
    if type(raw_val) is not int or raw_val <= 0:
        raise ValueError(f"Invalid MIN_CANDLES_INTRADAY threshold: {raw_val!r}")
    return raw_val


MIN_CANDLES_INTRADAY = _resolve_min_candles_intraday()


def _resolve_optional_universe_loader(func_name: str, universe_label: str):
    """
    Lazily resolve an optional universe helper (Nifty 50, Nifty Bank, BSE).
    Supports monkeypatching on this module or market.universe; raises ValueError if unavailable.
    """
    loader = globals().get(func_name)
    if callable(loader):
        return loader
    loader = getattr(_universe_mod, func_name, None)
    if callable(loader):
        return loader
    raise ValueError(
        f"Unsupported universe '{universe_label}': helper '{func_name}' is not available in market.universe."
    )
from data.stocks import Stock
from scanner.scanner_engine import ScannerEngine
from ranking.score_engine import ScoreEngine
from core.sector_engine import SectorEngine

from core.master_signal_pipeline import MasterSignalPipeline
from core.trend_engine import TrendEngine
from core.momentum_engine import MomentumEngine
from core.structure_engine import StructureEngine
from core.relative_strength_engine import RelativeStrengthEngine
from core.sector_rotation_engine import SectorRotationEngine
from core.adaptive_strategy_engine import AdaptiveStrategyEngine
from core.master_ai_decision_engine import MasterAIDecisionEngine

from core.institutional_validation_engine import InstitutionalValidationEngine, InstitutionalValidationInput
from core.trade_execution_center import TradeExecutionCenter, ExecutionRequest

# ScoreFloat helper to allow transparent operations on complex engine return values
class ScoreFloat(float):
    def __new__(cls, value, original_obj=None):
        try:
            val = float(value)
        except Exception:
            val = 50.0
        inst = super(ScoreFloat, cls).__new__(cls, val)
        inst.original_obj = original_obj
        return inst
    
    def __getattr__(self, name):
        if self.original_obj is not None:
            if hasattr(self.original_obj, name):
                return getattr(self.original_obj, name)
            if isinstance(self.original_obj, dict) and name in self.original_obj:
                return self.original_obj[name]
        raise AttributeError(f"'ScoreFloat' object has no attribute '{name}'")
        
    def get(self, key, default=None):
        if isinstance(self.original_obj, dict):
            return self.original_obj.get(key, default)
        if hasattr(self.original_obj, key):
            return getattr(self.original_obj, key)
        return default

def safe_float(val, default=0.0):
    if val is None:
        return default
    try:
        return float(val)
    except Exception:
        return default

def safe_int(val, default=0):
    if val is None:
        return default
    try:
        return int(val)
    except Exception:
        return default


def _normalize_candle_timestamp(ts_input: Any) -> Optional[str]:
    """
    Normalizes verified candle timestamp to an ISO-8601 string in IST (+05:30).
    Rejects missing, null, unparseable, or out-of-range timestamps.
    Never fabricates timestamps.
    """
    if ts_input is None:
        return None
    try:
        from datetime import timezone, timedelta
        ist_tz = timezone(timedelta(hours=5, minutes=30))

        if isinstance(ts_input, datetime):
            if ts_input.tzinfo is not None:
                dt_ist = ts_input.astimezone(ist_tz)
            else:
                dt_ist = ts_input.replace(tzinfo=ist_tz)
            if 2020 <= dt_ist.year <= 2035:
                return dt_ist.isoformat()
            return None

        if isinstance(ts_input, (int, float)):
            if ts_input <= 0:
                return None
            dt = datetime.fromtimestamp(float(ts_input), tz=ist_tz)
            if 2020 <= dt.year <= 2035:
                return dt.isoformat()
            return None

        if isinstance(ts_input, str):
            clean = ts_input.replace("Z", "+00:00").split(" | ")[0].strip()
            if not clean or clean.upper() in ["NONE", "NULL", "UNKNOWN", "LIVE", "N/A"]:
                return None
            dt = None
            try:
                dt = datetime.fromisoformat(clean)
            except Exception:
                for fmt in ("%Y-%m-%d %H:%M:%S%z", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
                    try:
                        dt = datetime.strptime(clean, fmt)
                        break
                    except Exception:
                        pass
            if dt is not None:
                if dt.tzinfo is not None:
                    dt_ist = dt.astimezone(ist_tz)
                else:
                    dt_ist = dt.replace(tzinfo=ist_tz)
                if 2020 <= dt_ist.year <= 2035:
                    return dt_ist.isoformat()
    except Exception:
        pass
    return None


def _normalize_ohlcv_container(data: Any) -> List[Any]:
    """Convert DataFrame or candle sequence to List[OHLCV] or list of candle objects."""
    if data is None:
        return []
    if isinstance(data, list):
        return data
    if hasattr(data, "empty") and data.empty:
        return []
    from market.data_provider import OHLCV
    candles = []
    if hasattr(data, "iterrows"):
        for idx, row in data.iterrows():
            ts = row.get("Datetime", row.get("Date", row.get("timestamp", idx)))
            candles.append(OHLCV(
                timestamp=ts,
                open=float(row.get("Open", row.get("open", 0.0))),
                high=float(row.get("High", row.get("high", 0.0))),
                low=float(row.get("Low", row.get("low", 0.0))),
                close=float(row.get("Close", row.get("close", 0.0))),
                volume=float(row.get("Volume", row.get("volume", 0.0)))
            ))
        return candles
    return list(data) if hasattr(data, "__iter__") else []


def _resolve_reusable_timeframe(
    result: Any,
    target_timeframe: str,
    cache_key: Tuple[str, str, str],
    cache_provider: Optional[Any],
    fallback_fn: Any,
    reject_mismatched: bool = False
) -> List[Any]:
    """
    STEP 132: Reuses in-memory OHLCV/DataFrame for target timeframe if available on ScanResult
    or in the scan cache; otherwise calls the legitimate fallback fetcher.
    Strictly rejects improper timeframe substitution (e.g. 1wk for 1d).
    """
    norm_tf = target_timeframe.lower()

    # 1. Attribute resolution mappings on result (ScanResult)
    attr_names: List[str] = []
    if norm_tf in ["5m", "intra"]:
        attr_names = ["ohlcv_5m", "ohlcv_intra", "df_5m", "df", "candles_5m"]
    elif norm_tf in ["15m"]:
        attr_names = ["ohlcv_15m", "df_15m", "candles_15m"]
    elif norm_tf in ["1h", "60m"]:
        attr_names = ["ohlcv_1h", "df_1h", "candles_1h"]
    elif norm_tf in ["1d", "daily"]:
        attr_names = ["ohlcv_1d", "df_1d", "candles_1d"]

    for attr in attr_names:
        cand = getattr(result, attr, None)
        if cand is not None:
            # Check explicit timeframe metadata if present on the candle container
            cand_tf = str(getattr(cand, "timeframe", getattr(cand, "interval", norm_tf))).lower()
            if norm_tf in ["1d", "daily"] and cand_tf not in ["1d", "daily", "day"]:
                logger.warning(
                    f"Rejected mismatched timeframe '{cand_tf}' substituted for required '1d' on {getattr(result, 'symbol', 'UNKNOWN')}"
                )
                continue
            if norm_tf in ["5m", "intra"] and cand_tf not in ["5m", "intra", "intraday"]:
                continue
            if norm_tf in ["15m"] and cand_tf not in ["15m"]:
                continue
            if norm_tf in ["1h", "60m"] and cand_tf not in ["1h", "60m"]:
                continue

            normalized = _normalize_ohlcv_container(cand)
            if normalized:
                return normalized

    # 2. Check in-memory provider cache populated during scan_market()
    if cache_provider is not None and hasattr(cache_provider, "get_cached_ohlcv"):
        cached = cache_provider.get_cached_ohlcv(cache_key[0], cache_key[1], cache_key[2])
        if cached is not None:
            normalized = _normalize_ohlcv_container(cached)
            if normalized:
                return normalized

    # 3. Fallback to existing retrieval path
    try:
        fetched = fallback_fn()
        return _normalize_ohlcv_container(fetched)
    except Exception as e:
        logger.error(f"Fallback fetch failed for {cache_key}: {e}")
        return []


class _IntradayMarketDataCacheWrapper:
    """
    Thread-safe transparent in-memory caching wrapper for Intraday market data provider.
    Caches OHLCV datasets fetched during scan_market() so downstream stages can reuse
    them without redundant network calls.
    """
    def __init__(self, provider: Any):
        self._provider = provider
        self._cache: Dict[Tuple[str, str, str], Any] = {}
        self._lock = threading.Lock()

    def get_cached_ohlcv(self, symbol: str, interval: str, period: str) -> Optional[Any]:
        with self._lock:
            return self._cache.get((symbol, interval, period))

    def get_ohlcv(self, symbol: str, interval: str = "1d", period: str = "3mo") -> Any:
        key = (symbol, interval, period)
        with self._lock:
            if key in self._cache:
                return self._cache[key]
        data = self._provider.get_ohlcv(symbol, interval=interval, period=period)
        if data:
            with self._lock:
                self._cache[key] = data
        return data

    def get_intraday(self, symbol: str, interval: str = "15m", period: str = "5d") -> Any:
        key = (symbol, interval, period)
        with self._lock:
            if key in self._cache:
                return self._cache[key]
        data = self._provider.get_intraday(symbol, interval=interval, period=period)
        if data:
            with self._lock:
                self._cache[key] = data
        return data

    def get_historical(self, symbol: str, interval: str = "1d", period: str = "3mo") -> Any:
        key = (symbol, interval, period)
        with self._lock:
            if key in self._cache:
                return self._cache[key]
        data = self._provider.get_historical(symbol, interval=interval, period=period)
        if data:
            with self._lock:
                self._cache[key] = data
        return data

    def get_history(self, symbol: str, interval: str = "1d", period: str = "3mo") -> Any:
        key = (symbol, interval, period)
        with self._lock:
            if key in self._cache:
                return self._cache[key]
        data = self._provider.get_history(symbol, interval=interval, period=period)
        if data:
            with self._lock:
                self._cache[key] = data
        return data

    def __getattr__(self, name: str) -> Any:
        return getattr(self._provider, name)


class IntradayScanResultList(list):
    """
    Canonical list subclass that encapsulates elite picks while exposing full scan payload
    and verified underlying candle metadata. Ensures 100% backward compatibility with
    list-expecting UI/widgets and dict-expecting API endpoints and consistency tests.
    """
    def __init__(self, items: Optional[List[Dict[str, Any]]] = None, payload: Optional[Dict[str, Any]] = None):
        super().__init__(items or [])
        self.payload = dict(payload) if payload else {}
        self.latest_candle_timestamp = self.payload.get("latest_candle_timestamp")
        self.candle_coverage_verified = bool(self.payload.get("candle_coverage_verified", False))
        self.scanner_health = self.payload.get("scanner_health", {})

    def get(self, key: str, default: Any = None) -> Any:
        if key == "qualified_results":
            return list(self)
        if key in self.payload:
            return self.payload[key]
        return default

    def __getitem__(self, key):
        if isinstance(key, str):
            if key == "qualified_results":
                return list(self)
            if key in self.payload:
                return self.payload[key]
            raise KeyError(key)
        return super().__getitem__(key)

    def __contains__(self, item):
        if isinstance(item, str) and item in self.payload:
            return True
        return super().__contains__(item)

    def to_dict(self) -> Dict[str, Any]:
        d = dict(self.payload)
        d["qualified_results"] = list(self)
        return d

# Monkey-patches removed - native pipeline logic handles type extraction cleanly now.

logger = logging.getLogger("IntradayScannerService")

# ═══════════════════════════════════════════════════════════════════════════════
# F&O SPECIFIC THRESHOLDS - ADAPTIVE & REALISTIC FOR INTRADAY
# ═══════════════════════════════════════════════════════════════════════════════
FNO_BUY_THRESHOLD = 55.0           # Realistic threshold (55)
FNO_MIN_ADX = 18.0                 # Realistic ADX for 5m candles
FNO_MIN_CONFIDENCE = 60.0          # Realistic confidence
FNO_MIN_VOLUME_RATIO = 1.2         # Realistic volume ratio
FNO_MIN_RR_RATIO = 1.2             # Realistic RR
FNO_MIN_LIQUIDITY = 1000           # Realistic liquidity threshold


class FNOFilterEngine:
    """
    NEW: Dedicated F&O filtering engine for high-quality signals.
    Ensures only strong setups are shown for options trading.
    """

    @staticmethod
    def validate_for_fno(result: Dict[str, Any]) -> tuple[bool, str]:
        """
        Validate if a signal meets F&O trading criteria with OI/PCR data.
        """
        score = safe_float(result.get("Score", 0), 0)
        confidence = safe_float(result.get("Confidence", 0), 0)
        adx = safe_float(result.get("ADX", result.get("adx_value", 0)), 0)
        volume = safe_int(result.get("Volume", 0), 0)
        rr_str = str(result.get("Risk Reward", "1:1"))

        # Parse risk-reward
        try:
            rr = float(rr_str.replace("1:", "").replace("+", ""))
        except:
            rr = 1.0

        # Check 1: Score
        if score < FNO_BUY_THRESHOLD:
            return False, f"Score {score:.1f} < {FNO_BUY_THRESHOLD} (too weak)"

        # Check 2: ADX
        if adx < FNO_MIN_ADX:
            return False, f"ADX {adx:.1f} < {FNO_MIN_ADX} (trend too weak)"

        # Check 3: Confidence
        if confidence < FNO_MIN_CONFIDENCE:
            return False, f"Confidence {confidence:.1f}% < {FNO_MIN_CONFIDENCE}% (engines disagree)"

        # Check 4: Volume
        if volume < FNO_MIN_LIQUIDITY:
            return False, f"Volume {volume:,} < {FNO_MIN_LIQUIDITY:,} (low liquidity)"

        # Check 5: Risk-Reward
        if rr < FNO_MIN_RR_RATIO:
            return False, f"RR 1:{rr:.1f} < 1:{FNO_MIN_RR_RATIO} (poor reward)"

        # Check 6: OI Change (conviction check)
        # NOTE: Skip this check if Paytm is unavailable (oi_change will be 0)
        # A value of 0 means no data, not actually zero OI change
        oi_change = safe_float(result.get("OI Change %", None), None)
        if oi_change is not None and oi_change != 0 and abs(oi_change) < 3:
            return False, f"OI Change {oi_change:.1f}% < 3% (no fresh buildup)"

        # NEW Check 7: PCR Contrarian Filter
        pcr = safe_float(result.get("PCR", 1.0), 1.0)
        signal = str(result.get("Signal", ""))

        if "BUY" in signal and pcr > 1.3:
            return False, f"PCR {pcr:.2f} > 1.3 (extreme bearish, avoid BUY)"

        if "SELL" in signal and pcr < 0.7:
            return False, f"PCR {pcr:.2f} < 0.7 (extreme bullish, avoid SELL)"

        return True, "PASSED"

    @staticmethod
    def calculate_grade(score: float, confidence: float, adx: float, rr: float,
                       pcr: float = 1.0, oi_change: float = 0) -> str:
        """Calculate signal grade for F&O."""
        points = 0

        if score >= 80: points += 3
        elif score >= 70: points += 2
        elif score >= 60: points += 1

        if confidence >= 90: points += 3
        elif confidence >= 80: points += 2
        elif confidence >= 70: points += 1

        if adx >= 40: points += 2
        elif adx >= 30: points += 1

        if rr >= 2.0: points += 2
        elif rr >= 1.5: points += 1

        # F&O bonus points
        if abs(oi_change) >= 10: points += 2
        elif abs(oi_change) >= 5: points += 1

        if 0.8 <= pcr <= 1.2: points += 1

        if points >= 9: return "★★★★★ ELITE"
        elif points >= 7: return "★★★★ STRONG"
        elif points >= 5: return "★★★ GOOD"
        elif points >= 3: return "★★ MODERATE"
        else: return "★ WEAK"


class IntradayScannerService:
    def __init__(self, market_data_manager: Optional[Any] = None):
        self.config = AppConfig()
        self.config.load()
        self.market_data_manager = market_data_manager
        
        # Instantiate core engines for the pipeline
        self.engines = {
            "trend": TrendEngine(),
            "momentum": MomentumEngine(),
            "structure": StructureEngine(),
            "relative_strength": RelativeStrengthEngine(),
            "sector_rotation": SectorRotationEngine(),
            "adaptive_strategy": AdaptiveStrategyEngine.get_instance() if hasattr(AdaptiveStrategyEngine, 'get_instance') else AdaptiveStrategyEngine(),
            "master_ai": MasterAIDecisionEngine()
        }
        self.pipeline = MasterSignalPipeline(self.engines)
        
        self.intraday_engine = IntradayEngine()
        self.lock_engine = TradeLockEngine()
        self.validation_engine = InstitutionalValidationEngine()
        self.execution_center = TradeExecutionCenter()
        self.last_results = []
        self.last_full_results = []
        self.last_health = None
        self.last_cache_payload = None
        self.is_scanning = False
        
        # NEW: F&O Filter Engine
        self.fno_filter = FNOFilterEngine()

    @staticmethod
    def normalize_intraday_symbol(raw_symbol: Any) -> str:
        """Normalize symbol case, whitespace, and exchange prefix while preserving .NS/.BO distinction."""
        if not isinstance(raw_symbol, str):
            return ""
        sym = raw_symbol.strip().upper()
        if not sym:
            return ""
        if sym.startswith(("NSE:", "BSE:")):
            sym = sym[4:].strip()
        return sym

    @classmethod
    def deduplicate_stock_list(cls, items: Optional[List[Any]]) -> List[Any]:
        """Deterministically deduplicate Stock/dict/str entries by normalized symbol, preserving first occurrence."""
        if not items:
            return []
        seen = set()
        deduped: List[Any] = []
        for item in items:
            if isinstance(item, dict):
                raw_sym = item.get("symbol")
            elif hasattr(item, "symbol"):
                raw_sym = getattr(item, "symbol", None)
            elif isinstance(item, str):
                raw_sym = item
            else:
                continue
            key = cls.normalize_intraday_symbol(raw_sym)
            if not key or key in seen:
                continue
            seen.add(key)
            deduped.append(item)
        return deduped

    def get_health(self) -> Dict[str, Any]:
        """Expose current health dictionary for Intraday scanner (mirroring SwingScannerService)."""
        return dict(self.last_health) if getattr(self, "last_health", None) else {
            "cache_status": "UNKNOWN",
            "data_feed_status": "DISCONNECTED",
            "api_status": "OFFLINE",
            "latest_candle_timestamp": None,
            "candle_coverage_verified": False
        }
        
    def _get_market_trend(self, manager) -> str:
        try:
            min_candles = _resolve_min_candles_intraday()
            ohlcv = manager.get_history("^NSEI", "5m", "2d")
            if ohlcv and len(ohlcv) >= min_candles:
                import pandas as pd
                df = pd.DataFrame([{'High': c.high, 'Low': c.low, 'Close': c.close, 'Volume': c.volume} for c in ohlcv])
                df['Typical_Price'] = (df['High'] + df['Low'] + df['Close']) / 3
                vwap = (df['Typical_Price'] * df['Volume']).cumsum() / df['Volume'].cumsum()
                if df['Close'].iloc[-1] > vwap.iloc[-1]:
                    return "BULLISH"
                else:
                    return "BEARISH"
        except Exception as e:
            logger.warning(f"Market trend calculation failed: {e}")
        return "NEUTRAL"

    def execute_intraday_scan(
        self,
        timeframe: str = "5m",
        progress_callback=None,
        *,
        market_data_manager: Optional[Any] = None,
        index: str = "All",
        exchange: str = "NSE",
        symbols: Optional[Sequence[str]] = None,
    ) -> List[Dict[str, Any]]:
        if not isinstance(exchange, str):
            raise ValueError(f"Invalid exchange type: '{type(exchange).__name__}'. Supported exchanges are 'NSE' and 'BSE'.")
        norm_exchange = exchange.strip().upper()
        if norm_exchange not in ("NSE", "BSE"):
            raise ValueError(f"Unsupported exchange '{exchange}'. Supported exchanges are 'NSE' and 'BSE'.")

        if not isinstance(index, str):
            raise ValueError(f"Invalid index type: '{type(index).__name__}'. Supported indices are 'All', 'Nifty 50', and 'Nifty Bank'.")
        _index_map = {
            "all": "All",
            "nifty 50": "Nifty 50",
            "nifty bank": "Nifty Bank",
        }
        norm_index = _index_map.get(index.strip().lower())
        if norm_index is None:
            raise ValueError(f"Unsupported index '{index}'. Supported indices are 'All', 'Nifty 50', and 'Nifty Bank'.")

        if norm_exchange == "BSE" and norm_index != "All":
            raise ValueError(f"Unsupported index '{index}' for BSE exchange. BSE supports only index='All'.")

        validated_subset_keys: Optional[List[str]] = None
        if symbols is not None:
            if isinstance(symbols, (str, bytes, dict)) or not isinstance(symbols, (list, tuple, set)):
                raise ValueError("symbols must be a list, tuple, or set of symbol strings.")
            if norm_exchange != "NSE":
                raise ValueError("Controlled F&O symbol subset is only supported for NSE exchange.")
            deduped_keys: List[str] = []
            seen_keys = set()
            for raw_sym in symbols:
                norm_sym = self.normalize_intraday_symbol(raw_sym)
                if not norm_sym:
                    raise ValueError("symbols must not contain empty or non-string entries.")
                if norm_sym.endswith(".BO"):
                    raise ValueError(f"Symbol '{raw_sym}' is outside the NSE F&O universe.")
                canon_key = norm_sym if norm_sym.endswith(".NS") else f"{norm_sym}.NS"
                if canon_key not in seen_keys:
                    seen_keys.add(canon_key)
                    deduped_keys.append(canon_key)
            if not deduped_keys:
                raise ValueError("symbols subset must contain at least 1 valid F&O symbol.")
            if len(deduped_keys) > 5:
                raise ValueError(f"Controlled symbol subset supports at most 5 symbols (got {len(deduped_keys)}).")

            fno_universe = get_fno_symbols()
            if not fno_universe:
                raise ValueError("Empty universe returned from get_fno_symbols()")
            fno_by_symbol = {}
            for item in fno_universe:
                raw_item_sym = self.normalize_intraday_symbol(item.get("symbol"))
                if raw_item_sym:
                    canon_item_sym = raw_item_sym if raw_item_sym.endswith(".NS") else f"{raw_item_sym}.NS"
                    fno_by_symbol[canon_item_sym] = item
            missing_syms = [s for s in deduped_keys if s not in fno_by_symbol]
            if missing_syms:
                raise ValueError(f"Symbols outside configured F&O universe: {missing_syms}")
            validated_subset_keys = [fno_by_symbol[s] for s in deduped_keys]

        # Validate optional non-default universe helpers before starting scan
        bse_loader = _resolve_optional_universe_loader("get_bse_symbols", "BSE") if norm_exchange == "BSE" else None
        n50_loader = _resolve_optional_universe_loader("get_nifty50_symbols", "Nifty 50") if norm_index == "Nifty 50" else None
        nbank_loader = _resolve_optional_universe_loader("get_nifty_bank_symbols", "Nifty Bank") if norm_index == "Nifty Bank" else None

        start_time = time.time()
        self.is_scanning = True
        observed_candle_timestamps: Dict[str, str] = {}
        observed_timeframes: Dict[str, str] = {}
        observed_provenance: Dict[Tuple[str, str], Dict[str, Any]] = {}
        logger.info(f"Scan Started: Intraday Scanner (exchange={norm_exchange}, index={norm_index}, timeframe={timeframe})")
        
        try:
            # 1. Setup
            from market.paytm_provider import PaytmMoneyProvider
            from market.market_data_manager import MarketDataManager
            
            manager = market_data_manager or getattr(self, "market_data_manager", None)
            if manager is None:
                manager = MarketDataManager(config=self.config)
            market_provider = getattr(manager, 'market_provider', None) or getattr(self.config, 'market_provider', getattr(self.config, 'data_provider', 'yahoo'))
            manager.connect()
            data_provider = _IntradayMarketDataCacheWrapper(manager)
            yahoo_provider = getattr(manager, "yahoo", None)
            initial_yahoo_stats = (
                dict(yahoo_provider.stats)
                if yahoo_provider is not None and isinstance(getattr(yahoo_provider, "stats", None), dict)
                else None
            )
            initial_yahoo_cache_keys = (
                set(yahoo_provider._cache.keys())
                if yahoo_provider is not None and isinstance(getattr(yahoo_provider, "_cache", None), dict)
                else None
            )
            _raw_init_ohlcv = getattr(data_provider, "last_ohlcv_status", {})
            initial_ohlcv_status = (
                {k: copy.deepcopy(v) for k, v in _raw_init_ohlcv.items() if isinstance(v, dict)}
                if isinstance(_raw_init_ohlcv, dict)
                else {}
            )
            _raw_init_prov = getattr(data_provider, "ohlcv_provenance_by_key", {})
            initial_ohlcv_provenance = (
                {k: copy.deepcopy(v) for k, v in _raw_init_prov.items() if isinstance(v, dict)}
                if isinstance(_raw_init_prov, dict)
                else {}
            )
            live_quote_fetched_count = 0
            
            logger.info(f"Provider Class: {type(data_provider).__name__}")
            logger.info(f"Market Provider: {market_provider}")
            logger.info(f"Connected: {data_provider.is_connected()}")
            logger.info("-" * 50)
            
            # 2. Get Universe (Exchange & Index Routing)
            if validated_subset_keys is not None:
                logger.info(f"Fetching Controlled Symbol Subset ({len(validated_subset_keys)} F&O symbols)...")
                universe_data = validated_subset_keys
                stock_list = [
                    Stock(
                        symbol=item["symbol"],
                        company_name=item["symbol"],
                        sector=item.get("sector", "N/A"),
                        is_fno=True,
                        is_nifty50=False,
                    )
                    for item in universe_data
                ]
            elif norm_exchange == "BSE":
                logger.info("Fetching Symbol Universe (BSE All)...")
                bse_symbols_raw = bse_loader()
                if not bse_symbols_raw:
                    raise ValueError("Empty universe returned from get_bse_symbols()")
                universe_data = [
                    {
                        "symbol": sym if sym.endswith(".BO") else f"{sym}.BO",
                        "sector": "BSE",
                        "mcap": "Unknown",
                    }
                    for sym in bse_symbols_raw
                    if sym and not sym.endswith(".NS")
                ]
                stock_list = [
                    Stock(
                        symbol=item["symbol"],
                        company_name=item["symbol"],
                        sector=item.get("sector", "BSE"),
                        is_fno=False,
                        is_nifty50=False,
                    )
                    for item in universe_data
                ]
            elif norm_index == "Nifty 50":
                logger.info("Fetching Symbol Universe (NSE NIFTY 50)...")
                universe_data = n50_loader()
                if not universe_data:
                    raise ValueError("Empty universe returned from get_nifty50_symbols()")
                fno_symbol_set = {item["symbol"] for item in get_fno_symbols()}
                stock_list = [
                    Stock(
                        symbol=item["symbol"],
                        company_name=item["symbol"],
                        sector=item.get("sector", "N/A"),
                        is_fno=(item["symbol"] in fno_symbol_set),
                        is_nifty50=True,
                    )
                    for item in universe_data
                ]
            elif norm_index == "Nifty Bank":
                logger.info("Fetching Symbol Universe (NSE NIFTY Bank)...")
                universe_data = nbank_loader()
                if not universe_data:
                    raise ValueError("Empty universe returned from get_nifty_bank_symbols()")
                fno_symbol_set = {item["symbol"] for item in get_fno_symbols()}
                stock_list = [
                    Stock(
                        symbol=item["symbol"],
                        company_name=item["symbol"],
                        sector=item.get("sector", "N/A"),
                        is_fno=(item["symbol"] in fno_symbol_set),
                        is_nifty50=False,
                    )
                    for item in universe_data
                ]
            else:
                logger.info("Fetching Symbol Universe (F&O Only)...")
                universe_data = get_fno_symbols()
                if not universe_data:
                    raise ValueError("Empty universe returned from get_fno_symbols()")
                stock_list = [
                    Stock(
                        symbol=item["symbol"],
                        company_name=item["symbol"],
                        sector=item.get("sector", "N/A"),
                        is_fno=True,
                        is_nifty50=False,
                    )
                    for item in universe_data
                ]

            stock_list = self.deduplicate_stock_list(stock_list)
            total_universe_val = len(stock_list)

            score_engine = ScoreEngine()
            
            import pandas as pd
            class SectorEngineDataProviderWrapper:
                def __init__(self, provider):
                    self._provider = provider
                def get_ohlcv(self, symbol, interval="1d", period="3mo"):
                    data = self._provider.get_ohlcv(symbol, interval, period)
                    if not data:
                        return pd.DataFrame()
                    rows = []
                    for item in data:
                        if hasattr(item, 'close'):
                            rows.append({'Close': item.close, 'Open': item.open, 'High': item.high, 'Low': item.low, 'Volume': getattr(item, 'volume', 0)})
                        elif isinstance(item, dict):
                            rows.append({'Close': item.get('close', item.get('Close')), 'Open': item.get('open', item.get('Open')), 'High': item.get('high', item.get('High')), 'Low': item.get('low', item.get('Low')), 'Volume': item.get('volume', item.get('Volume', 0))})
                    return pd.DataFrame(rows)
                def __getattr__(self, name):
                    return getattr(self._provider, name)
            
            sector_rotation_service = SectorEngine(SectorEngineDataProviderWrapper(data_provider))
            scanner = ScannerEngine(
                data_provider=data_provider,
                trend_engine=self.engines["trend"],
                momentum_engine=self.engines["momentum"],
                structure_engine=self.engines["structure"],
                score_engine=score_engine,
                sector_engine=sector_rotation_service,
                relative_strength_engine=self.engines["relative_strength"]
            )
            scanner.paytm_provider = getattr(data_provider, 'paytm', None)
            
            if progress_callback:
                progress_callback(20)

            # STEP 136: Bulk pre-cache 5m/5d and 15m/5d data on shared manager to prime provider cache
            symbols_to_precache = [s.symbol for s in stock_list if getattr(s, "symbol", None)]
            if symbols_to_precache and hasattr(manager, "pre_cache"):
                logger.info(f"Initiating bulk pre-cache for {len(symbols_to_precache)} symbols across 5m and 15m timeframes...")
                for tf, period in [("5m", "5d"), ("15m", "5d")]:
                    try:
                        logger.info(f"Pre-caching intraday universe for timeframe={tf}, period={period}")
                        manager.pre_cache(symbols_to_precache, interval=tf, period=period)
                    except Exception as e:
                        logger.error(f"Bulk pre-cache failed unexpectedly for timeframe={tf}, period={period}: {e}")

            # STEP 146: Bulk pre-cache 1wk/1y data via central MarketDataManager gateway
            if symbols_to_precache and hasattr(manager, "pre_cache"):
                try:
                    logger.info(f"Pre-caching weekly universe (1wk/1y) for {len(symbols_to_precache)} symbols via MarketDataManager gateway...")
                    manager.pre_cache(symbols_to_precache, interval="1wk", period="1y")
                except Exception as e:
                    logger.warning(f"Bulk pre-cache failed for 1wk/1y (falling back to per-candidate fetch): {e}")

            # 3. Use Shared Scanner Engine
            raw_results = scanner.scan_market(
                stock_list, 
                mode="INTRADAY", 
                progress_callback=lambda idx, tot: progress_callback(20 + int(idx/tot * 50)) if progress_callback else None
            )
            
            if progress_callback:
                progress_callback(80)

            # STEP 132: Populate in-memory timeframe cache onto ScanResult candidates to prevent redundant fetches
            if hasattr(data_provider, "_cache"):
                with getattr(data_provider, "_lock", threading.Lock()):
                    cache_snapshot = dict(data_provider._cache)
                for cand_r in raw_results:
                    cand_sym = getattr(cand_r, 'symbol', None)
                    if cand_sym:
                        if (cand_sym, "5m", "5d") in cache_snapshot and not getattr(cand_r, 'ohlcv_5m', None):
                            setattr(cand_r, 'ohlcv_5m', cache_snapshot[(cand_sym, "5m", "5d")])
                            if not getattr(cand_r, 'ohlcv_intra', None):
                                setattr(cand_r, 'ohlcv_intra', cache_snapshot[(cand_sym, "5m", "5d")])
                        if (cand_sym, "15m", "5d") in cache_snapshot and not getattr(cand_r, 'ohlcv_15m', None):
                            setattr(cand_r, 'ohlcv_15m', cache_snapshot[(cand_sym, "15m", "5d")])
                        if (cand_sym, "1h", "1mo") in cache_snapshot and not getattr(cand_r, 'ohlcv_1h', None):
                            setattr(cand_r, 'ohlcv_1h', cache_snapshot[(cand_sym, "1h", "1mo")])
                
            # Bulk pre-cache 1d/1mo data before per-symbol IntradayEngine loop to avoid sequential individual fetches
            daily_symbols = [r.symbol for r in raw_results if getattr(r, "symbol", None)]
            if daily_symbols and hasattr(manager, "pre_cache"):
                try:
                    logger.info(
                        f"Pre-caching daily universe (1d/1mo) for {len(daily_symbols)} symbols via MarketDataManager gateway..."
                    )
                    manager.pre_cache(daily_symbols, interval="1d", period="1mo")
                except Exception as e:
                    logger.warning(f"Bulk pre-cache failed for 1d/1mo (falling back to per-candidate fetch): {e}")

            processed_results = []
            pipeline_rejected_records: List[Dict[str, Any]] = []
            wait_records: List[Dict[str, Any]] = []
            loop_error_records: List[Dict[str, Any]] = []
            symbol_dispositions: Dict[str, str] = {}
            total = len(raw_results)
            completed = 0
            
            for r in raw_results:
                symbol = r.symbol
                orig_sig_upper = getattr(r.signal, 'value', str(r.signal)).upper()
                decision_str = getattr(r.signal, 'value', str(r.signal))
                watch_reason = None
                
                try:
                    # 3.5. Evaluate with IntradayEngine (Sprint 81A Integration)
                    if decision_str not in ["WAIT", "NO_DATA", "EXCLUDED"]:
                        try:
                            # STEP 132: Reuse existing timeframe data from ScanResult / data_provider cache
                            ohlcv_intra = _resolve_reusable_timeframe(
                                result=r,
                                target_timeframe="5m",
                                cache_key=(symbol, "5m", "5d"),
                                cache_provider=data_provider,
                                fallback_fn=lambda: manager.get_history(symbol, interval="5m", period="5d")
                            )
                            if ohlcv_intra and hasattr(ohlcv_intra[-1], 'timestamp'):
                                parsed_intra_ts = _normalize_candle_timestamp(ohlcv_intra[-1].timestamp)
                                if parsed_intra_ts:
                                    observed_candle_timestamps[symbol] = parsed_intra_ts
                                    observed_timeframes[symbol] = "5m"
                                    intra_prov = getattr(ohlcv_intra, "provenance", None)
                                    if isinstance(intra_prov, dict) and intra_prov:
                                        observed_provenance[(symbol, "5m")] = dict(intra_prov)

                            ohlcv_15m = _resolve_reusable_timeframe(
                                result=r,
                                target_timeframe="15m",
                                cache_key=(symbol, "15m", "5d"),
                                cache_provider=data_provider,
                                fallback_fn=lambda: manager.get_history(symbol, interval="15m", period="5d")
                            )
                            if (
                                str(timeframe or "").strip().lower() == "15m"
                                and symbol not in observed_candle_timestamps
                                and ohlcv_15m
                                and hasattr(ohlcv_15m[-1], "timestamp")
                            ):
                                parsed_15m_ts = _normalize_candle_timestamp(ohlcv_15m[-1].timestamp)
                                if parsed_15m_ts:
                                    observed_candle_timestamps[symbol] = parsed_15m_ts
                                    observed_timeframes[symbol] = "15m"
                                    m15_prov = getattr(ohlcv_15m, "provenance", None)
                                    if isinstance(m15_prov, dict) and m15_prov:
                                        observed_provenance[(symbol, "15m")] = dict(m15_prov)

                            ohlcv_1h = _resolve_reusable_timeframe(
                                result=r,
                                target_timeframe="1h",
                                cache_key=(symbol, "1h", "1mo"),
                                cache_provider=data_provider,
                                fallback_fn=lambda: manager.get_history(symbol, interval="1h", period="1mo")
                            )

                            # 1d is genuinely absent from ScanResult in INTRADAY mode; strictly reject weekly substitution
                            ohlcv_1d = _resolve_reusable_timeframe(
                                result=r,
                                target_timeframe="1d",
                                cache_key=(symbol, "1d", "1mo"),
                                cache_provider=data_provider,
                                fallback_fn=lambda: manager.get_history(symbol, interval="1d", period="1mo"),
                                reject_mismatched=True
                            )
                            
                            trend_result = getattr(r, 'trend_direction', "NEUTRAL")
                            
                            ie_res = self.intraday_engine.evaluate(
                                symbol=symbol,
                                ohlcv_intra=ohlcv_intra or [],
                                ohlcv_15m=ohlcv_15m or [],
                                ohlcv_1h=ohlcv_1h or [],
                                ohlcv_1d=ohlcv_1d or [],
                                market_trend=trend_result
                            )
                            
                            if ie_res.get("status") == "WAIT" or ie_res.get("signal") == "WAIT":
                                decision_str = "WAIT"
                                ie_reason = str(ie_res.get("reason") or "")
                                watch_eligible_reasons = {
                                    "Weak Trend (Mixed HTF)": "Mixed HTF (15m/1h)",
                                    "No Valid Breakout (PDH/Donchian)": "Awaiting Breakout",
                                    "No Valid Breakdown (PDL/Donchian)": "Awaiting Breakdown",
                                }
                                if ie_reason in watch_eligible_reasons and orig_sig_upper not in ("WAIT", "NO_DATA", "EXCLUDED"):
                                    raw_score = safe_int(getattr(r, "adjusted_score", getattr(r, "total_score", 50)), 50)
                                    if "SELL" in orig_sig_upper:
                                        dir_score = 100 - raw_score
                                    elif orig_sig_upper == "WATCH":
                                        dir_score = max(raw_score, 100 - raw_score)
                                    else:
                                        dir_score = raw_score
                                    raw_conf = safe_float(getattr(r, "confidence", 0.0), 0.0)
                                    if dir_score >= 60 and raw_conf >= 55:
                                        decision_str = "WATCH"
                                        watch_reason = watch_eligible_reasons[ie_reason]
                            elif "signal" in ie_res and ie_res["signal"] not in ["WAIT", "NO_DATA"]:
                                decision_str = ie_res["signal"]
                            else:
                                decision_str = getattr(r.signal, 'value', str(r.signal))
                        except Exception as e:
                            logger.error(f"IntradayEngine evaluation failed for {symbol}: {e}")
                            decision_str = getattr(r.signal, 'value', str(r.signal))

                    if decision_str in ["NO_DATA", "EXCLUDED"]:
                        logger.info(f"IntradayEngine REJECTED {symbol} ({decision_str})")
                        pipeline_rejected_records.append({
                            "symbol": symbol,
                            "stage": "IntradayEngine",
                            "reason": f"IntradayEngine returned {decision_str}",
                            "original_signal": getattr(r.signal, 'value', str(r.signal)),
                            "pipeline_status": decision_str,
                        })
                        symbol_dispositions[symbol] = "PIPELINE_REJECTED"
                        completed += 1
                        continue

                    if decision_str == "WAIT":
                        wait_records.append({
                            "symbol": symbol,
                            "stage": "IntradayEngine",
                            "reason": "Explicit WAIT preserved from IntradayEngine",
                            "original_signal": getattr(r.signal, 'value', str(r.signal)),
                        })
                        symbol_dispositions[symbol] = "WAIT"
                        completed += 1
                        continue

                    try:
                        price = manager.get_live_price(symbol)
                    except Exception:
                        price = 0.0
                    if price <= 0:
                        price = getattr(r, 'price', 0.0)

                    try:
                        quote_res = manager.get_live_quote(symbol)
                        if isinstance(quote_res, dict) and quote_res:
                            live_quote_fetched_count += 1
                        volume = quote_res.get('volume', 0.0) if isinstance(quote_res, dict) else 0.0
                    except Exception:
                        volume = 0.0
                    if volume <= 0:
                        volume = getattr(r, 'volume', 0.0)

                    engine_score = getattr(r, "adjusted_score", getattr(r, "total_score", 50))
                    score = safe_int(engine_score, 50)
                    bullish_score = score

                    pipeline_decision = decision_str
                    if decision_str == "WATCH":
                        pipeline_decision = (
                            "SELL"
                            if ("SELL" in orig_sig_upper or (orig_sig_upper == "WATCH" and bullish_score < 50))
                            else "BUY"
                        )

                    # 4. Refine with Master Signal Pipeline
                    pipeline_res = self.pipeline.run(
                        symbol=symbol,
                        price=price,
                        decision=pipeline_decision,
                        confidence=safe_float(getattr(r, 'confidence', 80.0), 80.0),
                        trend={"score": getattr(r, 'trend_score', 50.0)},
                        momentum={"score": getattr(r, 'momentum_score', 50.0)},
                        structure={"score": getattr(r, 'structure_score', 50.0)},
                        volume={"score": getattr(r, 'volume_score', 50.0)},
                        risk={"score": getattr(r, 'risk_score', 50.0)},
                        relative_strength={"score": getattr(r, 'relative_strength_score', 50.0)},
                        adx={"score": getattr(r, 'adx_value', 0.0)},
                        avwap={"position": getattr(r, 'avwap_status', "Neutral")},
                        mtf_data=getattr(r, 'mtf_data', None)
                    )
                    
                    # Normalization Layer before Elite Selection
                    if (
                        decision_str in ["SELL", "STRONG_SELL"]
                        or (decision_str == "WATCH" and ("SELL" in orig_sig_upper or (orig_sig_upper == "WATCH" and bullish_score < 50)))
                    ):
                        score = 100 - bullish_score
                        
                    confidence = safe_float(pipeline_res.get("calibrated_confidence", getattr(r, "confidence", 80.0)), 80.0)
                    
                    entry = safe_float(pipeline_res.get("recommended_entry", 0.0), 0.0)
                    sl = safe_float(pipeline_res.get("stop_loss", 0.0), 0.0)
                    t1 = safe_float(pipeline_res.get("target_1", 0.0), 0.0)
                    t2 = safe_float(pipeline_res.get("target_2", 0.0), 0.0)

                    if entry == 0.0 or sl == 0.0 or t1 == 0.0:
                        invalid_fields = []
                        if entry == 0.0: invalid_fields.append("Entry")
                        if sl == 0.0: invalid_fields.append("Stop Loss")
                        if t1 == 0.0: invalid_fields.append("Target 1")
                        rej_reason = pipeline_res.get("execution_reason") or f"Invalid trade levels ({', '.join(invalid_fields)})"
                        pipeline_rejected_records.append({
                            "symbol": symbol,
                            "stage": "MasterSignalPipeline",
                            "reason": str(rej_reason),
                            "original_signal": decision_str,
                            "pipeline_status": pipeline_res.get("status", "REJECTED"),
                        })
                        symbol_dispositions[symbol] = "PIPELINE_REJECTED"
                        completed += 1
                        continue
                    rr = pipeline_res.get("risk_reward", 2.0)
                    
                    sector = getattr(r, "sector", "Unknown")

                    # Extract F&O data from ScanResult
                    fno_metrics = {
                        "oi_change_pct": getattr(r, "oi_change_pct", 0),
                        "pcr": getattr(r, "pcr", 1.0),
                        "max_pain": getattr(r, "max_pain", 0),
                        "total_oi": getattr(r, "total_oi", 0),
                        "fno_bias": getattr(r, "fno_bias", "NEUTRAL")
                    }
                    if not sector or sector == "N/A":
                        sector = "Unknown"
                        
                    # 5. Institutional Validation Engine
                    fs_res = pipeline_res.get("report")
                    if fs_res is not None:
                        if hasattr(fs_res, "to_dict"):
                            fs_dict = fs_res.to_dict()
                        elif hasattr(fs_res, "status"):
                            fs_dict = {"status": fs_res.status}
                        elif isinstance(fs_res, dict):
                            fs_dict = fs_res
                        else:
                            fs_dict = {"status": "APPROVED"}
                    else:
                        fs_dict = {"status": "APPROVED"}
                        
                    val_input = InstitutionalValidationInput(
                        false_signal_result=fs_dict,
                        mtf_result={"status": pipeline_res.get("status") or "APPROVED", "score": 100.0},
                        entry_result={"entry_score": safe_float(pipeline_res.get("entry_score"), 100.0)},
                        exit_result={"exit_action": pipeline_res.get("exit_action") or "HOLD", "exit_confidence": confidence},
                        walk_forward_result={"status": "APPROVED"},
                        ranking_result={"status": "APPROVED"},
                        confidence_result={"confidence": confidence, "status": "APPROVED"},
                        performance_result={"status": "APPROVED"}
                    )
                    self.validation_engine.validate_all_modules(val_input)
                    
                    # 6. Trade Execution Center
                    req = ExecutionRequest(
                        symbol=symbol,
                        action=decision_str if decision_str in ["BUY", "SELL"] else "BUY",
                        quantity=10,
                        entry_price=entry,
                        stop_loss=sl,
                        target_1=t1,
                        target_2=t2,
                        target_3=t2,
                        confidence=confidence,
                        position_size_factor=1.0,
                        strategy_name="INTRADAY",
                        timestamp=datetime.now().isoformat()
                    )
                    self.execution_center.validate_request(req)
                    self.execution_center.perform_risk_check(req)
                    self.execution_center.perform_validation_check(req)
                    
                    # Apply F&O Filter
                    adx_val = safe_float(getattr(r, 'adx_value', 0.0), 0.0)
                    oi_change_pct = fno_metrics.get("oi_change_pct", None)  # None = Paytm unavailable
                    is_valid, filter_reason = self.fno_filter.validate_for_fno({
                        "Symbol": symbol,
                        "Score": score,
                        "Confidence": confidence,
                        "ADX": adx_val,
                        "Volume": volume,
                        "Risk Reward": f"1:{round(rr, 1)}" if isinstance(rr, (int, float)) else str(rr),
                        "OI Change %": oi_change_pct,
                        "PCR": fno_metrics.get("pcr", 1.0),
                        "Signal": decision_str
                    })

                    if not is_valid:
                        logger.info(f"F&O FILTER REJECTED {symbol}: {filter_reason}")
                        decision_str = "WATCH"
                        
                    processed_results.append({
                        "Symbol": symbol,
                        "Company": symbol.replace(".NS", "").replace(".BO", ""),
                        "Sector": sector,
                        "Price": round(price, 2),
                        "Signal": decision_str,
                        "Score": score,
                        "Raw Score": bullish_score,
                        "Confidence": round(confidence, 1),
                        "Trend": getattr(r, 'trend_direction', 'NEUTRAL'),
                        "Entry": round(entry, 2),
                        "Stop Loss": round(sl, 2),
                        "Target 1": round(t1, 2),
                        "Target 2": round(t2, 2),
                        "Risk Reward": f"1:{round(rr, 1)}" if isinstance(rr, (int, float)) else str(rr),
                        "Volume": int(volume),
                        "OI": fno_metrics.get("total_oi", 0),
                        "OI Change %": fno_metrics.get("oi_change_pct", 0),
                        "PCR": fno_metrics.get("pcr", 1.0),
                        "Max Pain": fno_metrics.get("max_pain", 0),
                        "F&O Bias": fno_metrics.get("fno_bias", "NEUTRAL"),
                        "Watch Reason": watch_reason or "",
                        "Timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    })

                    # Calculate F&O Grade
                    grade = self.fno_filter.calculate_grade(score, confidence, adx_val, rr,
                                                            pcr=fno_metrics.get("pcr", 1.0),
                                                            oi_change=fno_metrics.get("oi_change_pct", 0) or 0)

                except Exception as e:
                    logger.error(f"Error evaluating symbol {symbol}: {e}")
                    loop_error_records.append({
                        "symbol": symbol,
                        "stage": "IntradayEvaluation",
                        "reason": str(e),
                    })
                    symbol_dispositions[symbol] = "ERROR"
                    
                completed += 1
                if progress_callback:
                    progress_callback(80 + int((completed / total) * 15))
                    
            self.last_full_results = processed_results
            
            # --- STAGE 2: ELITE SELECTION ENGINE & PRECISION ENTRY ENGINE ---
            from core.elite_selection_engine import EliteSelectionEngine
            from core.precision_entry_engine import PrecisionEntryEngine
            ese = EliteSelectionEngine()
            pee = PrecisionEntryEngine()
            
            elite_candidates = []
            for res in processed_results:
                sym = res.get("Symbol", "")
                elite_res = ese.evaluate(dict(res)) # pass copy so full export is untouched
                if elite_res is not None:
                    pee_res = pee.evaluate(elite_res)
                    if pee_res is not None:
                        # Map the new fields to UI columns for display
                        pee_res["Score"] = pee_res.get("Trade Quality Index", res["Score"])
                        pee_res["Trend"] = pee_res.get("Trade Grade", "")
                        pee_res["Risk Reward"] = f"{pee_res.get('Risk Grade', '')} | {res.get('Risk Reward', '')}"
                        entry_dec = pee_res.get("Entry Decision", "ENTER NOW")
                        pee_res["Entry Decision"] = entry_dec
                        pee_res["entry_decision"] = entry_dec
                        canonical_sig = str(res.get("Signal", "BUY")).upper()
                        pee_res["Signal"] = canonical_sig
                        pee_res["signal"] = canonical_sig
                        pee_res["Confidence"] = pee_res.get("Entry Score", 0)
                        pee_res["Timestamp"] = f"{res.get('Timestamp', '')} | Hold: {pee_res.get('Expected Holding Time', '')}"
                        reason_txt = pee_res.get("Reason Selected", "")
                        if res.get("Watch Reason"):
                            reason_txt = f"[{res['Watch Reason']}] {reason_txt}"
                            pee_res["Reason Selected"] = reason_txt
                        pee_res["Company"] = f"{res.get('Company', '')} - {reason_txt}"
                        elite_candidates.append(pee_res)
                    else:
                        pipeline_rejected_records.append({
                            "symbol": sym,
                            "stage": "PrecisionEntryEngine",
                            "reason": "Rejected by PrecisionEntryEngine",
                            "original_signal": res.get("Signal", "WATCH"),
                            "pipeline_status": "REJECTED",
                        })
                        symbol_dispositions[sym] = "PIPELINE_REJECTED"
                else:
                    pipeline_rejected_records.append({
                        "symbol": sym,
                        "stage": "EliteSelectionEngine",
                        "reason": "Rejected by EliteSelectionEngine",
                        "original_signal": res.get("Signal", "WATCH"),
                        "pipeline_status": "REJECTED",
                    })
                    symbol_dispositions[sym] = "PIPELINE_REJECTED"
                    
            buys = [res for res in elite_candidates if str(res.get("Signal", "")).upper() in ["BUY", "STRONG_BUY", "INSTITUTIONAL_BUY"]]
            watches = [res for res in elite_candidates if str(res.get("Signal", "")).upper() == "WATCH"]
            sells = [res for res in elite_candidates if str(res.get("Signal", "")).upper() in ["SELL", "STRONG_SELL", "INSTITUTIONAL_SELL"]]

            buys.sort(key=lambda x: float(x.get("Score", 0)), reverse=True)
            watches.sort(key=lambda x: float(x.get("Score", 0)), reverse=True)
            sells.sort(key=lambda x: float(x.get("Score", 0)), reverse=True)

            pre_cap_buy_count = len(buys)
            pre_cap_watch_count = len(watches)
            pre_cap_sell_count = len(sells)

            selected_buys = buys[:10]
            selected_watches = watches[:10]
            selected_sells = sells[:10]
            elite_picks = selected_buys + selected_watches + selected_sells

            rank_limited_candidates = buys[10:] + watches[10:] + sells[10:]
            rank_limited_count = len(rank_limited_candidates)

            for x in selected_buys:
                symbol_dispositions[x.get("Symbol", "")] = "ELITE_BUY"
            for x in selected_watches:
                symbol_dispositions[x.get("Symbol", "")] = "ELITE_WATCH"
            for x in selected_sells:
                symbol_dispositions[x.get("Symbol", "")] = "ELITE_SELL"
            for x in rank_limited_candidates:
                symbol_dispositions[x.get("Symbol", "")] = "RANK_LIMITED"

            elite_buy_count = len(selected_buys)
            elite_watch_count = len(selected_watches)
            elite_sell_count = len(selected_sells)
            wait_count = len(wait_records)
            pipeline_rejected_count = len(pipeline_rejected_records)
            
            self.last_results = elite_picks
            exec_time = time.time() - start_time
            logger.info(
                f"Scan Completed: Intraday Scanner. Processed {len(processed_results)} assets. "
                f"Elite Picks: {len(elite_picks)} (BUY={elite_buy_count}, WATCH={elite_watch_count}, SELL={elite_sell_count}), "
                f"Rank-Limited: {rank_limited_count}, WAIT: {wait_count}, Pipeline-Rejected: {pipeline_rejected_count}. "
                f"Exec time: {exec_time:.2f}s"
            )

            # --- STAGE 3: UNDERLYING INTRADAY CANDLE METADATA EXTRACTION (STEP 69 / STEP T5.5.5.5) ---
            from core.signal_orchestrator import SignalOrchestrator
            _canon_fn = SignalOrchestrator.canonical_symbol_key

            last_ohlcv_status = getattr(data_provider, 'last_ohlcv_status', {})
            ohlcv_provenance_by_key = getattr(data_provider, 'ohlcv_provenance_by_key', {})
            candle_timestamps: Dict[str, str] = {}
            canon_timeframes: Dict[str, str] = {}
            canon_provenance: Dict[Tuple[str, str], Dict[str, Any]] = {}
            ambiguous_canon_keys: set = set()

            for raw_sym, ts_val in observed_candle_timestamps.items():
                ck = _canon_fn(raw_sym)
                if not ck:
                    continue
                if ck in candle_timestamps and candle_timestamps[ck] != ts_val:
                    ambiguous_canon_keys.add(ck)
                else:
                    candle_timestamps[ck] = ts_val
                tf_val = observed_timeframes.get(raw_sym)
                if tf_val:
                    canon_timeframes[ck] = tf_val
                    req_prov = observed_provenance.get((raw_sym, tf_val))
                    if isinstance(req_prov, dict):
                        canon_provenance[(ck, tf_val)] = req_prov

            norm_req_tf = str(timeframe or "").strip().lower()

            if isinstance(last_ohlcv_status, dict):
                for sym, meta_item in last_ohlcv_status.items():
                    if isinstance(meta_item, dict):
                        ck = _canon_fn(sym)
                        if not ck or ck in ambiguous_canon_keys:
                            continue
                        # Ignore stale last_ohlcv_status entries for Angel One timestamp extraction
                        # (_resolve_symbol_provenance rejects unchanged entries uniformly for all providers)
                        if str(market_provider or "").strip().lower() == "angel" and initial_ohlcv_status.get(sym) == meta_item:
                            continue
                        meta_iv = str(meta_item.get("interval") or "").strip().lower()
                        if meta_iv and norm_req_tf and meta_iv != norm_req_tf:
                            continue
                        raw_ts = meta_item.get("newest_candle_timestamp")
                        parsed_ts = _normalize_candle_timestamp(raw_ts)
                        if parsed_ts and ck not in candle_timestamps:
                            candle_timestamps[ck] = parsed_ts

            for r in raw_results:
                sym = getattr(r, 'symbol', None)
                ck = _canon_fn(sym)
                if ck and ck not in ambiguous_canon_keys and ck not in candle_timestamps:
                    raw_c_ts = getattr(r, 'candle_timestamp', None) or getattr(r, 'newest_candle_timestamp', None)
                    parsed_ts = _normalize_candle_timestamp(raw_c_ts)
                    if parsed_ts:
                        candle_timestamps[ck] = parsed_ts
                        r_tf = getattr(r, 'timeframe', None) or getattr(r, 'interval', None)
                        if isinstance(r_tf, str) and r_tf.strip():
                            canon_timeframes[ck] = r_tf.strip().lower()

            for bad_ck in ambiguous_canon_keys:
                candle_timestamps.pop(bad_ck, None)
                canon_timeframes.pop(bad_ck, None)

            latest_candle_ts = max(candle_timestamps.values()) if candle_timestamps else None

            # Strict per-symbol metadata isolation: NEVER fall back to scan-wide latest_candle_ts
            # or another symbol's timestamp/timeframe/provider (STEP T5.5.5.5).
            _verified_open_providers = ("paytm", "yahoo")

            def _resolve_symbol_provenance(
                raw_sym_key: str,
                has_own_ts: bool,
                sym_tf: Optional[str] = None,
            ) -> Tuple[Optional[str], Optional[str]]:
                if not has_own_ts:
                    return None, None
                ck = _canon_fn(raw_sym_key)
                if not ck or ck in ambiguous_canon_keys:
                    return None, None

                norm_tf_key = str(sym_tf or norm_req_tf or "").strip().lower()
                stale_entry_rejected = False

                # 1. Exact request-level provenance tied to the OHLCV list consumed for (ck, sym_tf)
                if norm_tf_key and (ck, norm_tf_key) in canon_provenance:
                    req_prov = canon_provenance[(ck, norm_tf_key)]
                    prov_canon = req_prov.get("canonical_symbol")
                    prov_iv = str(req_prov.get("interval") or "").strip().lower()
                    if (not prov_canon or prov_canon == ck) and (not prov_iv or prov_iv == norm_tf_key):
                        prov_str = str(req_prov.get("provider") or "").strip()
                        if prov_str:
                            prov_lower = prov_str.lower()
                            if "angel" in prov_lower:
                                return prov_str, None
                            if any(tok in prov_lower for tok in _verified_open_providers):
                                return prov_str, "open"
                            return prov_str, None

                # 2. Per-(canonical_symbol, interval) provenance registry (ignore unchanged pre-scan entries)
                if norm_tf_key and isinstance(ohlcv_provenance_by_key, dict):
                    reg_item = ohlcv_provenance_by_key.get((ck, norm_tf_key))
                    if isinstance(reg_item, dict):
                        if initial_ohlcv_provenance.get((ck, norm_tf_key)) == reg_item:
                            stale_entry_rejected = True
                        else:
                            prov_str = str(reg_item.get("provider") or "").strip()
                            if prov_str:
                                prov_lower = prov_str.lower()
                                if "angel" in prov_lower:
                                    return prov_str, None
                                if any(tok in prov_lower for tok in _verified_open_providers):
                                    return prov_str, "open"
                                return prov_str, None

                # 3. Legacy last_ohlcv_status fallback (uniformly reject unchanged pre-scan entries for ALL providers)
                meta_item = None
                matched_key = None
                if isinstance(last_ohlcv_status, dict):
                    # Exact key or canonical match only (never strip .BO/.NS into a colliding bare key)
                    if raw_sym_key in last_ohlcv_status:
                        matched_key = raw_sym_key
                        meta_item = last_ohlcv_status.get(raw_sym_key)
                    elif ck in last_ohlcv_status:
                        matched_key = ck
                        meta_item = last_ohlcv_status.get(ck)
                    elif ck.endswith(".NS"):
                        bare = ck[:-3]
                        cand_meta = last_ohlcv_status.get(bare)
                        if isinstance(cand_meta, dict):
                            matched_key = bare
                            meta_item = cand_meta
                    if isinstance(meta_item, dict):
                        prev_meta = (
                            initial_ohlcv_status.get(matched_key)
                            or initial_ohlcv_status.get(raw_sym_key)
                            or initial_ohlcv_status.get(ck)
                        )
                        if prev_meta == meta_item:
                            meta_item = None
                            stale_entry_rejected = True
                        else:
                            meta_iv = str(meta_item.get("interval") or "").strip().lower()
                            if meta_iv and norm_tf_key and meta_iv != norm_tf_key:
                                meta_item = None
                                stale_entry_rejected = True

                if isinstance(meta_item, dict) and meta_item.get("provider"):
                    prov_str = str(meta_item.get("provider", "")).strip()
                    prov_lower = prov_str.lower()
                    if "angel" in prov_lower:
                        return prov_str, None
                    if any(tok in prov_lower for tok in _verified_open_providers):
                        return prov_str, "open"
                    return prov_str, None

                if stale_entry_rejected:
                    return "UNKNOWN", None

                if norm_exchange == "BSE" or ck.endswith(".BO"):
                    return "YahooFinance", "open"

                mp_raw = str(market_provider or "").strip()
                mp_lower = mp_raw.lower()
                if any(tok in mp_lower for tok in _verified_open_providers):
                    return ("PaytmMoney" if "paytm" in mp_lower else "YahooFinance"), "open"
                return (mp_raw or "UNKNOWN"), None

            scan_ts_types: set = set()
            for res_item in (*processed_results, *elite_picks):
                if not isinstance(res_item, dict):
                    continue
                res_sym = str(res_item.get("Symbol", "")).strip()
                ck = _canon_fn(res_sym)
                if not ck or ck in ambiguous_canon_keys:
                    continue

                sym_c_ts = candle_timestamps.get(ck)
                sym_tf = None
                if sym_c_ts:
                    res_item["candle_timestamp"] = sym_c_ts
                    sym_tf = canon_timeframes.get(ck) or (norm_req_tf if norm_req_tf else None)
                    if sym_tf:
                        res_item["timeframe"] = sym_tf

                sym_prov, sym_ts_type = _resolve_symbol_provenance(res_sym, has_own_ts=bool(sym_c_ts), sym_tf=sym_tf)
                if sym_prov:
                    res_item["provider"] = sym_prov
                if sym_ts_type:
                    res_item["candle_timestamp_type"] = sym_ts_type
                    scan_ts_types.add(sym_ts_type)

            scan_candle_ts_type = next(iter(scan_ts_types)) if len(scan_ts_types) == 1 else None

            # Truthful provider attribution
            fb_count = sum(1 for s in last_ohlcv_status.values() if isinstance(s, dict) and s.get("fallback_used")) if isinstance(last_ohlcv_status, dict) else 0
            paytm_p = getattr(data_provider, 'paytm', None)
            data_feed_conn = getattr(data_provider, 'is_connected', lambda: True)()
            paytm_connected = bool(paytm_p and getattr(paytm_p, 'is_connected', lambda: False)())
            if paytm_connected:
                if fb_count > 0:
                    primary_provider_label = "Paytm Money + Yahoo Finance (Fallback)"
                    secondary_provider_label = "Yahoo Finance (Intraday Fallback)"
                    provider_mode = "HYBRID_FALLBACK"
                    candle_provenance = "HYBRID_FALLBACK"
                else:
                    primary_provider_label = "Paytm Money (Live)"
                    secondary_provider_label = "Yahoo Finance (Standby)"
                    provider_mode = "PAYTM_PRIMARY"
                    candle_provenance = "PAYTM_LIVE"
                quote_provenance = "QUOTE_FETCHED" if live_quote_fetched_count > 0 else "NOT_FETCHED"
            else:
                secondary_provider_label = "Paytm Money (Standby)"
                provider_mode = "YAHOO_PRIMARY"
                final_stats = getattr(yahoo_provider, "stats", None) if yahoo_provider is not None else None
                final_cache = getattr(yahoo_provider, "_cache", None) if yahoo_provider is not None else None
                if isinstance(initial_yahoo_stats, dict) and isinstance(final_stats, dict):
                    cache_hits_delta = max(0, int(final_stats.get("cache_hits", 0)) - int(initial_yahoo_stats.get("cache_hits", 0)))
                    downloads_delta = max(0, int(final_stats.get("successful_downloads", 0)) - int(initial_yahoo_stats.get("successful_downloads", 0)))
                    new_cache_keys = (
                        len(set(final_cache.keys()) - initial_yahoo_cache_keys)
                        if isinstance(initial_yahoo_cache_keys, set) and isinstance(final_cache, dict)
                        else 0
                    )
                    if downloads_delta > 0 or new_cache_keys > 0:
                        primary_provider_label = "Yahoo Finance (Fetched Historical)"
                        candle_provenance = "YAHOO_FETCHED_HISTORICAL"
                    elif cache_hits_delta > 0:
                        # Honest cached label: YahooFinanceProvider does not expose per-request RAM vs disk origin.
                        primary_provider_label = "Yahoo Finance (Cached Historical)"
                        candle_provenance = "YAHOO_CACHED_HISTORICAL"
                    else:
                        primary_provider_label = "Yahoo Finance (Provenance Unknown)"
                        candle_provenance = "UNKNOWN"
                else:
                    primary_provider_label = "Yahoo Finance (Provenance Unknown)"
                    candle_provenance = "UNKNOWN"
                quote_provenance = "QUOTE_PROVENANCE_UNVERIFIED" if live_quote_fetched_count > 0 else "NOT_FETCHED"

            scan_stats = getattr(scanner, "last_scan_stats", None)
            if isinstance(scan_stats, dict) and ("no_data" in scan_stats or "errors" in scan_stats):
                no_data_count = max(0, safe_int(scan_stats.get("no_data", 0), 0))
                scanner_error_count = max(0, safe_int(scan_stats.get("errors", 0), 0))
                total_scanned_val = len(raw_results) - len(loop_error_records)
            else:
                # Fallback for test mocks that do not populate ScannerEngine.last_scan_stats
                total_scanned_val = len(raw_results) - len(loop_error_records)
                no_data_count = max(0, total_universe_val - len(raw_results))
                scanner_error_count = 0

            error_count = scanner_error_count + len(loop_error_records)

            scanner_health = {
                "data_feed_status": "CONNECTED" if data_feed_conn else "DISCONNECTED",
                "primary_provider": primary_provider_label,
                "secondary_provider": secondary_provider_label,
                "provider_mode": provider_mode,
                "data_provenance": candle_provenance,
                "candle_provenance": candle_provenance,
                "quote_provenance": quote_provenance,
                "requested_interval": timeframe,
                "cache_status": "COMPLETED",
                "latest_candle_timestamp": latest_candle_ts,
                "candle_timestamp_type": scan_candle_ts_type,
                "candle_coverage_verified": False,
                "candles_observed_count": len(candle_timestamps),
                "total_universe": total_universe_val,
                "api_status": "ONLINE" if data_feed_conn else "OFFLINE",
                "latency_ms": round(exec_time * 1000, 1),
                "failures_count": error_count,
                "retries_count": 0
            }
            self.last_health = scanner_health

            cache_payload = {
                "total_universe": total_universe_val,
                "total_scanned": total_scanned_val,
                "qualified_count": len(elite_picks),
                "elite_buy_count": elite_buy_count,
                "elite_watch_count": elite_watch_count,
                "elite_sell_count": elite_sell_count,
                "pre_cap_buy_count": pre_cap_buy_count,
                "pre_cap_watch_count": pre_cap_watch_count,
                "pre_cap_sell_count": pre_cap_sell_count,
                "rank_limited_count": rank_limited_count,
                "pipeline_rejected_count": pipeline_rejected_count,
                "pipeline_rejected_records": pipeline_rejected_records,
                "filter_rejected_count": pipeline_rejected_count,
                "no_data_count": no_data_count,
                "buy_count": elite_buy_count,
                "watch_count": elite_watch_count,
                "sell_count": elite_sell_count,
                "rejected_count": pipeline_rejected_count + no_data_count,
                "wait_count": wait_count,
                "wait_records": wait_records,
                "error_count": error_count,
                "symbol_dispositions": symbol_dispositions,
                "market_quality": "HIGH",
                "exec_time": exec_time,
                "rejection_analytics": {},
                "pipeline_stages": [],
                "scanner_health": scanner_health,
                "latest_candle_timestamp": latest_candle_ts,
                "candle_timestamp_type": scan_candle_ts_type,
                "candle_coverage_verified": False,
                "candles_observed_count": len(candle_timestamps),
                "market_summary": {},
                "performance_metrics": {
                    "total_execution_sec": round(exec_time, 2),
                    "memory_mb": 0.0,
                    "cpu_usage_pct": 0.0
                },
                "provider_statistics": getattr(data_provider, "provider_statistics", {}),
                "qualified_results": elite_picks,
                "cache_timestamp": time.time(),
                "requested_interval": timeframe,
                "primary_provider": primary_provider_label
            }
            self.last_cache_payload = cache_payload

            result_wrapper = IntradayScanResultList(elite_picks, payload=cache_payload)
            self.last_results = result_wrapper

            if progress_callback:
                progress_callback(100)
                
            return result_wrapper
            
        except Exception as e:
            err_msg = f"Scanner Failed: {str(e)}"
            logger.error(err_msg)
            if progress_callback:
                progress_callback(100)
            raise Exception(err_msg)
        finally:
            self.is_scanning = False

    def export_csv(self, results: List[Dict[str, Any]], filepath: str) -> str:
        try:
            export_data = getattr(self, "last_full_results", results)
            if not export_data:
                return ""
            dir_name = os.path.dirname(filepath)
            if dir_name:
                os.makedirs(dir_name, exist_ok=True)
            keys = export_data[0].keys()
            with open(filepath, 'w', newline='') as f:
                writer = csv.DictWriter(f, fieldnames=keys)
                writer.writeheader()
                writer.writerows(export_data)
            logger.info(f"Export CSV successful to {filepath}")
            return filepath
        except Exception as e:
            logger.error(f"Export CSV failed: {e}")
            return ""

    def export_excel(self, results: List[Dict[str, Any]], filepath: str) -> str:
        try:
            export_data = getattr(self, "last_full_results", results)
            if not export_data:
                return ""
            dir_name = os.path.dirname(filepath)
            if dir_name:
                os.makedirs(dir_name, exist_ok=True)
            try:
                import pandas as pd
                pd.DataFrame(export_data).to_excel(filepath, index=False)
            except Exception:
                # Fallback to CSV style write renamed to .xlsx
                with open(filepath, 'w', newline='') as f:
                    writer = csv.DictWriter(f, fieldnames=export_data[0].keys())
                    writer.writeheader()
                    writer.writerows(export_data)
            logger.info(f"Export Excel successful to {filepath}")
            return filepath
        except Exception as e:
            logger.error(f"Export Excel failed: {e}")
            return ""

    def export_json(self, results: List[Dict[str, Any]], filepath: str) -> str:
        try:
            export_data = getattr(self, "last_full_results", results)
            if not export_data:
                return ""
            dir_name = os.path.dirname(filepath)
            if dir_name:
                os.makedirs(dir_name, exist_ok=True)
            with open(filepath, 'w') as f:
                json.dump(export_data, f, indent=4)
            logger.info(f"Export JSON successful to {filepath}")
            return filepath
        except Exception as e:
            logger.error(f"Export JSON failed: {e}")
            return ""
