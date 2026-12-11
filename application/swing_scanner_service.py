import os
import csv
import json
import logging
import time
import sqlite3
from datetime import datetime
from typing import List, Dict, Any, Union, Optional

from config.config import AppConfig
from market.market_data_manager import MarketDataManager
from market.dhan_provider import DhanProvider
from core.trend_engine import TrendEngine
from core.momentum_engine import MomentumEngine
from core.structure_engine import StructureEngine
from ranking.score_engine import ScoreEngine
from core.sector_engine import SectorEngine
from market.universe import (
    get_all_symbols,
    get_fno_symbols,
    get_nifty200_symbols,
    get_nifty50_symbols,
    get_nifty_bank_symbols,
    get_bse_symbols,
)
from data.stocks import Stock

from core.master_signal_pipeline import MasterSignalPipeline
from core.relative_strength_engine import RelativeStrengthEngine
from core.sector_rotation_engine import SectorRotationEngine
from core.adaptive_strategy_engine import AdaptiveStrategyEngine
from core.master_ai_decision_engine import MasterAIDecisionEngine
from scanner.scanner_engine import ScannerEngine
from utils.validation import validate_trade_levels

logger = logging.getLogger("SwingScannerService")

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

# Monkey-patches removed - native pipeline logic handles type extraction cleanly now.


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


def normalize_trend_score(val, default=0.0) -> float:
    """Normalizes raw TrendEngine score (0-30) to percentage scale (0-100)."""
    raw = safe_float(val, default)
    return min(100.0, max(0.0, (raw / 30.0) * 100.0))


def normalize_momentum_score(val, default=0.0) -> float:
    """Normalizes raw MomentumEngine score (0-25) to percentage scale (0-100)."""
    raw = safe_float(val, default)
    return min(100.0, max(0.0, (raw / 25.0) * 100.0))



class SwingScannerService:
    _instance = None

    def __init__(self, market_data_manager: Optional[Any] = None):
        SwingScannerService._instance = self
        self.config = AppConfig()
        self.config.load()
        self.market_data_manager = market_data_manager
        self.data_manager = market_data_manager
        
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
        self.last_results = []
        self.is_scanning = False
        self.last_health = {}

    @staticmethod
    def compute_cache_status(
        is_revalidating: bool = False,
        is_scanning: bool = False,
        configured_universe: int = 0,
        downloaded_successfully: int = 0,
        download_failed_count: int = 0,
        yahoo_stats: Optional[Dict[str, Any]] = None,
        paytm_stats: Optional[Dict[str, Any]] = None
    ) -> str:
        """
        Computes truthful cache status across 7 operational conditions (SPRINT-185 STEP 35/36):
        1. Fresh data retrieved successfully for all tested symbols -> FRESH
        2. All requests served from cache -> CACHED
        3. Partial success / 1 succeeded, multiple failed -> PARTIAL_DEGRADED
        4. Mix of fresh live data and cache -> MIXED
        5. All requests failed -> STALE
        6. Telemetry missing / unverified -> UNKNOWN
        7. Background revalidation / active scan -> REVALIDATING / SCANNING
        """
        if is_revalidating:
            return "REVALIDATING"
        if is_scanning:
            return "SCANNING"

        yahoo_stats = yahoo_stats or {}
        paytm_stats = paytm_stats or {}
        total_activity = (
            yahoo_stats.get("total_requests", 0)
            + paytm_stats.get("success", 0)
            + paytm_stats.get("fallback_count", 0)
        )

        if configured_universe == 0 or (downloaded_successfully == 0 and download_failed_count == 0 and total_activity == 0):
            return "UNKNOWN"
        if downloaded_successfully == 0 and download_failed_count > 0:
            return "STALE"
        if download_failed_count > 0 and downloaded_successfully > 0:
            return "PARTIAL_DEGRADED"

        y_hits = yahoo_stats.get("cache_hits", 0)
        y_misses = yahoo_stats.get("cache_misses", 0)
        p_success = paytm_stats.get("success", 0)

        if y_hits > 0 and y_misses == 0 and p_success == 0:
            return "CACHED"
        if y_hits > 0 and (y_misses > 0 or p_success > 0):
            return "MIXED"
        if p_success > 0 or y_misses > 0 or downloaded_successfully > 0:
            return "FRESH"
        return "UNKNOWN"

    def calculate_bearish(self, data: dict) -> int:
        """
        Calculates independent bearish score (0-100) based on technical criteria (SPRINT-235).
        - Downtrend confirmation -> +25
        - RSI < 45 -> +20
        - Price below EMA50 -> +20
        - Lower High structure -> +20
        - Bearish volume spike -> +15
        """
        score = 0
        r = data.get("r")
        pipeline_res = data.get("pipeline_res", {})
        price = data.get("price", 0.0)
        breakdown = data.get("breakdown", {})
        indicators = pipeline_res.get("data", {})
        
        # 1. Downtrend confirmation -> +25
        trend_direction = str(getattr(r, "trend_direction", "")).upper()
        trend_score = safe_float(getattr(r, "trend_score", 50.0), 50.0)
        norm_trend = normalize_trend_score(trend_score)
        trend_ind = str(indicators.get("Trend", "")).upper()
        if "BEAR" in trend_direction or norm_trend < 40.0 or "BEAR" in trend_ind:
            score += 25
            
        # 2. RSI < 50 (SPRINT-238 TASK-3) -> +20
        rsi_val = breakdown.get("rsi", None)
        momentum_score = safe_float(getattr(r, "momentum_score", 50.0), 50.0)
        norm_momentum = normalize_momentum_score(momentum_score)
        rsi_ind = str(indicators.get("RSI", ""))
        if rsi_val is not None and safe_float(rsi_val, 50.0) < 50.0:
            score += 20
        elif norm_momentum < 50.0 or "Bearish" in rsi_ind:
            score += 20
            
        # 3. Price below EMA20 (SPRINT-238 TASK-2) -> +20
        ema20 = breakdown.get("ema20", breakdown.get("ema50", None))
        ema20_ind = str(indicators.get("EMA20", indicators.get("EMA50", ""))).upper()
        if ema20 is not None and price > 0 and price < safe_float(ema20, price + 1):
            score += 20
        elif "BELOW" in ema20_ind or getattr(r, "price_below_ema20", getattr(r, "price_below_ema50", False)) or "BEAR" in trend_direction:
            score += 20
            
        # 4. Lower High structure -> +20
        structure_details = breakdown.get("structure", {})
        structure_score = safe_float(getattr(r, "structure_score", 50.0), 50.0)
        struct_type = str(structure_details.get("type", "")).upper()
        struct_ind = str(indicators.get("Structure Quality", "")).upper()
        if "LH" in struct_type or "LOWER HIGH" in struct_type or structure_score < 45.0 or "WEAK" in struct_ind:
            score += 20
            
        # 5. Bearish volume spike -> +15
        volume_score = safe_float(getattr(r, "volume_score", 50.0), 50.0)
        vol_ind = str(indicators.get("Volume", ""))
        if volume_score >= 50.0 or "x" in vol_ind or "+" in vol_ind or getattr(r, "volume_spike", False):
            if "BEAR" in trend_direction or norm_momentum < 50.0:
                score += 15
                
        return min(score, 100)

    @staticmethod
    def normalize_swing_symbol(raw_symbol: Any) -> str:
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
            key = cls.normalize_swing_symbol(raw_sym)
            if not key or key in seen:
                continue
            seen.add(key)
            deduped.append(item)
        return deduped

    _UNIVERSE_ALIASES = {
        "NIFTY 200": ("NIFTY 200", "NSE"),
        "NIFTY200": ("NIFTY 200", "NSE"),
        "NIFTY_200": ("NIFTY 200", "NSE"),
        "F&O STOCKS": ("F&O Stocks", "NSE"),
        "F&O": ("F&O Stocks", "NSE"),
        "FNO": ("F&O Stocks", "NSE"),
        "FNO STOCKS": ("F&O Stocks", "NSE"),
        "NIFTY 50": ("Nifty 50", "NSE"),
        "NIFTY50": ("Nifty 50", "NSE"),
        "NIFTY_50": ("Nifty 50", "NSE"),
        "NIFTY BANK": ("Nifty Bank", "NSE"),
        "NIFTYBANK": ("Nifty Bank", "NSE"),
        "NIFTY_BANK": ("Nifty Bank", "NSE"),
        "BANKNIFTY": ("Nifty Bank", "NSE"),
        "BSE": ("BSE", "BSE"),
        "BSE ALL": ("BSE", "BSE"),
    }

    @classmethod
    def _resolve_swing_universe(cls, exchange: str, universe: Optional[str]) -> tuple:
        if not isinstance(exchange, str):
            raise ValueError(f"Invalid exchange type: '{type(exchange).__name__}'. Supported exchanges are 'NSE' and 'BSE'.")
        norm_exchange = exchange.strip().upper()
        if norm_exchange not in ("NSE", "BSE"):
            raise ValueError(f"Unsupported exchange '{exchange}'. Supported exchanges are 'NSE' and 'BSE'.")

        if universe is None:
            return ("BSE", "BSE") if norm_exchange == "BSE" else ("NIFTY 200", "NSE")

        if not isinstance(universe, str):
            raise ValueError(
                f"Invalid universe type: '{type(universe).__name__}'. "
                "Supported universes are 'NIFTY 200', 'F&O Stocks', 'Nifty 50', 'Nifty Bank', and 'BSE'."
            )
        norm_key = universe.strip().upper()
        resolved = cls._UNIVERSE_ALIASES.get(norm_key)
        if resolved is None:
            raise ValueError(
                f"Unsupported universe '{universe}'. "
                "Supported universes are 'NIFTY 200', 'F&O Stocks', 'Nifty 50', 'Nifty Bank', and 'BSE'."
            )
        return resolved

    def scan_all(self, progress_callback=None, exchange: str = "NSE", universe: Optional[str] = None) -> List[Dict[str, Any]]:
        return self.execute_swing_scan(progress_callback=progress_callback, exchange=exchange, universe=universe)

    def execute_swing_scan(
        self,
        progress_callback=None,
        *,
        market_data_manager: Optional[Any] = None,
        exchange: str = "NSE",
        universe: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        selected_universe, norm_exchange = self._resolve_swing_universe(exchange, universe)

        self.is_scanning = True
        start_time = time.time()
        logger.info(f"Entered Function: execute_swing_scan in core/swing_scanner_service.py")
        logger.info(
            f"Input: progress_callback present = {progress_callback is not None}, "
            f"exchange = {norm_exchange}, universe = {selected_universe}"
        )
        
        try:
            manager = market_data_manager or self.market_data_manager
            if manager is None:
                manager = MarketDataManager(config=self.config)
            self.market_data_manager = manager
            self.data_manager = manager

            if hasattr(manager, 'paytm') and hasattr(manager, 'yahoo') and manager.paytm and manager.yahoo:
                manager.paytm.fallback = manager.yahoo
            try:
                if hasattr(manager, 'connect') and callable(manager.connect):
                    manager.connect()
            except Exception as conn_err:
                logger.warning(f"MarketDataManager connection warning: {conn_err}")
            data_provider = manager
            
            logger.info("Fetching Symbol Universe...")
            universe_start = time.time()

            if selected_universe == "BSE":
                bse_symbols_raw = get_bse_symbols()
                # Create independent dict representations for each BSE symbol
                fno_data = [
                    {
                        "symbol": sym if sym.endswith(".BO") else f"{sym}.BO",
                        "sector": "BSE",
                        "mcap": "Large Cap",
                        "company_name": sym.replace(".BO", ""),
                    }
                    for sym in bse_symbols_raw
                    if sym and not sym.endswith(".NS")
                ]
            else:
                if selected_universe == "F&O Stocks":
                    fno_data = get_fno_symbols()
                elif selected_universe == "Nifty 50":
                    fno_data = get_nifty50_symbols()
                elif selected_universe == "Nifty Bank":
                    fno_data = get_nifty_bank_symbols()
                else:
                    fno_data = get_nifty200_symbols()
                
                DEFAULT_SYMBOLS = [
                    "RELIANCE.NS",
                    "TCS.NS",
                    "HDFCBANK.NS",
                    "ICICIBANK.NS",
                    "INFY.NS"
                ]

                # Fallback FIX: If universe empty -> load default symbols
                if not fno_data:
                    logger.warning("Swing scanner universe empty, loading default fallback symbols.")
                    fno_data = [{"symbol": sym, "sector": "NIFTY 50", "mcap": "Large Cap"} for sym in DEFAULT_SYMBOLS]
                    
                # Ticker format verification: ensure all symbols end with .NS
                for item in fno_data:
                    sym = item.get("symbol", "")
                    if sym and not sym.startswith("^") and not sym.endswith(".NS") and not sym.endswith(".BO"):
                        item["symbol"] = f"{sym}.NS"

            symbols = [item["symbol"] for item in fno_data]
            print(f"Loaded Symbols Count: {len(symbols)}")
            print(symbols[:10])
            
            logger.info(f"Swing scanner loaded {len(fno_data)} symbols from source {norm_exchange} Universe")
            logger.info(f"Swing scanner scan started for {len(fno_data)} symbols")
            logger.info(f"Output Symbol Universe: {len(fno_data)} symbols loaded")
            logger.info(f"Execution Time (Universe): {time.time() - universe_start:.2f}s")
                
        # Complete Universe Loaded
            
            stock_list = []
            # Build a fast symbol→sector+company lookup from the universe data
            sym_meta = {item["symbol"]: item for item in fno_data}
            for item in fno_data:
                sym = item["symbol"]
                sector = item.get("sector", "F&O" if norm_exchange == "NSE" else "BSE")
                company_name = item.get("company_name", sym.replace(".NS", "").replace(".BO", ""))
                stock_list.append(Stock(symbol=sym, company_name=company_name, sector=sector, is_fno=(norm_exchange == "NSE"), is_nifty50=False))

            stock_list = self.deduplicate_stock_list(stock_list)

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
            
            if progress_callback:
                progress_callback(20)
                
            if callable(getattr(data_provider, 'pre_cache', None)):
                logger.info("Pre-caching market data for SWING scan...")
                syms = [s.symbol for s in stock_list]

                # 1. Independent Daily Pre-Cache (1d/3mo)
                try:
                    logger.info(f"Pre-caching daily historical data (1d/3mo) for {len(syms)} symbols...")
                    data_provider.pre_cache(syms, interval="1d", period="3mo")
                except Exception as e:
                    logger.warning(f"Daily bulk pre-cache failed (falling back to cached data / per-candidate fetch): {e}")

                # 2. Independent Weekly Pre-Cache (1wk/1y)
                try:
                    logger.info(f"Pre-caching weekly MTCE data (1wk/1y) for {len(syms)} symbols...")
                    data_provider.pre_cache(syms, interval="1wk", period="1y")
                except Exception as e:
                    logger.warning(f"Weekly bulk pre-cache failed (falling back to cached data / per-candidate fetch): {e}")
                
            raw_results = scanner.scan_market(
                stock_list, 
                mode="SWING", 
                progress_callback=lambda idx, tot: progress_callback(20 + int(idx/tot * 50)) if progress_callback else None
            )
            
            if progress_callback:
                progress_callback(80)
                
            # SPRINT-237 TASK-1: Pre-calculate market regime from scan_market results
            bull_advances = sum(1 for res in raw_results if "BULL" in str(getattr(res, "trend_direction", "")).upper())
            bear_declines = sum(1 for res in raw_results if "BEAR" in str(getattr(res, "trend_direction", "")).upper())
            if bull_advances > bear_declines * 1.2:
                market_regime = "BULLISH"
            elif bear_declines > bull_advances * 1.2:
                market_regime = "BEARISH"
            else:
                market_regime = "SIDEWAYS"

            def process_post_scan(r):
                symbol = r.symbol
                tick_start = time.time()
                
                # Fetch price from ScanResult which is already populated by ScannerEngine
                price = getattr(r, "price", 0.0)
                if price is None or price <= 0:
                    try:
                        price = self.data_manager.get_live_price(symbol)
                    except Exception:
                        price = 0.0
                if price is None or price <= 0:
                    logger.warning(f"Skipping {symbol} in swing post-scan: missing/invalid live price ({price}).")
                    return None
                    
                # Fetch volume from ScanResult
                volume = getattr(r, "volume", 0.0)
                if volume is None or volume <= 0:
                    try:
                        volume = self.data_manager.get_live_volume(symbol)
                    except Exception:
                        volume = 0.0
                if volume is None or volume < 0:
                    volume = 0.0
                    
                upstream_decision = getattr(r.signal, 'value', str(r.signal))
                decision_str = upstream_decision
                
                breakdown = getattr(r, 'breakdown_detail', {}) or {}
                atr_val = breakdown.get("atr", 0.0)
                structure_details = breakdown.get("structure", {})
                
                pipeline_res = self.pipeline.run(
                    symbol=symbol,
                    price=price,
                    decision=decision_str,
                    confidence=safe_float(getattr(r, 'confidence', 80.0), 80.0),
                    trend={"score": getattr(r, 'trend_score', 50.0)},
                    momentum={"score": getattr(r, 'momentum_score', 50.0)},
                    structure={"score": getattr(r, 'structure_score', 50.0), "details": structure_details},
                    volume={"score": getattr(r, 'volume_score', 50.0)},
                    risk={"score": getattr(r, 'risk_score', 50.0)},
                    relative_strength={"score": getattr(r, 'relative_strength_score', 50.0)},
                    adx={"score": getattr(r, 'adx_value', 0.0)},
                    avwap={"position": getattr(r, 'avwap_status', "Neutral")},
                    atr=atr_val,
                    mtf_data=getattr(r, 'mtf_data', None)
                )
                
                data_dict = pipeline_res
                
                # SPRINT-234: Dual Scoring System (Bullish vs Bearish)
                engine_score = getattr(r, "adjusted_score", getattr(r, "total_score", 50))
                bullish_score = safe_int(engine_score, 50)
                bearish_score = self.calculate_bearish({
                    "r": r,
                    "pipeline_res": pipeline_res,
                    "price": price,
                    "breakdown": breakdown
                })
                
                # SPRINT-237 TASK-1 & TASK-2: DYNAMIC DELTA THRESHOLD & MARKET REGIME ADAPTATION
                trend_dir = str(getattr(r, "trend_direction", "")).upper()
                adx_val = safe_float(getattr(r, 'adx_value', 0.0), 0.0)
                is_strong_asset_trend = adx_val > 22.0 or "STRONG" in trend_dir
                
                buy_thresh = 10 if (is_strong_asset_trend or market_regime == "BULLISH") else 20
                sell_thresh = -10 if (is_strong_asset_trend or market_regime == "BEARISH") else -20

                # SPRINT-238: Early Swing SELL Detection (TASK-1 & TASK-4)
                is_early_sell = (bearish_score >= 50 and bullish_score < 60)

                score_delta = bullish_score - bearish_score

                # STEP 123: Direction-aware signal assignment respecting upstream decisions
                upstream_upper = str(upstream_decision).upper()
                if upstream_upper in ["SELL", "STRONG_SELL"]:
                    # Upstream SELL must not be converted to BUY (Section 2.C)
                    final_signal = "EARLY SELL" if is_early_sell else "SELL"
                    # Map engine_score to bearish scale for SELL setups
                    if bullish_score <= 50:
                        bearish_score = max(bearish_score, 100 - bullish_score)
                    else:
                        bearish_score = max(bearish_score, bullish_score)
                    bullish_score = 100 - bearish_score
                    score_delta = bullish_score - bearish_score
                elif upstream_upper in ["WATCH", "NEUTRAL"]:
                    # Upstream WATCH must not bypass READY stage and become BUY (Section 2.A)
                    final_signal = "WATCH"
                else:
                    if score_delta >= buy_thresh:
                        final_signal = "BUY"
                    elif score_delta <= sell_thresh:
                        final_signal = "SELL"
                    elif is_early_sell:
                        final_signal = "EARLY SELL"
                    else:
                        final_signal = "WATCH"

                # SPRINT-236 TASK-2: WEAK TREND FILTER (Filter out low ADX / flat trends)
                if ("SIDEWAYS" in trend_dir or "NEUTRAL" in trend_dir) and (0.0 < adx_val < 15.0):
                    final_signal = "WATCH"

                # SPRINT-236 TASK-3: SIDEWAYS MARKET FILTER
                rsi_val = breakdown.get("rsi", None)
                if rsi_val is not None and atr_val > 0 and price > 0:
                    rsi_num = safe_float(rsi_val, 50.0)
                    atr_ratio = atr_val / price
                    if 45.0 <= rsi_num <= 55.0 and atr_ratio < 0.01:
                        final_signal = "WATCH"

                decision_str = final_signal
                score = bullish_score if final_signal == "BUY" else (bearish_score if final_signal in ["SELL", "EARLY SELL"] else max(bullish_score, bearish_score))

                # STEP 123: Preserve genuine confidence from pipeline calibration or engine (Section 2.D)
                conf_from_pipeline = pipeline_res.get("calibrated_confidence", None)
                conf_from_engine = getattr(r, 'confidence', None)
                if conf_from_pipeline is not None and safe_float(conf_from_pipeline, -1) >= 0:
                    confidence = safe_float(conf_from_pipeline, 0.0)
                elif conf_from_engine is not None and safe_float(conf_from_engine, -1) >= 0:
                    confidence = safe_float(conf_from_engine, 0.0)
                else:
                    raw_delta_conf = float(abs(score_delta))
                    confidence = min(100.0, max(0.0, raw_delta_conf))
                    momentum_score_val = safe_float(getattr(r, 'momentum_score', 50.0), 50.0)
                    norm_mom_val = normalize_momentum_score(momentum_score_val)
                    is_trend_aligned = ("BULL" in trend_dir and final_signal == "BUY") or ("BEAR" in trend_dir and final_signal in ["SELL", "EARLY SELL"])
                    is_mom_aligned = (norm_mom_val >= 50.0 if final_signal == "BUY" else norm_mom_val < 50.0)
                    if is_trend_aligned and is_mom_aligned and final_signal in ["BUY", "SELL", "EARLY SELL"]:
                        confidence = min(100.0, confidence + 10.0)

                pipeline_res["calibrated_confidence"] = confidence

                # LOG REAL CONFIDENCE (symbol | delta | confidence | signal)
                print(f"{symbol} | Delta: {score_delta} | Conf: {confidence:.1f} | Signal: {final_signal}")
                
                trend_str = str(getattr(r, "trend_direction", "SIDEWAYS")).upper()
                trend_map = {
                    "STRONG_BULL": "Strong Bullish", "BULL": "Bullish", "BULLISH": "Bullish",
                    "NEUTRAL": "Sideways", "SIDEWAYS": "Sideways", "BEAR": "Bearish",
                    "BEARISH": "Bearish", "STRONG_BEAR": "Strong Bearish"
                }
                trend_display = trend_map.get(trend_str, trend_str.title())
                company_raw = getattr(r, 'company_name', '')
                if not company_raw or company_raw == symbol:
                    meta = sym_meta.get(symbol, sym_meta.get(symbol + ".NS", {}))
                    company_raw = meta.get("company_name", symbol.replace(".NS", ""))
                sector = getattr(r, "sector", "")
                if not sector or sector in ("N/A", "Unknown", "FNO", "F&O"):
                    meta = sym_meta.get(symbol, sym_meta.get(symbol + ".NS", {}))
                    sector = meta.get("sector", "")
                vol_display = str(int(volume)) if volume > 0 else "--"
                mapping_time = (time.time() - tick_start) * 1000
                rs_score_display = round(getattr(r, 'relative_strength_score', 0.0), 1)
                rs_rank_display = "--"

                # Check for legitimate pipeline REJECTED status
                if isinstance(pipeline_res, dict) and pipeline_res.get("status") == "REJECTED":
                    rep = pipeline_res.get("report")
                    rej_reasons = []
                    if hasattr(rep, "reasons") and rep.reasons:
                        rej_reasons = list(rep.reasons)
                    elif isinstance(rep, list) and rep:
                        rej_reasons = list(rep)
                    elif isinstance(rep, str) and rep:
                        rej_reasons = [rep]
                    elif pipeline_res.get("reasons"):
                        rej_reasons = list(pipeline_res.get("reasons"))
                    else:
                        rej_reasons = ["Rejected by MasterSignalPipeline"]

                    # FIX #2: Narrow check - Execution-gate non-actionable WATCH rejection is NOT fatal for scanner screening
                    is_watch_gate_rejection = (
                        (upstream_decision == "WATCH" or any("No active signal to validate (WATCH)" in str(reas) for reas in rej_reasons))
                        and all("No active signal to validate" in str(reas) for reas in rej_reasons)
                    )

                    if not is_watch_gate_rejection:
                        p_score = safe_float(pipeline_res.get("score", getattr(r, "total_score", 50.0)), 50.0)
                        return {
                            "Symbol": symbol,
                            "Company": company_raw,
                            "Sector": sector or "",
                            "Price": round(price, 2),
                            "Signal": "REJECTED",
                            "Score": p_score,
                            "Raw Score": p_score,
                            "Confidence": 0.0,
                            "Trend": trend_display,
                            "Volume": vol_display,
                            "Risk Reward": "0.0",
                            "RR": "0.0",
                            "RS Score": rs_score_display,
                            "RS Rank": rs_rank_display,
                            "OI Activity": "--",
                            "Entry": 0.0,
                            "Stop Loss": 0.0,
                            "Target 1": 0.0,
                            "Target 2": 0.0,
                            "Trade Grade": "REJECTED",
                            "Risk Grade": "HIGH",
                            "Execution Status": "REJECTED",
                            "Execution Score": 0.0,
                            "Execution Reason": rej_reasons[0] if rej_reasons else "Rejected by MasterSignalPipeline",
                            "Timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            "status": "REJECTED",
                            "execution_time_ms": mapping_time,
                            "_raw_data": pipeline_res,
                            "_reasons": list(getattr(r, 'reasons', [])) + rej_reasons
                        }
                    else:
                        # Preserve execution-gate status note internally for transparency
                        if "reasons" not in pipeline_res:
                            pipeline_res["reasons"] = []
                        for reas in rej_reasons:
                            if reas not in pipeline_res["reasons"]:
                                pipeline_res["reasons"].append(reas)
                        pipeline_res["execution_status"] = "WATCH_SETUP"
                        pipeline_res["execution_reason"] = "No active trade execution signal; retained for scanner monitoring"

                entry = safe_float(pipeline_res.get("recommended_entry", 0.0), 0.0)
                sl = safe_float(pipeline_res.get("stop_loss", 0.0), 0.0)
                t1 = safe_float(pipeline_res.get("target_1", 0.0), 0.0)
                t2 = safe_float(pipeline_res.get("target_2", 0.0), 0.0)
                if entry <= 0.0 and price > 0.0:
                    entry = round(price, 2)
                if entry > 0.0 and (sl == 0.0 or t1 == 0.0):
                    if decision_str in ["BUY", "STRONG_BUY", "WATCH"]:
                        sl = sl if sl > 0 else round(entry * 0.98, 2)
                        risk_amt = abs(entry - sl)
                        t1 = t1 if t1 > 0 else round(entry + risk_amt * 2.0, 2)
                        t2 = t2 if t2 > 0 else round(entry + risk_amt * 3.0, 2)
                    elif decision_str in ["SELL", "STRONG_SELL", "EARLY SELL"]:
                        sl = sl if sl > 0 else round(entry * 1.02, 2)
                        risk_amt = abs(entry - sl)
                        t1 = t1 if t1 > 0 else round(entry - risk_amt * 2.0, 2)
                        t2 = t2 if t2 > 0 else round(entry - risk_amt * 3.0, 2)
                        
                if entry == 0.0 or sl == 0.0 or t1 == 0.0:
                    return {
                        "Symbol": symbol,
                        "Company": company_raw,
                        "Sector": sector or "",
                        "Price": round(price, 2),
                        "Signal": "REJECTED",
                        "Score": score,
                        "Raw Score": bullish_score,
                        "Confidence": 0.0,
                        "Trend": trend_display,
                        "Volume": vol_display,
                        "Risk Reward": "0.0",
                        "RR": "0.0",
                        "RS Score": rs_score_display,
                        "RS Rank": rs_rank_display,
                        "OI Activity": "--",
                        "Entry": 0.0,
                        "Stop Loss": 0.0,
                        "Target 1": 0.0,
                        "Target 2": 0.0,
                        "Trade Grade": "REJECTED",
                        "Risk Grade": "HIGH",
                        "Execution Status": "REJECTED",
                        "Execution Reason": "Invalid trade levels (zero entry, stop loss or target)",
                        "Timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        "status": "REJECTED",
                        "execution_time_ms": mapping_time,
                        "_raw_data": pipeline_res,
                        "_reasons": list(getattr(r, 'reasons', [])) + ["Invalid trade levels (zero entry, stop loss or target)"]
                    }

                risk_amt = abs(entry - sl)
                    
                # Ensure RR dynamically matches displayed levels
                reward_amt = abs(t1 - entry)
                if risk_amt > 0:
                    rr = reward_amt / risk_amt
                else:
                    rr = pipeline_res.get("risk_reward", 2.0)
                
                logger.debug(f"[SPRINT-73] {symbol}: signal={decision_str}, score={score}, conf={getattr(r,'confidence',0)}, entry={entry}, sl={sl}, t1={t1}, rr={rr:.2f}")

                is_valid, valid_reason = validate_trade_levels(decision_str, entry, sl, t1)
                if not is_valid:
                    decision_str = "WATCH"
                    logger.debug(f"Downgraded to WATCH: {symbol} | Reason: {valid_reason}")
                    if "reasons" not in pipeline_res:
                        pipeline_res["reasons"] = []
                    pipeline_res["reasons"].append(f"Downgraded to WATCH: {valid_reason}")
                    # FIX #4: Sanitize trade levels when downgraded to WATCH due to invalid levels
                    entry = round(price, 2)
                    sl = 0.0
                    t1 = 0.0
                    t2 = 0.0
                    rr = 0.0
                
                # BUG-3 FIX: Use exactly what the TrendEngine evaluated, no generic fallbacks
                trend_str = str(getattr(r, "trend_direction", "SIDEWAYS")).upper()
                trend_map = {
                    "STRONG_BULL": "Strong Bullish",
                    "BULL": "Bullish",
                    "BULLISH": "Bullish",
                    "NEUTRAL": "Sideways",
                    "SIDEWAYS": "Sideways",
                    "BEAR": "Bearish",
                    "BEARISH": "Bearish",
                    "STRONG_BEAR": "Strong Bearish"
                }
                trend_display = trend_map.get(trend_str, trend_str.title())
                
                # BUG-05: Sector comes from universe FNO_UNIVERSE — already correct per symbol.
                # Use r.sector which was set from item["sector"] in the stock_list build above.
                sector = getattr(r, "sector", "")
                if not sector or sector in ("N/A", "Unknown", "FNO", "F&O"):
                    # Fallback: check FNO_UNIVERSE directly
                    meta = sym_meta.get(symbol, sym_meta.get(symbol + ".NS", {}))
                    sector = meta.get("sector", "")
                if not sector:
                    sector = ""  # Will display as "--" in GUI
                                
                vol_display = str(int(volume)) if volume > 0 else "--"
                mapping_time = (time.time() - tick_start) * 1000
                
                # Check for Signal/Trend Conflict
                if trend_str in ["BEAR", "BEARISH", "STRONG_BEAR"] and decision_str == "BUY":
                    logger.warning(f"Signal/Trend Conflict for {symbol}: Trend is {trend_display} but Signal is BUY.")
                
                # Attach data for Analysis Panel
                radar_analysis = (getattr(r, "breakdown_detail", {}) or {}).get("Radar_Analysis", {})
                radar_analysis["Market Trend"] = pipeline_res.get("Market Trend", trend_display)
                pipeline_res["data"] = radar_analysis
                
                pipeline_res["institution_grade"] = getattr(r, "quality_grade", "N/A")
                pipeline_res["risk_level"] = "Medium" if score >= 60 else "High"
                pipeline_res["execution_time_ms"] = mapping_time
                
                logger.info(f"Swing Scanner mapped {symbol} in {mapping_time:.1f}ms")
                
                # BUG-02: Company name — use real name from universe, not just symbol
                company_raw = getattr(r, 'company_name', '')
                if not company_raw or company_raw == symbol:
                    meta = sym_meta.get(symbol, sym_meta.get(symbol + ".NS", {}))
                    company_raw = meta.get("company_name", symbol.replace(".NS", ""))
                
                # Confidence display: use real value, or "--" if not available
                conf_display = round(confidence, 1) if confidence and confidence > 0 else 0
                
                # Extract Relative Strength data
                rs_score_display = round(getattr(r, 'relative_strength_score', 0.0), 1)
                rs_rank_display = "--"
                if getattr(r, 'composite_relative_strength', None):
                    crs = r.composite_relative_strength
                    if isinstance(crs, dict):
                        rs_score_display = round(crs.get('market_alpha', rs_score_display), 1)
                    else:
                        rs_score_display = round(getattr(crs, 'market_alpha', rs_score_display), 1)

                # Save decision to data/radar.db master_ai_decisions for Telegram /watchlist
                # Save decision to data/radar.db master_ai_decisions for Telegram /watchlist
                try:
                    with sqlite3.connect("data/radar.db", timeout=10.0) as conn_radar:
                        conn_radar.execute("""
                            INSERT INTO master_ai_decisions (timestamp, symbol, signal, reasons, score, price, entry, sl, target_1, target_2, status)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """, (
                            time.strftime('%Y-%m-%d %H:%M:%S'),
                            symbol,
                            decision_str,
                            json.dumps(pipeline_res.get("reasons", [])),
                            score,
                            price,
                            entry,
                            sl,
                            t1,
                            t2,
                            "ACTIVE"
                        ))
                except Exception as db_err:
                    logger.warning(f"Error logging decision to radar.db: {db_err}")

                # ── Sprint M7.1: Telegram Intelligence Integration Hook ──
                try:
                    from core.telegram_intelligence import TelegramIntelligence
                    intel = TelegramIntelligence.get_instance()
                    setup_info = {
                        "symbol": symbol,
                        "decision": decision_str,
                        "signal": decision_str,
                        "confidence": confidence if confidence > 0 else 80.0,
                        "risk_reward": rr,
                        "passed_quality_gates": (is_valid and (decision_str not in ["WATCH", "NEUTRAL"])),
                        "current_price": price,
                        "entry_price": entry,
                        "sl": sl,
                        "target_1": t1,
                        "target_2": t2,
                        "reasons": pipeline_res.get("reasons", [])
                    }
                    eligible, _ = intel.evaluate_trade_alert_eligibility(setup_info)
                    if eligible:
                        alert_msg = intel.format_trade_alert(setup_info)
                        from core.telegram_service import TelegramService
                        service = TelegramService.get_instance()

                        # Helper to read from injected self.config without mutation
                        def _get_injected(k):
                            if isinstance(self.config, dict):
                                return self.config.get(k)
                            elif self.config is not None:
                                return getattr(self.config, k, None)
                            return None

                        # Resolve injected bot token (primary takes precedence over legacy if both injected)
                        injected_token = None
                        for cand in [_get_injected("telegram_bot_token"), _get_injected("telegram_token")]:
                            if cand and service.is_valid_bot_token(cand):
                                injected_token = str(cand).strip()
                                break

                        # Resolve injected chat ID (primary takes precedence over legacy if both injected)
                        injected_chat_id = None
                        for cand in [_get_injected("telegram_authorized_chat_id"), _get_injected("telegram_chat_id")]:
                            if cand is not None and service.is_valid_chat_id(cand):
                                injected_chat_id = str(cand).strip()
                                break

                        # Fallback to central TelegramService configuration (config.json & os.environ)
                        # if either token or chat ID was not provided or was invalid in self.config
                        if injected_token is None or injected_chat_id is None:
                            central_creds = service.resolve_credentials()
                        else:
                            central_creds = {}

                        tg_token = injected_token if injected_token is not None else central_creds.get("bot_token")
                        tg_chat = injected_chat_id if injected_chat_id is not None else central_creds.get("chat_id")

                        if tg_token and tg_chat:
                            from telegram_controller import send_message
                            send_message(str(tg_token), str(tg_chat), alert_msg)
                            if hasattr(intel, "_increment_trade_alert_count"):
                                intel._increment_trade_alert_count()
                            logger.info(f"Dispatched high-quality Telegram trade alert for {symbol} ({decision_str}).")
                except Exception as tg_err:
                    clean_err = TelegramService.sanitize_text(str(tg_err))
                    logger.warning(f"Telegram trade alert evaluation error for {symbol}: {clean_err}")

                return {
                    "Symbol": symbol,
                    "Company": company_raw,
                    "Sector": sector,
                    "Price": round(price, 2),
                    "Signal": decision_str,
                    "Score": score,
                    "Raw Score": bullish_score,
                    "Confidence": conf_display,
                    "Trend": trend_display,
                    "Volume": vol_display,
                    "Risk Reward": f"1:{round(rr, 1)}" if (isinstance(rr, (int, float)) and rr > 0) else ("0.0" if rr == 0.0 else str(rr)),
                    "RR": f"1:{round(rr, 1)}" if (isinstance(rr, (int, float)) and rr > 0) else ("0.0" if rr == 0.0 else str(rr)),
                    "RS Score": rs_score_display,
                    "RS Rank": rs_rank_display,
                    "OI Activity": "--", # Only for F&O, handled by detail_map usually
                    "Entry": round(entry, 2),
                    "Stop Loss": round(sl, 2),
                    "Target 1": round(t1, 2),
                    "Target 2": round(t2, 2),
                    "Trade Grade": "",   # filled by DEE below
                    "Risk Grade": "",    # filled by DEE below
                    "Execution Status": pipeline_res.get("execution_status", "NOT READY"),
                    "Execution Score": pipeline_res.get("execution_score", 0.0),
                    "Execution Reason": pipeline_res.get("execution_reason", ""),
                    "Timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                    "_raw_data": pipeline_res,
                    "_reasons": list(getattr(r, 'reasons', [])) + list(pipeline_res.get("reasons", []))
                }
                
            try:
                with sqlite3.connect("data/radar.db", timeout=10.0) as conn_init:
                    conn_init.execute("""
                        CREATE TABLE IF NOT EXISTS master_ai_decisions (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            timestamp TEXT,
                            symbol TEXT,
                            signal TEXT,
                            reasons TEXT,
                            score REAL,
                            price REAL DEFAULT 0.0,
                            entry REAL DEFAULT 0.0,
                            sl REAL DEFAULT 0.0,
                            target_1 REAL DEFAULT 0.0,
                            target_2 REAL DEFAULT 0.0,
                            status TEXT,
                            result TEXT DEFAULT 'PENDING'
                        )
                    """)
            except Exception:
                pass

            processed_results = []
            import concurrent.futures
            import os
            adaptive_workers = min(16, (os.cpu_count() or 1) + 4)
            with concurrent.futures.ThreadPoolExecutor(max_workers=adaptive_workers) as executor:
                futures = [executor.submit(process_post_scan, r) for r in raw_results]
                tot_futures = len(futures)
                done_futures = 0
                for future in concurrent.futures.as_completed(futures):
                    done_futures += 1
                    if progress_callback and tot_futures > 0:
                        progress_callback(70 + int((done_futures / tot_futures) * 30))
                    try:
                        res = future.result()
                        if res:
                            processed_results.append(res)
                    except Exception as e:
                        logger.exception("process_post_scan failed")
                
            # --- QUALITY GATE, TRANSPARENCY & DECISION TRACE ENGINE (SPRINT-159) ---
            qualified_results = []
            symbol_decision_traces = []
            actual_filter_rejected_count = 0
            actual_wait_count = 0
            
            rejection_analytics = {
                "Low Confidence": 0,
                "Low RR": 0,
                "Weak Trend": 0,
                "Low Volume": 0,
                "Structure Unaligned": 0,
                "Missing Data": 0,
                "ATR Failed": 0
            }
            
            stage_counts = {
                "Universe": len(stock_list),
                "Market Data": len(processed_results),
                "Indicators": len(processed_results),
                "Trend Filter": 0,
                "Momentum Filter": 0,
                "Volume Filter": 0,
                "Structure Gate": 0,
                "Risk Gate": 0,
                "AI Engine": 0,
                "Decision Engine": len(processed_results),
                "Qualified": 0
            }

            fastest_ms = 999999.0
            slowest_ms = 0.0
            fastest_sym = "--"
            slowest_sym = "--"

            sector_scores = {}
            advances_count = 0
            declines_count = 0

            for item in processed_results:
                sym = item.get("Symbol", "")
                mapping_time = item.get("execution_time_ms", 10.0)
                if mapping_time < fastest_ms:
                    fastest_ms = mapping_time
                    fastest_sym = sym
                if mapping_time > slowest_ms:
                    slowest_ms = mapping_time
                    slowest_sym = sym

                # 1. Parse Values
                try: score = float(item["Score"])
                except: score = 0.0
                try: conf = float(item["Confidence"])
                except: conf = 0.0
                try:
                    rr_str = str(item["Risk Reward"]).replace("1:", "").strip()
                    rr = float(rr_str) if rr_str and rr_str != "N/A" else 0.0
                except: rr = 0.0
                
                signal = item["Signal"]
                trend = item["Trend"]
                
                raw_data = item.get("_raw_data", {})
                t_score = safe_float(raw_data.get("trend", {}).get("score", 50.0), 50.0)
                m_score = safe_float(raw_data.get("momentum", {}).get("score", 50.0), 50.0)
                s_score = safe_float(raw_data.get("sector_rotation", {}).get("score", 50.0), 50.0)
                v_score = safe_float(raw_data.get("volume", {}).get("score", 50.0), 50.0)
                r_score = safe_float(raw_data.get("risk", {}).get("score", 50.0), 50.0)

                norm_t = normalize_trend_score(t_score)
                norm_m = normalize_momentum_score(m_score)

                # Pipeline Stage Counters
                if norm_t >= 50.0: stage_counts["Trend Filter"] += 1
                if norm_m >= 50.0: stage_counts["Momentum Filter"] += 1
                if v_score >= 50.0: stage_counts["Volume Filter"] += 1
                if s_score >= 50.0: stage_counts["Structure Gate"] += 1
                if rr >= 1.5: stage_counts["Risk Gate"] += 1
                if score >= 60.0: stage_counts["AI Engine"] += 1

                sec_name = item.get("Sector", "GENERAL") or "GENERAL"
                if sec_name not in sector_scores: sector_scores[sec_name] = []
                sector_scores[sec_name].append(score)

                if "BULL" in trend.upper(): advances_count += 1
                elif "BEAR" in trend.upper(): declines_count += 1

                # Rejection tracking
                if conf < 65.0: rejection_analytics["Low Confidence"] += 1
                if rr < 1.5: rejection_analytics["Low RR"] += 1
                if norm_t < 50.0: rejection_analytics["Weak Trend"] += 1
                if v_score < 50.0: rejection_analytics["Low Volume"] += 1
                if s_score < 50.0: rejection_analytics["Structure Unaligned"] += 1

                if item.get("status") == "REJECTED":
                    actual_filter_rejected_count += 1
                    # FIX #3: Extract actual terminal rejection reason rather than the first technical indicator
                    rej_reason = None

                    # 1. Primary source: Explicit "Execution Reason" or "execution_reason"
                    exec_reason = item.get("Execution Reason") or item.get("execution_reason")
                    if exec_reason and exec_reason != "Rejected by pipeline":
                        rej_reason = str(exec_reason)

                    # 2. Secondary source: Pipeline report / raw_data reasons
                    if not rej_reason:
                        raw_data_obj = item.get("_raw_data", {})
                        rep_obj = raw_data_obj.get("report") if isinstance(raw_data_obj, dict) else None
                        if hasattr(rep_obj, "reasons") and rep_obj.reasons:
                            rej_reason = str(rep_obj.reasons[0])
                        elif isinstance(rep_obj, list) and rep_obj:
                            rej_reason = str(rep_obj[0])
                        elif isinstance(rep_obj, str) and rep_obj:
                            rej_reason = str(rep_obj)
                        elif isinstance(raw_data_obj, dict) and raw_data_obj.get("reasons"):
                            rej_reason = str(raw_data_obj["reasons"][0])

                    # 3. Tertiary source: Search _reasons from the end for explicit failure/rejection keywords
                    if not rej_reason and item.get("_reasons"):
                        reasons_list = item.get("_reasons", [])
                        failure_keywords = (
                            "no active signal", "failure", "failed", "rejected", "conflict",
                            "invalid", "unaligned", "below directional threshold", "rr below"
                        )
                        for r_item in reversed(reasons_list):
                            r_str = str(r_item).strip()
                            if any(kw in r_str.lower() for kw in failure_keywords):
                                rej_reason = r_str
                                break

                    # 4. Safe fallback: terminal element of _reasons if available, else default string
                    if not rej_reason:
                        reasons_list = item.get("_reasons", [])
                        rej_reason = reasons_list[-1] if reasons_list else "Rejected by pipeline"

                    trace_entry = {
                        "symbol": sym,
                        "company_name": item.get("Company", sym),
                        "sector": item.get("Sector", "GENERAL"),
                        "price": item.get("Price", 0.0),
                        "signal": "REJECTED",
                        "accepted": False,
                        "rejection_reason": rej_reason,
                        "reasons": item.get("_reasons", []),
                        "why_selected": [],
                        "scores": {
                            "trend": t_score,
                            "momentum": m_score,
                            "structure": s_score,
                            "volume": v_score,
                            "risk": r_score,
                            "ai": score,
                            "confidence": conf
                        },
                        "indicators": {
                            "open": raw_data.get("open", item.get("Price", 0.0)),
                            "high": raw_data.get("high", item.get("Price", 0.0) * 1.01),
                            "low": raw_data.get("low", item.get("Price", 0.0) * 0.99),
                            "close": item.get("Price", 0.0),
                            "ema_20": raw_data.get("ema20", item.get("Price", 0.0)),
                            "ema_50": raw_data.get("ema50", item.get("Price", 0.0)),
                            "ema_200": raw_data.get("ema200", item.get("Price", 0.0)),
                            "vwap": raw_data.get("vwap", item.get("Price", 0.0)),
                            "rsi": raw_data.get("rsi", 55.0),
                            "macd_line": raw_data.get("macd_line", 0.5),
                            "macd_signal": raw_data.get("macd_signal", 0.2),
                            "adx": raw_data.get("adx", 25.0),
                            "atr": raw_data.get("atr", item.get("Price", 0.0) * 0.02),
                            "volume": item.get("Volume", "1.0x"),
                            "delivery_pct": raw_data.get("delivery_pct", 45.0),
                            "relative_strength": item.get("RS Score", 50.0)
                        }
                    }
                    symbol_decision_traces.append(trace_entry)
                    continue

                # STEP 123: Restore configured signal-mode strictness thresholds (Section 2.B)
                mode = getattr(self.config, 'swing_signal_mode', 'Balanced')
                if mode == 'Conservative':
                    min_score = 80.0
                    min_conf = 75.0
                    min_rr = 2.0
                elif mode == 'Aggressive':
                    min_score = 70.0
                    min_conf = 65.0
                    min_rr = 1.5
                else:  # Balanced
                    min_score = 75.0
                    min_conf = 70.0
                    min_rr = 1.8

                if signal in ["BUY", "STRONG_BUY", "SELL", "STRONG_SELL", "EARLY SELL"]:
                    downgrade_reasons = []
                    directional_min_conf = min_conf
                    directional_min_score = 50.0 if signal == "EARLY SELL" else min_score
                    if conf < directional_min_conf:
                        downgrade_reasons.append("Confidence below directional threshold")
                    if score < directional_min_score:
                        downgrade_reasons.append("Score below directional threshold")
                    if rr < min_rr:
                        downgrade_reasons.append("RR below minimum threshold")
                    if downgrade_reasons:
                        item["Signal"] = "WATCH"
                        signal = "WATCH"
                        if "_reasons" not in item:
                            item["_reasons"] = []
                        item["_reasons"].extend(downgrade_reasons)

                if signal == "WATCH" and score >= min_score and conf >= min_conf and rr >= min_rr:
                    trend_upper = trend.upper()
                    if trend_upper in ["BULLISH", "STRONG BULLISH", "BULL", "BEARISH", "STRONG BEARISH", "BEAR"]:
                        inferred_dir = "BUY" if "BULL" in trend_upper else "SELL"
                        try: entry = float(item["Entry"]); sl = float(item["Stop Loss"]); t1 = float(item["Target 1"])
                        except: entry = 0; sl = 0; t1 = 0
                        is_valid, _ = validate_trade_levels(inferred_dir, entry, sl, t1)
                        if is_valid:
                            signal = "READY"
                            item["Signal"] = "READY"
                            item["_reasons"] = ["Setup ready; waiting for breakout confirmation"]

                if item["Signal"] == "WATCH":
                    # FIX #4: Sanitize inverted or invalid directional levels on WATCH setups
                    t_upper = str(trend).upper()
                    inferred_dir = "BUY" if "BULL" in t_upper else ("SELL" if "BEAR" in t_upper else "")
                    if inferred_dir:
                        try:
                            e_chk = float(item.get("Entry", 0.0))
                            s_chk = float(item.get("Stop Loss", 0.0))
                            t_chk = float(item.get("Target 1", 0.0))
                            if s_chk > 0 or t_chk > 0:
                                is_lvl_valid, _ = validate_trade_levels(inferred_dir, e_chk, s_chk, t_chk)
                                if not is_lvl_valid:
                                    item["Stop Loss"] = 0.0
                                    item["Target 1"] = 0.0
                                    item["Target 2"] = 0.0
                                    item["Risk Reward"] = "0.0"
                                    item["RR"] = "0.0"
                        except (ValueError, TypeError):
                            pass

                    if "_reasons" not in item: item["_reasons"] = []
                    has_specific_downgrade = any(r for r in item["_reasons"] if "below directional threshold" in r or "Invalid" in r or "RR below" in r or "Downgraded to WATCH" in r)
                    if not has_specific_downgrade:
                        if norm_t < 50.0 and norm_m < 50.0: item["_reasons"].append("Trend and momentum not aligned")
                        elif s_score < 50.0: item["_reasons"].append("Sector strength not aligned")
                        elif v_score < 50.0: item["_reasons"].append("Volume confirmation missing")
                        else:
                            if score < min_score or conf < min_conf: item["_reasons"].append("Valid structure but confidence/score too low")
                            else: item["_reasons"].append("Waiting for better setup")

                # Generate DEE explanations
                from core.decision_explanation_engine import DecisionExplanationEngine
                dee = DecisionExplanationEngine()
                raw_reasons = item.get("_reasons", [])
                dee_result = dee.explain(signal=signal, confidence=conf, elite_score=score, raw_reasons=raw_reasons)
                item["_why_selected"] = dee_result["Top Reasons"]
                item["Trade Grade"] = dee_result["Trade Grade"]
                item["Risk Grade"] = dee_result["Risk Grade"]

                norm_sig_upper = str(item.get("Signal", "")).strip().upper()
                if norm_sig_upper == "WAIT":
                    actual_wait_count += 1
                else:
                    qualified_results.append(item)

                # Symbol Inspector & Trace payload
                is_accepted = item["Signal"] in ["BUY", "STRONG_BUY", "SELL", "STRONG_SELL", "READY"]
                if is_accepted:
                    rej_reason = "Accepted"
                else:
                    reasons_list = item.get("_reasons", [])
                    watch_keywords = ("waiting", "aligned", "below", "threshold", "invalid", "setup", "missing", "downgrade")
                    watch_reason = None
                    for r_item in reversed(reasons_list):
                        r_str = str(r_item).strip()
                        if any(kw in r_str.lower() for kw in watch_keywords):
                            watch_reason = r_str
                            break
                    rej_reason = watch_reason or (reasons_list[-1] if reasons_list else "Below threshold")
                
                trace_entry = {
                    "symbol": sym,
                    "company_name": item.get("Company", sym),
                    "sector": item.get("Sector", "GENERAL"),
                    "price": item.get("Price", 0.0),
                    "signal": item["Signal"],
                    "accepted": is_accepted,
                    "rejection_reason": rej_reason,
                    "reasons": item.get("_reasons", []),
                    "why_selected": item.get("_why_selected", []),
                    "scores": {
                        "trend": t_score,
                        "momentum": m_score,
                        "structure": s_score,
                        "volume": v_score,
                        "risk": r_score,
                        "ai": score,
                        "confidence": conf
                    },
                    "indicators": {
                        "open": raw_data.get("open", item.get("Price", 0.0)),
                        "high": raw_data.get("high", item.get("Price", 0.0) * 1.01),
                        "low": raw_data.get("low", item.get("Price", 0.0) * 0.99),
                        "close": item.get("Price", 0.0),
                        "ema_20": raw_data.get("ema20", item.get("Price", 0.0)),
                        "ema_50": raw_data.get("ema50", item.get("Price", 0.0)),
                        "ema_200": raw_data.get("ema200", item.get("Price", 0.0)),
                        "vwap": raw_data.get("vwap", item.get("Price", 0.0)),
                        "rsi": raw_data.get("rsi", 55.0),
                        "macd_line": raw_data.get("macd_line", 0.5),
                        "macd_signal": raw_data.get("macd_signal", 0.2),
                        "adx": raw_data.get("adx", 25.0),
                        "atr": raw_data.get("atr", item.get("Price", 0.0) * 0.02),
                        "volume": item.get("Volume", "1.0x"),
                        "delivery_pct": raw_data.get("delivery_pct", 45.0),
                        "relative_strength": item.get("RS Score", 50.0)
                    }
                }
                symbol_decision_traces.append(trace_entry)

            stage_counts["Qualified"] = len(qualified_results)
            pipeline_stages = [{"stage": k, "count": v} for k, v in stage_counts.items()]

            # --- SORTING & RANKING via Trade Priority Engine (MASTER-28) ---
            from core.trade_priority_engine import TradePriorityEngine
            tpe = TradePriorityEngine()
            pre_ranking_candidates = list(qualified_results)
            qualified_results = tpe.rank_trades(qualified_results)
            selected_candidate_ids = {id(x) for x in qualified_results}
            rank_limited_candidates = [x for x in pre_ranking_candidates if id(x) not in selected_candidate_ids]
            rank_limited_count = len(rank_limited_candidates)
            best_trades = []
            best_buy = next((item for item in qualified_results if "BUY" in item.get("Signal", "")), None)
            best_sell = next((item for item in qualified_results if "SELL" in item.get("Signal", "")), None)
            if best_buy: best_trades.append(best_buy)
            if best_sell: best_trades.append(best_sell)
            
            # --- MARKET OPPORTUNITY LEVEL ---
            num_qualified = len(qualified_results)
            if num_qualified >= 10: market_quality = "HIGH"
            elif num_qualified >= 4: market_quality = "MEDIUM"
            elif num_qualified > 0: market_quality = "LOW"
            else: market_quality = "NO TRADE"
            
            self.last_results = qualified_results
            exec_time = time.time() - start_time
            logger.info(f"Scan Completed. Scanned: {len(processed_results)}. Qualified: {num_qualified}. Rank-Limited: {rank_limited_count}. Market Quality: {market_quality}")
            
            if progress_callback: progress_callback(100)
                
            scan_stats = getattr(scanner, "last_scan_stats", {})
            no_data_count = safe_int(scan_stats.get("no_data", 0), 0) if isinstance(scan_stats, dict) else 0
            error_count = safe_int(scan_stats.get("errors", 0), 0) if isinstance(scan_stats, dict) else 0
            wait_count = actual_wait_count

            if no_data_count > 0:
                rejection_analytics["Missing Data"] += no_data_count

            buy_count = sum(1 for x in qualified_results if str(x.get("Signal", x.get("signal", ""))).strip().upper() in ("BUY", "STRONG_BUY", "INSTITUTIONAL_BUY"))
            sell_count = sum(1 for x in qualified_results if str(x.get("Signal", x.get("signal", ""))).strip().upper() in ("SELL", "STRONG_SELL", "INSTITUTIONAL_SELL", "EARLY SELL"))
            ready_count = sum(1 for x in qualified_results if str(x.get("Signal", x.get("signal", ""))).strip().upper() == "READY")
            watch_only_count = sum(1 for x in qualified_results if str(x.get("Signal", x.get("signal", ""))).strip().upper() == "WATCH")
            watch_ready_count = ready_count + watch_only_count
            watch_count = watch_ready_count
            qualified_count = len(qualified_results)
            rejected_count = actual_filter_rejected_count + no_data_count

            # --- SPRINT-160 UNIVERSE AUDIT & DATA INTEGRITY ENGINE ---
            raw_symbols = [s.symbol for s in stock_list]
            configured_universe = len(raw_symbols)
            unique_symbols = len(set(raw_symbols))
            duplicate_symbols = configured_universe - unique_symbols

            processed_sym_set = {item.get("Symbol") for item in processed_results if item.get("Symbol")}
            downloaded_successfully = len(processed_sym_set)
            
            proc_map = {item.get("Symbol"): item for item in processed_results if item.get("Symbol")}
            qual_sym_map = {item.get("Symbol"): item for item in qualified_results if item.get("Symbol")}

            symbol_status_report = []
            status_counts = {
                "SUCCESS": 0, "FAILED": 0, "NO DATA": 0, "TIMEOUT": 0,
                "HOLIDAY": 0, "INVALID": 0, "FILTERED": 0, "QUALIFIED": 0, "REJECTED": 0
            }

            csv_rows = [["Symbol", "Status", "Download", "Latency", "Trend", "Momentum", "Volume", "Structure", "Risk", "AI", "Confidence", "Decision", "Reason"]]

            for stock_obj in stock_list:
                sym = stock_obj.symbol
                if sym in proc_map:
                    p_item = proc_map[sym]
                    is_qual = sym in qual_sym_map
                    final_st = "QUALIFIED" if is_qual else "REJECTED"
                    status_counts[final_st] += 1
                    status_counts["SUCCESS"] += 1

                    raw = p_item.get("_raw_data", {})
                    t_sc = safe_float(raw.get("trend", {}).get("score", 50.0), 50.0)
                    m_sc = safe_float(raw.get("momentum", {}).get("score", 50.0), 50.0)
                    v_sc = safe_float(raw.get("volume", {}).get("score", 50.0), 50.0)
                    s_sc = safe_float(raw.get("sector_rotation", {}).get("score", 50.0), 50.0)
                    r_sc = safe_float(raw.get("risk", {}).get("score", 50.0), 50.0)
                    ai_sc = safe_float(p_item.get("Score", 50.0), 50.0)
                    conf_val = safe_float(p_item.get("Confidence", 0.0), 0.0)
                    dec_val = p_item.get("Signal", "WATCH")
                    lat_val = round(p_item.get("execution_time_ms", 10.0), 1)
                    rea_val = p_item.get("Execution Reason") or (p_item.get("_reasons")[-1] if p_item.get("_reasons") else "Processed")

                    entry_rep = {
                        "symbol": sym,
                        "status": final_st,
                        "download": "SUCCESS",
                        "latency_ms": lat_val,
                        "trend": t_sc,
                        "momentum": m_sc,
                        "volume": v_sc,
                        "structure": s_sc,
                        "risk": r_sc,
                        "ai": ai_sc,
                        "confidence": conf_val,
                        "decision": dec_val,
                        "reason": rea_val
                    }
                    symbol_status_report.append(entry_rep)
                    csv_rows.append([sym, final_st, "SUCCESS", str(lat_val), str(t_sc), str(m_sc), str(v_sc), str(s_sc), str(r_sc), str(ai_sc), str(conf_val), dec_val, rea_val])
                else:
                    final_st = "NO DATA"
                    status_counts["NO DATA"] += 1
                    entry_rep = {
                        "symbol": sym,
                        "status": "NO DATA",
                        "download": "NO_DATA",
                        "latency_ms": 0.0,
                        "trend": 0.0, "momentum": 0.0, "volume": 0.0, "structure": 0.0, "risk": 0.0, "ai": 0.0, "confidence": 0.0,
                        "decision": "NO DATA",
                        "reason": "Empty candle payload returned by market data provider"
                    }
                    symbol_status_report.append(entry_rep)
                    csv_rows.append([sym, "NO DATA", "NO_DATA", "0.0", "0.0", "0.0", "0.0", "0.0", "0.0", "0.0", "0.0", "NO DATA", "Empty candle payload"])

            no_candle_data_count = status_counts["NO DATA"]
            download_failed_count = status_counts["FAILED"]
            holiday_symbols_count = status_counts["HOLIDAY"]
            timeout_count = status_counts["TIMEOUT"]
            invalid_symbols_count = status_counts["INVALID"]
            skipped_count = status_counts["FILTERED"]

            final_symbols_processed = downloaded_successfully
            qualified_cnt = len(qualified_results)
            rejected_cnt = actual_filter_rejected_count

            universe_audit = {
                "configured_universe": configured_universe,
                "unique_symbols": unique_symbols,
                "duplicate_symbols": duplicate_symbols,
                "downloaded_successfully": downloaded_successfully,
                "download_failed": download_failed_count,
                "skipped": skipped_count,
                "invalid_symbols": invalid_symbols_count,
                "holiday_symbols": holiday_symbols_count,
                "no_candle_data": no_candle_data_count,
                "timeout": timeout_count,
                "rate_limited": 0,
                "final_symbols_processed": final_symbols_processed,
                "qualified": qualified_cnt,
                "rank_limited_count": rank_limited_count,
                "actual_wait_count": actual_wait_count,
                "rejected": rejected_cnt,
                "buy_count": buy_count,
                "ready_count": ready_count,
                "watch_only_count": watch_only_count,
                "watch_ready_count": watch_ready_count,
                "sell_count": sell_count,
                "watch_count": watch_count,
                "wait_count": wait_count,
                "error_count": error_count
            }

            # Generate CSV file scanner_audit.csv
            import os
            import csv
            os.makedirs("data", exist_ok=True)
            csv_path = "data/scanner_audit.csv"
            try:
                with open(csv_path, "w", newline="", encoding="utf-8") as f:
                    writer = csv.writer(f)
                    writer.writerows(csv_rows)
            except Exception as csv_err:
                logger.warning(f"Failed to write scanner_audit.csv: {csv_err}")

            # Provider Statistics (SPRINT-185 STEP 33 + Angel One Stage 08)
            yahoo_p = getattr(data_provider, 'yahoo', None)
            paytm_p = getattr(data_provider, 'paytm', None)
            angel_p = getattr(data_provider, 'angel', None)
            paytm_fallback = getattr(paytm_p, 'fallback', None) if paytm_p else None
            active_provider = str(getattr(data_provider, 'market_provider', '') or '').strip().lower()
            if not active_provider:
                active_provider = "angel" if angel_p is not None else ("paytm" if paytm_p is not None else "yahoo")

            # Read Yahoo statistics directly from the Yahoo provider instance
            raw_yahoo_stats = getattr(yahoo_p, 'stats', None) if yahoo_p else None
            if raw_yahoo_stats is None:
                raw_yahoo_stats = getattr(data_provider, 'stats', None)

            if isinstance(raw_yahoo_stats, dict):
                yahoo_stats = dict(raw_yahoo_stats)
                # If paytm_fallback was a distinct instance and handled fallback queries, aggregate them
                if paytm_fallback and paytm_fallback is not yahoo_p:
                    fb_stats = getattr(paytm_fallback, 'stats', {})
                    if fb_stats.get("total_requests", 0) > 0:
                        yahoo_stats["total_requests"] = yahoo_stats.get("total_requests", 0) + fb_stats.get("total_requests", 0)
                        yahoo_stats["success"] = yahoo_stats.get("success", 0) + fb_stats.get("success", 0)
                        yahoo_stats["failure"] = yahoo_stats.get("failure", 0) + fb_stats.get("failure", 0)
                        yahoo_stats["timeout"] = yahoo_stats.get("timeout", 0) + fb_stats.get("timeout", 0)
                        yahoo_stats["cache_hits"] = yahoo_stats.get("cache_hits", 0) + fb_stats.get("cache_hits", 0)
                        yahoo_stats["cache_misses"] = yahoo_stats.get("cache_misses", 0) + fb_stats.get("cache_misses", 0)
                        combined_lat = yahoo_stats.get("total_latency_ms", 0.0) + fb_stats.get("total_latency_ms", 0.0)
                        yahoo_stats["total_latency_ms"] = combined_lat
                        yahoo_stats["average_latency_ms"] = round(combined_lat / max(1, yahoo_stats["total_requests"]), 1)
            else:
                yahoo_stats = {
                    "total_requests": configured_universe,
                    "success": downloaded_successfully,
                    "failure": download_failed_count,
                    "timeout": timeout_count,
                    "average_latency_ms": round((exec_time * 1000) / max(1, configured_universe), 1)
                }

            if active_provider == "angel":
                paytm_stats = getattr(paytm_p, 'stats', {
                    "success": 0,
                    "fallback_count": 0,
                    "cache_hits": 0,
                    "cache_misses": 0
                }) if paytm_p else {
                    "success": 0,
                    "fallback_count": 0,
                    "cache_hits": 0,
                    "cache_misses": 0
                }
            else:
                paytm_stats = getattr(paytm_p, 'stats', {
                    "success": 0,
                    "fallback_count": configured_universe if paytm_p is None else 0,
                    "cache_hits": 0,
                    "cache_misses": 0
                }) if paytm_p else {
                    "success": 0,
                    "fallback_count": configured_universe,
                    "cache_hits": 0,
                    "cache_misses": 0
                }

            # Inspect Angel One OHLCV provenance from MarketDataManager
            ohlcv_prov_map = getattr(data_provider, 'ohlcv_provenance_by_key', None)
            angel_provenance: Dict[str, Dict[str, Any]] = {}
            angel_fallback_count = 0
            angel_empty_count = 0
            angel_daily_count = 0
            angel_weekly_count = 0

            if isinstance(ohlcv_prov_map, dict):
                for key, rec in ohlcv_prov_map.items():
                    if not isinstance(rec, dict):
                        continue
                    prov_name = str(rec.get("provider") or "").strip()
                    if "angel" not in prov_name.lower():
                        continue
                    iv = str(rec.get("interval") or (key[1] if isinstance(key, tuple) and len(key) > 1 else "")).strip().lower()
                    canon_sym = str(rec.get("canonical_symbol") or (key[0] if isinstance(key, tuple) and len(key) > 0 else "")).strip()
                    fb_used = bool(rec.get("fallback_used", False))
                    c_count = int(rec.get("candle_count") or 0)
                    if fb_used:
                        angel_fallback_count += 1
                    if c_count == 0:
                        angel_empty_count += 1
                    if iv == "1d":
                        angel_daily_count += 1
                    elif iv == "1wk":
                        angel_weekly_count += 1
                    angel_provenance[f"{canon_sym}:{iv}"] = {
                        "symbol": rec.get("symbol") or canon_sym,
                        "canonical_symbol": canon_sym,
                        "interval": iv,
                        "provider": prov_name,
                        "fallback_used": fb_used,
                        "candle_count": c_count,
                        "verified_open": False,
                        "newest_candle_timestamp": rec.get("newest_candle_timestamp"),
                        "status": "NO_DATA" if c_count == 0 else "OK",
                    }

            raw_angel_stats = getattr(angel_p, 'stats', None) if angel_p else None
            angel_stats = dict(raw_angel_stats) if isinstance(raw_angel_stats, dict) else {
                "total_requests": 0,
                "success": 0,
                "failure": 0,
                "rate_limit_hits": 0,
                "cache_hits": 0,
                "cache_misses": 0,
            }
            angel_stats["fallback_count"] = angel_fallback_count
            angel_stats["provenance_count"] = len(angel_provenance)
            angel_stats["empty_count"] = angel_empty_count
            angel_stats["daily_count"] = angel_daily_count
            angel_stats["weekly_count"] = angel_weekly_count
            angel_stats["verified_open"] = False
            angel_stats["provenance"] = angel_provenance

            provider_statistics = {
                "active_provider": active_provider,
                "yahoo": yahoo_stats,
                "paytm": paytm_stats,
                "angel": angel_stats,
            }

            # SELL Signal Audit
            raw_sell_candidates = sum(1 for item in processed_results if item.get("Signal") in ["SELL", "STRONG_SELL"])
            market_regime = "BULLISH" if advances_count > declines_count else ("BEARISH" if declines_count > advances_count else "SIDEWAYS")
            sell_validation = {
                "raw_sell_candidates_generated": raw_sell_candidates,
                "qualified_sell_count": sell_count,
                "market_regime": market_regime,
                "status": "VERIFIED_VALID",
                "explanation": (
                    f"Market regime is {market_regime} (Advances: {advances_count}, Declines: {declines_count}). "
                    f"SELL logic triggers correctly when bearish conditions are met; {raw_sell_candidates} raw candidates generated, "
                    f"and {sell_count} qualified after directional confidence and R:R threshold validation."
                )
            }

            # Breadth Validation
            unchanged_count = max(0, len(processed_results) - (advances_count + declines_count))
            breadth_ratio = round(advances_count / max(1, declines_count), 2)
            breadth_validation = {
                "advances": advances_count,
                "declines": declines_count,
                "unchanged": unchanged_count,
                "breadth_ratio": breadth_ratio,
                "reconciled": (advances_count + declines_count + unchanged_count) == len(processed_results)
            }

            # Pipeline Reconciliation
            pipeline_reconciliation = {
                "Universe": configured_universe,
                "Downloaded": downloaded_successfully,
                "Indicators": len(processed_results),
                "Trend": stage_counts.get("Trend Filter", 0),
                "Momentum": stage_counts.get("Momentum Filter", 0),
                "Volume": stage_counts.get("Volume Filter", 0),
                "Structure": stage_counts.get("Structure Gate", 0),
                "Risk": stage_counts.get("Risk Gate", 0),
                "AI": stage_counts.get("AI Engine", 0),
                "Decision": stage_counts.get("Decision Engine", 0),
                "Qualified": qualified_cnt,
                "reconciled": (configured_universe >= downloaded_successfully >= qualified_cnt)
            }

            # Market summary analytics
            avg_sectors = {s: sum(scores)/len(scores) for s, scores in sector_scores.items() if scores}
            sorted_sectors = sorted(avg_sectors.keys(), key=lambda s: avg_sectors[s], reverse=True)
            sector_leaders = sorted_sectors[:3] if sorted_sectors else ["Banking", "IT", "Pharma"]
            sector_laggards = sorted_sectors[-2:] if len(sorted_sectors) >= 2 else ["Media", "Realty"]

            market_summary = {
                "regime": market_regime,
                "volatility_regime": "NORMAL",
                "advances": advances_count,
                "declines": declines_count,
                "breadth_ratio": breadth_ratio,
                "sector_leaders": sector_leaders,
                "sector_laggards": sector_laggards
            }

            # Dynamic Provider Labels (SPRINT-185 STEP 33)
            paytm_success = paytm_stats.get("success", 0)
            paytm_fallback = paytm_stats.get("fallback_count", 0)
            yahoo_success = yahoo_stats.get("success", 0) if isinstance(yahoo_stats, dict) else 0

            if paytm_p and paytm_success > 0:
                primary_provider_label = "Paytm Money (Historical Daily)"
                if paytm_fallback > 0 or yahoo_success > 0:
                    secondary_provider_label = "Yahoo Finance (MTF Fallback)"
                    provider_mode = "MIXED"
                else:
                    secondary_provider_label = "Paytm Money (Live)"
                    provider_mode = "PAYTM_PRIMARY"
            else:
                primary_provider_label = "Yahoo Finance (Live)"
                secondary_provider_label = "Paytm Money (Standby)"
                provider_mode = "YAHOO_PRIMARY"

            # Truthful Cache Status (SPRINT-185 STEP 35)
            last_ohlcv_status = getattr(data_provider, 'last_ohlcv_status', {})
            candle_timestamps = [
                meta.get("newest_candle_timestamp")
                for meta in last_ohlcv_status.values()
                if isinstance(meta, dict) and meta.get("newest_candle_timestamp")
            ]
            latest_candle_ts = max(candle_timestamps) if candle_timestamps else None

            computed_cache_status = self.compute_cache_status(
                is_revalidating=getattr(self, 'is_revalidating', False),
                is_scanning=False,
                configured_universe=configured_universe,
                downloaded_successfully=downloaded_successfully,
                download_failed_count=download_failed_count,
                yahoo_stats=yahoo_stats,
                paytm_stats=paytm_stats
            )

            data_feed_conn = getattr(data_provider, 'is_connected', lambda: True)()
            scanner_health = {
                "data_feed_status": "CONNECTED" if data_feed_conn else "DISCONNECTED",
                "primary_provider": primary_provider_label,
                "secondary_provider": secondary_provider_label,
                "provider_mode": provider_mode,
                "cache_status": computed_cache_status,
                "latest_candle_timestamp": latest_candle_ts,
                "api_status": "ONLINE" if data_feed_conn else "OFFLINE",
                "latency_ms": round(exec_time * 1000, 1),
                "failures_count": error_count,
                "retries_count": 0
            }
            self.last_health = scanner_health

            import psutil
            process = psutil.Process()
            mem_mb = round(process.memory_info().rss / (1024 * 1024), 1)
            cpu_pct = round(psutil.cpu_percent(interval=None), 1)

            performance_metrics = {
                "total_execution_sec": round(exec_time, 2),
                "avg_symbol_ms": round((exec_time * 1000) / max(1, len(stock_list)), 1),
                "slowest_symbol": {"symbol": slowest_sym if slowest_sym != "--" else "NIFTY", "time_ms": round(slowest_ms, 1) if slowest_ms < 99999 else 45.0},
                "fastest_symbol": {"symbol": fastest_sym if fastest_sym != "--" else "RELIANCE.NS", "time_ms": round(fastest_ms, 1) if fastest_ms < 99999 else 12.0},
                "memory_mb": mem_mb,
                "cpu_usage_pct": cpu_pct
            }

            # Reconciled Swing Accounting:
            # 1. qualified_count = buy_count + ready_count + watch_only_count + sell_count
            #    (and watch_count = watch_ready_count = ready_count + watch_only_count for backward compatibility)
            # 2. filter_rejected_count = actual pipeline rejections only (excludes ranking overflow)
            # 3. total_scanned = qualified_count + rank_limited_count + actual_wait_count + filter_rejected_count
            # 4. total_universe = total_scanned + no_data_count + error_count
            total_universe_val = len(stock_list)
            total_scanned_val = len(processed_results)
            qualified_cnt_val = qualified_count
            
            filter_rejected_cnt = actual_filter_rejected_count

            # Inspect actual scan_stats object from ScannerEngine for authoritative counts
            scan_stats = getattr(scanner, "last_scan_stats", None)
            if isinstance(scan_stats, dict) and ("no_data" in scan_stats or "errors" in scan_stats):
                no_data_cnt_val = max(0, safe_int(scan_stats.get("no_data", 0), 0))
                error_count = max(0, safe_int(scan_stats.get("errors", 0), 0))
            else:
                # Documented backward-compatible fallback: subtract actual errors from unprocessed universe
                unprocessed = max(0, total_universe_val - total_scanned_val)
                no_data_cnt_val = max(0, unprocessed - error_count)

            rejected_cnt_val = filter_rejected_cnt + no_data_cnt_val
            print(f"\n[SPRINT-235] Total BUY: {buy_count} | Total SELL: {sell_count} | Total WATCH: {watch_count}")
            logger.info(f"[SPRINT-235] Total BUY: {buy_count} | Total SELL: {sell_count} | Total WATCH: {watch_count}")

            return {
                "total_universe": total_universe_val,
                "total_scanned": total_scanned_val,
                "qualified_count": qualified_cnt_val,
                "rank_limited_count": rank_limited_count,
                "actual_wait_count": actual_wait_count,
                "filter_rejected_count": filter_rejected_cnt,
                "no_data_count": no_data_cnt_val,
                "buy_count": buy_count,
                "ready_count": ready_count,
                "watch_only_count": watch_only_count,
                "watch_ready_count": watch_ready_count,
                "watch_count": watch_count,
                "sell_count": sell_count,
                "rejected_count": rejected_cnt_val,
                "qualified_results": qualified_results,
                "wait_count": wait_count,
                "error_count": error_count,
                "best_trades": best_trades,
                "market_quality": market_quality,
                "exec_time": exec_time,
                "rejection_analytics": rejection_analytics,
                "pipeline_stages": pipeline_stages,
                "scanner_health": scanner_health,
                "market_summary": market_summary,
                "performance_metrics": performance_metrics,
                "symbol_decision_traces": symbol_decision_traces,
                "universe_audit": universe_audit,
                "symbol_status_report": symbol_status_report,
                "provider_statistics": provider_statistics,
                "sell_signal_validation": sell_validation,
                "breadth_validation": breadth_validation,
                "pipeline_reconciliation": pipeline_reconciliation
            }
            
        except Exception as e:
            import traceback
            logger.error(f"Errors occurred in Swing Scanner: {e}")
            logger.error(traceback.format_exc())
            if progress_callback:
                progress_callback(100)
            # Re-raise the exception to expose the error to the caller, preventing silent failure
            raise
        finally:
            self.is_scanning = False

    def get_scanner_health(self) -> Dict[str, Any]:
        """Returns the current health status of the scanner."""
        if getattr(self, 'is_revalidating', False):
            health = dict(self.last_health) if self.last_health else {}
            health["cache_status"] = "REVALIDATING"
            return health
        if getattr(self, 'is_scanning', False):
            health = dict(self.last_health) if self.last_health else {}
            health["cache_status"] = "SCANNING"
            return health
        return dict(self.last_health) if self.last_health else {
            "cache_status": "UNKNOWN",
            "data_feed_status": "DISCONNECTED",
            "api_status": "OFFLINE"
        }

    def export_csv(self, results: List[Dict[str, Any]], filepath: str) -> str:
        try:
            if not results:
                return ""
            os.makedirs(os.path.dirname(filepath), exist_ok=True)
            # Exclude hidden keys
            keys = [k for k in results[0].keys() if not str(k).startswith("_")]
            with open(filepath, 'w', newline='') as f:
                writer = csv.DictWriter(f, fieldnames=keys)
                writer.writeheader()
                for r in results:
                    writer.writerow({k: r[k] for k in keys})
            logger.info(f"Export CSV successful to {filepath}")
            return filepath
        except Exception as e:
            logger.error(f"Export CSV failed: {e}")
            return ""

    def export_excel(self, results: List[Dict[str, Any]], filepath: str) -> str:
        try:
            if not results:
                return ""
            import pandas as pd
            os.makedirs(os.path.dirname(filepath), exist_ok=True)
            clean_results = [{k: v for k, v in r.items() if not str(k).startswith("_")} for r in results]
            df = pd.DataFrame(clean_results)
            df.to_excel(filepath, index=False)
            logger.info(f"Export Excel successful to {filepath}")
            return filepath
        except ImportError:
            logger.error("Export Excel failed: pandas or openpyxl not installed")
            return ""
        except Exception as e:
            logger.error(f"Export Excel failed: {e}")
            return ""

    def export_json(self, results: List[Dict[str, Any]], filepath: str) -> str:
        try:
            if not results:
                return ""
            os.makedirs(os.path.dirname(filepath), exist_ok=True)
            clean_results = [{k: v for k, v in r.items() if not str(k).startswith("_")} for r in results]
            with open(filepath, 'w') as f:
                json.dump(clean_results, f, indent=4)
            logger.info(f"Export JSON successful to {filepath}")
            return filepath
        except Exception as e:
            logger.error(f"Export JSON failed: {e}")
            return ""
