import logging
import os
import threading
import time
import uuid
from typing import Dict, Any, List, Optional, Tuple
from datetime import datetime

from market.data_provider import MarketDataProvider, OHLCV, MarketStatus
from market.yahoo_provider import YahooFinanceProvider
from market.paytm_provider import PaytmMoneyProvider, ProvenanceOHLCVList, _canonical_symbol_key
from market.paytm_identity import PaytmWebSocketPreference
from market.provider_health_manager import ProviderHealthManager

logger = logging.getLogger(__name__)

class MarketDataManager(MarketDataProvider):
    """
    Enterprise Unified Market Data Manager (v7.4.0).
    
    Routing Matrix (TASK-4):
    - Swing Scanner -> Yahoo ONLY (Historical Daily / Weekly)
    - Intraday / F&O / Breakout / High Volume Scanners -> Paytm ONLY
    - Paper Trading / Broker Preview -> Paytm ONLY
    """
    
    def __init__(
        self,
        yahoo_provider=None,
        paytm_provider=None,
        dhan_provider=None,
        angel_provider=None,
        config=None
    ):
        self.logger = logging.getLogger(self.__class__.__name__)
        self.yahoo = yahoo_provider or YahooFinanceProvider()
        if paytm_provider is None:
            self.paytm = PaytmMoneyProvider()
            self.paytm.fallback = self.yahoo
        else:
            self.paytm = paytm_provider
        self.dhan = dhan_provider

        # Resolve configuration and active market provider
        if config is not None:
            self.config = config
        else:
            try:
                from config.config import AppConfig
                self.config = AppConfig()
                self.config.load()
            except Exception as e:
                self.logger.debug(f"Could not load AppConfig: {e}")
                self.config = None

        env_provider = os.environ.get("MARKET_PROVIDER")
        if env_provider and env_provider.strip():
            self.market_provider = env_provider.strip().lower()
        elif self.config and hasattr(self.config, "market_provider") and self.config.market_provider:
            self.market_provider = str(self.config.market_provider).strip().lower()
        else:
            self.market_provider = "paytm"

        # Angel One Provider initialization (lazy, zero eager login)
        if angel_provider is not None:
            self.angel = angel_provider
        elif self.market_provider == "angel":
            try:
                from market.angel_provider import AngelOneProvider
                self.angel = AngelOneProvider()
            except Exception as e:
                self.logger.warning(f"Could not initialize AngelOneProvider: {e}")
                self.angel = None
        else:
            self.angel = None

        self.rest_fallback_count = 0
        self.health_manager = ProviderHealthManager.get_instance()
        self._prov_lock = threading.RLock()
        self._manager_ohlcv_provenance: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def connect(self) -> bool:
        if self.market_provider == "angel":
            if not self.angel:
                self.logger.error("Cannot connect: market_provider is 'angel' but AngelOneProvider is not initialized.")
                return False

            # AngelOneProvider determines authoritative primary connection result without cross-provider fallback
            try:
                angel_connected = bool(self.angel.connect())
            except Exception as e:
                self.logger.error(f"AngelOneProvider connection error: {e}")
                angel_connected = False

            return angel_connected

        # Default / Paytm mode: Preserve existing connection lifecycle exactly
        c1 = self.yahoo.connect() if self.yahoo else True
        c2 = self.paytm.connect() if self.paytm else True
        return c1 and c2

    def disconnect(self) -> bool:
        d1 = self.yahoo.disconnect() if self.yahoo else True
        d2 = self.paytm.disconnect() if self.paytm else True
        d3 = self.angel.disconnect() if self.angel else True
        return d1 and d2 and d3

    def is_connected(self) -> bool:
        if self.market_provider == "angel":
            return bool(self.angel and self.angel.is_connected())
        return (self.yahoo is not None and self.yahoo.is_connected()) or (self.paytm is not None and self.paytm.is_connected())

    def get_historical(self, symbol: str, interval: str = "1d", period: str = "3mo") -> Any:
        """
        Historical OHLCV routing:
        - BSE symbols (*.BO) -> Yahoo ONLY directly
        - Daily ('1d') -> Paytm Money primary (with transparent Yahoo fallback)
        - Weekly / Monthly ('1wk', '1mo') -> Yahoo ONLY
        """
        norm_sym = str(symbol or "").strip().upper()
        if norm_sym.endswith(".BO"):
            if interval == "1d" and period == "3mo":
                return self.get_ohlcv(symbol, interval=interval, period=period)
            self.logger.debug(f"MarketDataManager: BSE OHLCV ({interval}) for {symbol} routed directly to Yahoo Finance")
            if self.yahoo:
                candles = self.yahoo.get_ohlcv(symbol, interval=interval, period=period)
                return self._wrap_ohlcv_result(symbol, interval, candles, "YahooFinance", verified_open=True)
            raise NotImplementedError("Yahoo Provider is not initialized for historical data.")

        if self.market_provider == "angel":
            if not self.angel:
                return self._wrap_ohlcv_result(symbol, interval, [], "AngelOne", verified_open=False)
            self.logger.debug(f"MarketDataManager: Historical OHLCV ({interval}) for {symbol} routed to Angel One")
            try:
                candles = self.angel.get_historical(symbol, interval=interval, period=period)
                if candles and isinstance(candles, (list, tuple)) and len(candles) > 0:
                    return self._wrap_ohlcv_result(symbol, interval, candles, "AngelOne", verified_open=False)
                self.logger.debug(f"Angel historical returned empty for {symbol}.")
            except Exception as e:
                self.logger.warning(f"Angel historical error for {symbol}: {e}.")
            return self._wrap_ohlcv_result(symbol, interval, [], "AngelOne", verified_open=False)

        if interval == "1d":
            self.logger.debug(f"MarketDataManager: Daily OHLCV ('1d') for {symbol} routed to Paytm Money")
            if self.paytm:
                return self.paytm.get_ohlcv(symbol, interval=interval, period=period)
        self.logger.debug(f"MarketDataManager: Historical OHLCV ({interval}) for {symbol} routed to Yahoo Finance")
        if self.yahoo:
            return self.yahoo.get_ohlcv(symbol, interval=interval, period=period)
        raise NotImplementedError("Yahoo Provider is not initialized for historical data.")

    def get_history(self, symbol: str, interval: str = "1d", period: str = "3mo") -> Any:
        """Alias for get_historical to ensure 100% backward compatibility."""
        return self.get_historical(symbol, interval=interval, period=period)

    @property
    def last_ohlcv_status(self) -> Dict[str, Any]:
        """Expose underlying provider OHLCV fallback and source metadata."""
        return getattr(self.paytm, "last_ohlcv_status", {})

    @property
    def ohlcv_provenance_by_key(self) -> Dict[Tuple[str, str], Dict[str, Any]]:
        """Thread-safe snapshot of (canonical_symbol, interval) OHLCV provenance."""
        merged: Dict[Tuple[str, str], Dict[str, Any]] = {}
        paytm_prov = getattr(self.paytm, "ohlcv_provenance_by_key", None)
        paytm_lock = getattr(self.paytm, "_meta_lock", None)
        if isinstance(paytm_prov, dict):
            if paytm_lock is not None:
                with paytm_lock:
                    for k, v in paytm_prov.items():
                        if isinstance(v, dict):
                            merged[k] = dict(v)
            else:
                for k, v in paytm_prov.items():
                    if isinstance(v, dict):
                        merged[k] = dict(v)
        with self._prov_lock:
            for k, v in self._manager_ohlcv_provenance.items():
                if isinstance(v, dict):
                    merged[k] = dict(v)
        return merged

    def _wrap_ohlcv_result(
        self,
        symbol: str,
        interval: str,
        candles: Any,
        provider_name: str,
        *,
        fallback_used: bool = False,
        verified_open: bool = False,
    ) -> ProvenanceOHLCVList:
        if isinstance(candles, ProvenanceOHLCVList):
            return candles
        candle_list = list(candles) if isinstance(candles, (list, tuple)) else []
        canon_sym = _canonical_symbol_key(symbol)
        norm_interval = str(interval or "").strip().lower()
        newest_ts = None
        if candle_list and hasattr(candle_list[-1], "timestamp"):
            ts_obj = candle_list[-1].timestamp
            newest_ts = ts_obj.isoformat() if hasattr(ts_obj, "isoformat") else str(ts_obj)
        ts_type = "open" if (verified_open and candle_list and norm_interval in ("5m", "15m")) else None
        record = {
            "request_id": uuid.uuid4().hex,
            "symbol": symbol,
            "canonical_symbol": canon_sym,
            "interval": norm_interval,
            "provider": provider_name,
            "fallback_used": fallback_used,
            "candle_count": len(candle_list),
            "newest_candle_timestamp": newest_ts,
            "candle_timestamp_type": ts_type,
        }
        if canon_sym and norm_interval:
            with self._prov_lock:
                self._manager_ohlcv_provenance[(canon_sym, norm_interval)] = dict(record)
        return ProvenanceOHLCVList(candle_list, provenance=record)

    def get_intraday(self, symbol: str, interval: str = "15m", period: str = "5d") -> Any:
        """
        Live Intraday routing -> Paytm ONLY (TASK-4). NO FALLBACK TO YAHOO (TASK-7).
        BSE symbols (*.BO) -> Yahoo ONLY directly.
        """
        norm_sym = str(symbol or "").strip().upper()
        if norm_sym.endswith(".BO"):
            self.logger.debug(f"MarketDataManager: BSE Intraday ({interval}) for {symbol} routed directly to Yahoo Finance")
            if self.yahoo:
                candles = self.yahoo.get_ohlcv(symbol, interval=interval, period=period)
                return self._wrap_ohlcv_result(symbol, interval, candles, "YahooFinance", verified_open=True)
            raise NotImplementedError("Yahoo Provider is not initialized for historical data.")

        if self.market_provider == "angel":
            if not self.angel:
                return self._wrap_ohlcv_result(symbol, interval, [], "AngelOne", verified_open=False)
            self.logger.debug(f"MarketDataManager: Live Intraday ({interval}) for {symbol} routed to Angel One")
            try:
                candles = self.angel.get_intraday(symbol, interval=interval, period=period)
                if candles and isinstance(candles, (list, tuple)) and len(candles) > 0:
                    return self._wrap_ohlcv_result(symbol, interval, candles, "AngelOne", verified_open=False)
                self.logger.debug(f"Angel intraday returned empty for {symbol}.")
            except Exception as e:
                self.logger.warning(f"Angel intraday error for {symbol}: {e}.")
            return self._wrap_ohlcv_result(symbol, interval, [], "AngelOne", verified_open=False)

        self.logger.debug(f"MarketDataManager: Live Intraday for {symbol} routed to Paytm Money")
        if self.paytm:
            return self.paytm.get_intraday(symbol, interval=interval, period=period)
        self.logger.warning(f"Paytm Provider unavailable for {symbol}. Returning 'LIVE DATA UNAVAILABLE'")
        return []

    def get_ohlcv(self, symbol: str, interval: str = "1d", period: str = "3mo") -> Any:
        """
        Unified get_ohlcv routing based on interval/period:
        - BSE symbols (*.BO) -> Yahoo ONLY directly for all intervals
        - Daily ('1d') -> Paytm primary (with transparent Yahoo fallback)
        - Weekly / Monthly -> Yahoo ONLY
        - Intraday (1m, 5m, 15m, 1h) -> Paytm ONLY
        """
        norm_sym = str(symbol or "").strip().upper()
        if norm_sym.endswith(".BO"):
            if interval == "1d" and period == "3mo":
                # BSE Daily 3mo: Yahoo Primary -> Dhan Secondary Fallback (STEP 244-B)
                yahoo_candles = []
                if self.yahoo:
                    try:
                        res = self.yahoo.get_ohlcv(symbol, interval=interval, period=period)
                        yahoo_candles = res if isinstance(res, (list, tuple)) else []
                    except Exception as e:
                        self.logger.warning(f"MarketDataManager: Yahoo fetch error for BSE symbol {symbol}: {e}")
                        yahoo_candles = []
                else:
                    raise NotImplementedError("Yahoo Provider is not initialized for historical data.")

                if len(yahoo_candles) >= 30:
                    return yahoo_candles

                # Dhan Secondary Fallback
                dhan_candles = []
                if self.dhan is not None and hasattr(self.dhan, "get_daily_candles") and callable(self.dhan.get_daily_candles):
                    try:
                        self.logger.debug(
                            f"MarketDataManager: Yahoo returned insufficient candles ({len(yahoo_candles)}) "
                            f"for BSE symbol {symbol}. Trying Dhan fallback."
                        )
                        res = self.dhan.get_daily_candles(symbol=symbol, interval="1d", period="3mo")
                        dhan_candles = res if isinstance(res, (list, tuple)) else []
                    except Exception as e:
                        self.logger.warning(f"MarketDataManager: Dhan fallback exception for BSE symbol {symbol}: {e}")
                        dhan_candles = []

                if len(dhan_candles) >= 30:
                    self.logger.info(
                        f"MarketDataManager: Dhan fallback provided sufficient BSE candles ({len(dhan_candles)}) for {symbol}"
                    )
                    return dhan_candles

                # Partial Data Compatibility: prefer more informative non-empty result
                if len(dhan_candles) > len(yahoo_candles):
                    return dhan_candles
                elif len(yahoo_candles) > 0:
                    return yahoo_candles
                return []

            self.logger.debug(f"MarketDataManager: BSE OHLCV ({interval}) for {symbol} routed directly to Yahoo Finance")
            if self.yahoo:
                candles = self.yahoo.get_ohlcv(symbol, interval=interval, period=period)
                return self._wrap_ohlcv_result(symbol, interval, candles, "YahooFinance", verified_open=True)
            raise NotImplementedError("Yahoo Provider is not initialized for historical data.")

        if interval in ["1d", "1wk", "1mo"] or period in ["1mo", "3mo", "6mo", "1y", "2y", "5y", "max"]:
            return self.get_historical(symbol, interval=interval, period=period)
        else:
            return self.get_intraday(symbol, interval=interval, period=period)

    def pre_cache(self, symbols: List[str], interval: str = "1d", period: str = "3mo") -> bool:
        """
        Unified pre-cache routing:
        - BSE symbols (*.BO) -> Yahoo Finance ONLY directly
        - Intraday ('5m', '15m') -> Paytm Money primary (transparently populating Paytm fallback cache)
        - Historical / MTF ('1h', '1wk', '1mo') -> Yahoo Finance ONLY
        - Daily ('1d') -> Paytm Money primary (with transparent Yahoo fallback)
        - Unrelated / Stream intervals -> Subscribe Paytm WebSocket stream
        """
        if not symbols:
            return True

        # Partition into BSE (*.BO) and non-BSE symbols
        bse_symbols = [s for s in symbols if str(s or "").strip().upper().endswith(".BO")]
        non_bse_symbols = [s for s in symbols if not str(s or "").strip().upper().endswith(".BO")]

        bse_success = True
        if bse_symbols:
            if self.yahoo and hasattr(self.yahoo, "pre_cache"):
                res = self.yahoo.pre_cache(bse_symbols, interval=interval, period=period)
                bse_success = True if res is None else bool(res)

        if not non_bse_symbols:
            return bse_success

        if self.market_provider == "angel":
            if not self.angel or not hasattr(self.angel, "pre_cache"):
                return False
            try:
                res = self.angel.pre_cache(non_bse_symbols, interval=interval, period=period)
                if isinstance(res, dict):
                    return bool(res.get("succeeded", 0) > 0 or res.get("total", 0) == 0)
                return True
            except Exception as e:
                self.logger.warning(f"Angel pre_cache error: {e}.")
                return False

        norm_interval = str(interval).lower().strip()

        if norm_interval in ["5m", "15m"]:
            if self.paytm and hasattr(self.paytm, "pre_cache"):
                res = self.paytm.pre_cache(non_bse_symbols, interval=interval, period=period)
                return True if res is None else bool(res)
            elif self.paytm and hasattr(getattr(self.paytm, "fallback", None), "pre_cache"):
                res = self.paytm.fallback.pre_cache(non_bse_symbols, interval=interval, period=period)
                return True if res is None else bool(res)
            elif self.yahoo and hasattr(self.yahoo, "pre_cache"):
                res = self.yahoo.pre_cache(non_bse_symbols, interval=interval, period=period)
                return True if res is None else bool(res)

        elif norm_interval in ["1h", "1wk", "1mo"]:
            if self.yahoo and hasattr(self.yahoo, "pre_cache"):
                res = self.yahoo.pre_cache(non_bse_symbols, interval=interval, period=period)
                return True if res is None else bool(res)

        elif norm_interval in ["1d", "daily"]:
            dispatched = False
            if self.paytm and hasattr(self.paytm, "pre_cache"):
                self.paytm.pre_cache(non_bse_symbols, interval=interval, period=period)
                dispatched = True
            elif self.paytm and hasattr(getattr(self.paytm, "fallback", None), "pre_cache"):
                self.paytm.fallback.pre_cache(non_bse_symbols, interval=interval, period=period)
                dispatched = True

            if self.yahoo and hasattr(self.yahoo, "pre_cache"):
                paytm_fb = getattr(self.paytm, "fallback", None)
                if paytm_fb is not self.yahoo or not dispatched:
                    self.yahoo.pre_cache(non_bse_symbols, interval=interval, period=period)
                    dispatched = True
            return True if dispatched else True

        else:
            return bool(self.subscribe(non_bse_symbols))

        return True

    def get_last_price(self, symbol: str) -> float:
        """
        LTP routing -> Paytm ONLY for Live (TASK-4).
        BSE symbols (*.BO) -> Yahoo ONLY directly.
        """
        norm_sym = str(symbol or "").strip().upper()
        if norm_sym.endswith(".BO"):
            if self.yahoo:
                return self.yahoo.get_last_price(symbol)
            return 0.0

        if self.market_provider == "angel":
            if not self.angel:
                return 0.0
            try:
                angel_ltp = self.angel.get_last_price(symbol)
                if angel_ltp > 0.0:
                    return angel_ltp
                self.logger.debug(f"Angel LTP returned {angel_ltp} for {symbol}.")
            except Exception as e:
                self.logger.warning(f"Angel LTP query failed for {symbol}: {e}.")
            return 0.0

        if self.paytm:
            if hasattr(self.paytm, 'ws_cache') and self.paytm.ws_cache:
                sec_id = symbol.replace('.NS', '')
                price = self.paytm.ws_cache.get_cached_ltp(sec_id)
                if price > 0:
                    return price
            return self.paytm.get_last_price(symbol)
        if self.yahoo:
            return self.yahoo.get_last_price(symbol)
        return 0.0

    def get_volume(self, symbol: str) -> int:
        norm_sym = str(symbol or "").strip().upper()
        if norm_sym.endswith(".BO"):
            if self.yahoo:
                return self.yahoo.get_volume(symbol)
            return 0

        if self.market_provider == "angel":
            if not self.angel:
                return 0
            try:
                v = self.angel.get_volume(symbol)
                return int(v) if v > 0 else 0
            except Exception as e:
                self.logger.debug(f"Angel volume fetch failed for {symbol}: {e}")
                return 0

        if self.paytm:
            return self.paytm.get_volume(symbol)
        if self.yahoo:
            return self.yahoo.get_volume(symbol)
        return 0

    def get_live_price(self, symbol: str) -> float:
        return self.get_last_price(symbol)

    def get_live_quote(self, symbol: str) -> Dict[str, Any]:
        norm_sym = str(symbol or "").strip().upper()
        if norm_sym.endswith(".BO"):
            return {"ltp": self.get_last_price(symbol), "volume": self.get_volume(symbol)}

        if self.market_provider == "angel":
            if not self.angel:
                return {"symbol": symbol, "ltp": 0.0, "last_price": 0.0, "volume": 0, "provider": "AngelOne", "is_valid": False}
            try:
                q = self.angel.get_quote(symbol)
                if isinstance(q, dict) and q.get("is_valid", False) and float(q.get("last_price", 0.0)) > 0.0:
                    q_res = dict(q)
                    q_res["ltp"] = q_res["last_price"]
                    return q_res
                self.logger.debug(f"Angel quote invalid for {symbol}.")
            except Exception as e:
                self.logger.warning(f"Angel quote query failed for {symbol}: {e}.")
            return {"symbol": symbol, "ltp": 0.0, "last_price": 0.0, "volume": 0, "provider": "AngelOne", "is_valid": False}

        if self.paytm:
            return self.paytm.get_quote(symbol)
        return {"ltp": self.get_last_price(symbol), "volume": self.get_volume(symbol)}

    def get_quote(self, symbol: str) -> Dict[str, Any]:
        return self.get_live_quote(symbol)

    def get_market_status(self) -> MarketStatus:
        if self.paytm:
            return self.paytm.get_market_status()
        if self.yahoo:
            return self.yahoo.get_market_status()
        return MarketStatus(is_open=True, status_message="Market Status Operational")

    def get_option_chain(self, symbol: str, expiry: Optional[str] = None) -> Any:
        if self.dhan and hasattr(self.dhan, 'get_option_chain'):
            return self.dhan.get_option_chain(symbol, expiry)
        if self.paytm and hasattr(self.paytm, 'get_option_chain'):
            return self.paytm.get_option_chain(symbol, expiry)
        return {}

    def _resolve_paytm_security_ids(self, symbols: List[str]) -> List[str]:
        """Resolves NSE symbols to deduplicated numeric Paytm security IDs."""
        if not self.paytm:
            return []
        resolved: List[str] = []
        seen = set()
        for sym in symbols:
            if hasattr(self.paytm, "_get_security_id"):
                sec_id = str(self.paytm._get_security_id(sym) or "").strip()
            else:
                sec_id = str(sym or "").strip()
            if not sec_id or not sec_id.isdigit():
                continue
            if sec_id not in seen:
                seen.add(sec_id)
                resolved.append(sec_id)
        return resolved

    @staticmethod
    def _resolve_paytm_candidate_identity(
        catalogue: Any,
        *,
        exchange: str,
        segment: Optional[str],
        instrument_type: str,
        symbol: Optional[str] = None,
        index_name: Optional[str] = None,
        expiry_date: Optional[str] = None,
        strike_price: Optional[str] = None,
        series: Optional[str] = None,
    ):
        """Resolve one exact Security Master candidate into a typed identity.

        This additive helper is deliberately dormant: no current subscribe,
        quote, cache, provider, or order path calls it. It accepts only the
        strict parsed catalogue and never falls back to numeric IDs, raw
        symbols, Dhan mappings, or first/nearest candidates.

        Index-reference rows (instrument_type="I") are resolved by exact name;
        contract rows are resolved by the full symbol/exchange/segment/type
        scope, including exact derivative expiry/strike requirements. The
        returned identity is a market-data candidate descriptor only; it does
        not prove vendor approval, WebSocket scripType mapping, or order
        eligibility.
        """
        from market.paytm_identity import PaytmSecurityIdentity
        from strategy.uts.paytm_security_master import (
            PAYTM_INDEX_INSTRUMENT_TYPE,
            PaytmSecurityMasterCatalogue,
            PaytmSecurityMasterResolutionError,
        )

        if not isinstance(catalogue, PaytmSecurityMasterCatalogue):
            raise TypeError("catalogue must be a PaytmSecurityMasterCatalogue")

        resolved_exchange = str(exchange or "").strip().upper()
        resolved_type = str(instrument_type or "").strip().upper()
        if not resolved_exchange:
            raise PaytmSecurityMasterResolutionError(
                "Paytm exchange is required for candidate identity resolution"
            )
        if not resolved_type:
            raise PaytmSecurityMasterResolutionError(
                "Paytm instrument_type is required for candidate identity resolution"
            )

        if resolved_type == PAYTM_INDEX_INSTRUMENT_TYPE:
            if segment not in (None, ""):
                raise PaytmSecurityMasterResolutionError(
                    "Paytm index-reference candidate must have a blank segment"
                )
            if symbol is not None:
                raise PaytmSecurityMasterResolutionError(
                    "Paytm index-reference candidate must be resolved by index_name, not symbol"
                )
            if not isinstance(index_name, str) or not index_name.strip():
                raise PaytmSecurityMasterResolutionError(
                    "Paytm index-reference candidate requires an exact index_name"
                )
            matches = catalogue.find_index_by_name(
                index_name.strip(), exchange=resolved_exchange
            )
            if not matches:
                raise PaytmSecurityMasterResolutionError(
                    "Paytm index name did not resolve in the requested exchange"
                )
            if len(matches) != 1:
                raise PaytmSecurityMasterResolutionError(
                    f"Paytm index name is ambiguous ({len(matches)} candidates)"
                )
            record = matches[0]
        else:
            if not isinstance(segment, str) or not segment.strip():
                raise PaytmSecurityMasterResolutionError(
                    "Paytm contract candidate requires an exact segment"
                )
            if not isinstance(symbol, str) or not symbol.strip():
                raise PaytmSecurityMasterResolutionError(
                    "Paytm contract candidate requires an exact symbol"
                )
            if index_name is not None:
                raise PaytmSecurityMasterResolutionError(
                    "index_name is valid only for Paytm index-reference candidates"
                )
            record = catalogue.resolve_unique_by_symbol(
                symbol.strip(),
                exchange=resolved_exchange,
                segment=segment.strip(),
                instrument_type=resolved_type,
                expiry_date=expiry_date,
                strike_price=strike_price,
                series=series,
            )

        return PaytmSecurityIdentity(
            exchange=record.exchange,
            segment=record.segment,
            instrument_type=record.instrument_type,
            security_id=record.security_id,
        )

    @staticmethod
    def _validate_paytm_websocket_preferences(
        preferences: List[PaytmWebSocketPreference],
    ) -> List[PaytmWebSocketPreference]:
        """Validate and snapshot explicit typed descriptors without resolving symbols."""
        if preferences is None:
            raise TypeError("preferences must contain PaytmWebSocketPreference values")
        try:
            requested = list(preferences)
        except TypeError as exc:
            raise TypeError("preferences must be an iterable of PaytmWebSocketPreference values") from exc
        if any(not isinstance(item, PaytmWebSocketPreference) for item in requested):
            raise TypeError("every preference must be a PaytmWebSocketPreference")
        return requested

    def _get_paytm_typed_ws_cache(self):
        """Return only the explicit Paytm typed WebSocket boundary; never legacy fallback."""
        if getattr(self, "market_provider", None) == "angel" or self.paytm is None:
            return None
        return getattr(self.paytm, "ws_cache", None)

    def subscribe_paytm_preferences(
        self, preferences: List[PaytmWebSocketPreference]
    ) -> bool:
        """Pass explicit typed descriptors through to Paytm without ID conversion."""
        requested = self._validate_paytm_websocket_preferences(preferences)
        ws_cache = self._get_paytm_typed_ws_cache()
        subscribe_typed = getattr(ws_cache, "subscribe_preferences", None)
        if not callable(subscribe_typed):
            return False
        return bool(subscribe_typed(requested))

    def unsubscribe_paytm_preferences(
        self, preferences: List[PaytmWebSocketPreference]
    ) -> bool:
        """Unsubscribe only the exact typed Paytm preference descriptors supplied."""
        requested = self._validate_paytm_websocket_preferences(preferences)
        ws_cache = self._get_paytm_typed_ws_cache()
        unsubscribe_typed = getattr(ws_cache, "unsubscribe_preferences", None)
        if not callable(unsubscribe_typed):
            return False
        return bool(unsubscribe_typed(requested))

    def get_paytm_ltp_for_preference(
        self, preference: PaytmWebSocketPreference
    ) -> float:
        """Read typed LTP by exact preference; never fall back to a bare security ID."""
        requested = self._validate_paytm_websocket_preferences([preference])[0:1]
        if not requested:
            return 0.0
        ws_cache = self._get_paytm_typed_ws_cache()
        getter = getattr(ws_cache, "get_cached_ltp_for_preference", None)
        return getter(requested[0]) if callable(getter) else 0.0

    def get_paytm_volume_for_preference(
        self, preference: PaytmWebSocketPreference
    ) -> int:
        """Read typed volume by exact preference; never fall back to a bare security ID."""
        requested = self._validate_paytm_websocket_preferences([preference])[0:1]
        if not requested:
            return 0
        ws_cache = self._get_paytm_typed_ws_cache()
        getter = getattr(ws_cache, "get_cached_vol_for_preference", None)
        return getter(requested[0]) if callable(getter) else 0

    def get_paytm_tick_metadata_for_preference(
        self, preference: PaytmWebSocketPreference
    ) -> Optional[Dict[str, Any]]:
        """Read typed observation metadata by exact preference; no bare-ID fallback."""
        requested = self._validate_paytm_websocket_preferences([preference])[0:1]
        if not requested:
            return None
        ws_cache = self._get_paytm_typed_ws_cache()
        getter = getattr(ws_cache, "get_cached_tick_metadata_for_preference", None)
        return getter(requested[0]) if callable(getter) else None

    def subscribe(self, symbols: List[str]) -> bool:
        non_bse = [s for s in symbols if not str(s or "").strip().upper().endswith(".BO")]
        if not non_bse:
            return True
        if self.paytm and hasattr(self.paytm, 'ws_cache') and self.paytm.ws_cache:
            sec_ids = self._resolve_paytm_security_ids(non_bse)
            if not sec_ids:
                return False
            self.paytm.ws_cache.subscribe(sec_ids)
            return True
        return False

    def unsubscribe(self, symbols: List[str]) -> bool:
        non_bse = [s for s in symbols if not str(s or "").strip().upper().endswith(".BO")]
        if not non_bse:
            return True
        if self.paytm and hasattr(self.paytm, 'ws_cache') and self.paytm.ws_cache:
            sec_ids = self._resolve_paytm_security_ids(non_bse)
            if not sec_ids:
                return False
            self.paytm.ws_cache.unsubscribe(sec_ids)
            return True
        return False

    def health(self) -> Dict[str, Any]:
        if self.market_provider == "angel" and self.angel:
            try:
                self.health_manager.update_provider_health(
                    "AngelOne",
                    status="HEALTHY" if self.angel.is_connected() else "DISCONNECTED",
                    latency_ms=self.angel.latency(),
                )
            except Exception:
                pass
        return self.health_manager.get_health_report()

    def latency(self) -> float:
        if self.market_provider == "angel" and self.angel:
            try:
                return self.angel.latency()
            except Exception:
                pass
        return self.paytm.latency() if self.paytm else 15.0
