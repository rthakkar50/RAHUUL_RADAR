"""
Yahoo Finance data provider implementation for RAHUUL_RADAR.
Implements robust, production-ready market data fetching using the yfinance library.
"""
import time
import yfinance as yf
import pandas as pd
from typing import List, Dict, Any, Optional, Tuple
from datetime import datetime
import threading
import requests

from market.data_provider import MarketDataProvider, OHLCV, MarketStatus
from utils.logger import get_logger

from urllib3.util import Retry
from requests.adapters import HTTPAdapter

try:
    from yfinance.exceptions import YFRateLimitError, YFInvalidPeriodError
except ImportError:
    YFRateLimitError = None
    YFInvalidPeriodError = None

logger = get_logger(__name__)

# Pre-cache rate-limit protection and pacing constants
DEFAULT_PRECACHE_CHUNK_SIZE = 25
DEFAULT_PRECACHE_CHUNK_DELAY = 0.35  # Controlled 350ms pacing between completed batches
DEFAULT_PRECACHE_MAX_RETRIES = 2     # Maximum 2 retries after initial attempt (3 total attempts)
DEFAULT_PRECACHE_BACKOFF_DELAYS = [2.0, 4.0]  # Exponential backoff: 2s for 1st retry, 4s for 2nd retry
DEFAULT_NEGATIVE_CACHE_TTL = 300  # 5 minutes bounded negative cache TTL for failed/missing fetches

# Cache sufficiency thresholds (STEP 240-B)
MIN_CANDLES_DAILY_3MO = 30
MIN_CANDLES_WEEKLY_1Y = 20
MIN_CANDLES_INTRADAY = 20

RECOGNIZED_INTRADAY_INTERVALS = {"1m", "2m", "5m", "15m", "30m", "60m", "90m", "1h"}


def get_minimum_candles(interval: Optional[str], period: Optional[str]) -> int:
    """
    Returns the minimum required OHLCV candle count for cache qualification.
    - Daily (1d, 3mo): 30 candles
    - Weekly (1wk, 1y): 20 candles
    - Recognized Intraday intervals: 20 candles
    - Other interval/period: 1 candle (preserves existing behaviour for single-day queries)
    """
    norm_interval = str(interval or "").strip().lower()
    norm_period = str(period or "").strip().lower()

    if norm_interval == "1d" and norm_period == "3mo":
        return MIN_CANDLES_DAILY_3MO
    if norm_interval == "1wk" and norm_period == "1y":
        return MIN_CANDLES_WEEKLY_1Y
    if norm_interval in RECOGNIZED_INTRADAY_INTERVALS:
        return MIN_CANDLES_INTRADAY
    return 1


def is_cache_entry_sufficient(
    data: Any,
    interval: Optional[str] = None,
    period: Optional[str] = None,
    cache_key: Optional[str] = None,
) -> bool:
    """
    Validates whether an OHLCV dataset meets the minimum candle depth threshold.
    Resolves interval and period from explicit arguments, entry metadata, or cache_key.
    """
    if not isinstance(data, (list, tuple)) or not data:
        return False

    if not interval or not period:
        if cache_key:
            parts = cache_key.rsplit("_", 2)
            if len(parts) == 3:
                interval = interval or parts[1]
                period = period or parts[2]

    min_required = get_minimum_candles(interval, period)
    return len(data) >= min_required


def is_transient_error(e: Exception) -> bool:
    """
    Determines whether an exception is a transient error eligible for bounded retry.
    Transient errors include:
    - HTTP 429 / Too Many Requests (via status_code or error message)
    - yfinance.exceptions.YFRateLimitError
    - Connection timeouts (requests.exceptions.Timeout, TimeoutError)
    - Transient connection errors (requests.exceptions.ConnectionError, ConnectionResetError, etc.)

    Permanent errors (e.g. ValueError, TypeError, KeyError, 400 Bad Request, 404 Not Found,
    YFInvalidPeriodError) are never retried.
    """
    if isinstance(e, (ValueError, TypeError, KeyError, AttributeError, IndexError)):
        return False

    if YFInvalidPeriodError is not None and isinstance(e, YFInvalidPeriodError):
        return False

    # Check HTTP response status code if available
    status_code = getattr(getattr(e, "response", None), "status_code", None)
    if status_code in (400, 401, 403, 404, 422):
        return False
    if status_code == 429:
        return True

    # yfinance specific rate limit error
    if YFRateLimitError is not None and isinstance(e, YFRateLimitError):
        return True

    # Timeout exceptions
    if isinstance(e, (requests.exceptions.Timeout, TimeoutError)):
        return True

    # Connection exceptions
    if isinstance(e, (requests.exceptions.ConnectionError, ConnectionResetError, ConnectionRefusedError, ConnectionAbortedError)):
        return True

    err_str = str(e).lower()
    # Permanent error keywords
    if "404" in err_str or "not found" in err_str or "invalid period" in err_str or "invalid interval" in err_str:
        return False

    # Transient error keywords
    if "429" in err_str or "too many requests" in err_str or "rate limit" in err_str:
        return True
    if "timed out" in err_str or "timeout" in err_str:
        return True
    if "connection reset" in err_str or "connection aborted" in err_str or "temporary failure" in err_str:
        return True

    return False


class YahooFinanceProvider(MarketDataProvider):
    """
    Concrete implementation of MarketDataProvider for Yahoo Finance.
    Handles downloading, normalizing, and standardizing NSE market data with retry mechanics.
    """

    def __init__(self) -> None:
        """
        Initializes the Yahoo Finance provider architecture.
        """
        self._is_connected = False
        self._cache = {}
        self._negative_cache = {}  # {cache_key: timestamp}
        self._negative_cache_ttl = DEFAULT_NEGATIVE_CACHE_TTL
        self._batch_misses = {}    # {cache_key: timestamp}
        self._in_flight = {}       # {cache_key: threading.Event}
        self.in_flight_timeout = 30.0  # Max seconds a waiter thread waits for in-flight request
        self._cache_lock = threading.Lock()
        self._cache_ttl = 900 # 15 minutes TTL for memory
        self.stats = {
            "total_requests": 0,
            "success": 0,
            "failure": 0,
            "timeout": 0,
            "cache_hits": 0,
            "cache_misses": 0,
            "http_429": 0,
            "reconnect_count": 0,
            "successful_downloads": 0,
            "failed_symbols": 0,
            "total_latency_ms": 0.0,
            "average_latency_ms": 0.0,
            "negative_cache_hits": 0,
            "batch_misses": 0,
            "dedup_waits": 0
        }
        self._session = requests.Session()
        retries = Retry(
            total=3,
            backoff_factor=0.5,
            status_forcelist=[429, 500, 502, 503, 504],
            raise_on_status=False
        )
        adapter = HTTPAdapter(max_retries=retries)
        self._session.mount('https://', adapter)
        self._session.mount('http://', adapter)
        self._session.headers.update({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
        })
        
        # Disk Cache Initialization
        import os
        import pickle
        configured_cache_dir = os.environ.get("RAHUUL_YAHOO_CACHE_DIR", "").strip()
        self._disk_cache_dir = (
            os.path.expanduser(configured_cache_dir)
            if configured_cache_dir
            else os.path.expanduser("~/.cache/rahuul_radar")
        )
        os.makedirs(self._disk_cache_dir, exist_ok=True)
        self._disk_cache_file = os.path.join(self._disk_cache_dir, "yahoo_cache.pkl")
        
        # Load from disk if exists
        try:
            if os.path.exists(self._disk_cache_file):
                now = time.time()
                # Only load if file was modified in the last TTL seconds
                if now - os.path.getmtime(self._disk_cache_file) < self._cache_ttl:
                    with open(self._disk_cache_file, "rb") as f:
                        loaded_cache = pickle.load(f)
                    if isinstance(loaded_cache, dict):
                        # Filter to only retain items that are strictly within _cache_ttl and meet sufficiency thresholds
                        valid_cache = {
                            k: v for k, v in loaded_cache.items()
                            if isinstance(v, dict)
                            and (now - v.get('timestamp', 0) < self._cache_ttl)
                            and is_cache_entry_sufficient(
                                v.get('data'),
                                interval=v.get('interval'),
                                period=v.get('period'),
                                cache_key=k,
                            )
                        }
                        self._cache = valid_cache
                        logger.info(f"Loaded {len(self._cache)} valid items from disk cache.")
                    else:
                        self._cache = {}
                else:
                    logger.info("Disk cache expired. Starting fresh.")
        except Exception as e:
            logger.warning(f"Failed to load disk cache: {e}")
            self._cache = {}
            
        self.precache_chunk_size = DEFAULT_PRECACHE_CHUNK_SIZE
        self.precache_chunk_delay = DEFAULT_PRECACHE_CHUNK_DELAY
        self.precache_max_retries = DEFAULT_PRECACHE_MAX_RETRIES
        self.precache_backoff_delays = list(DEFAULT_PRECACHE_BACKOFF_DELAYS)

        logger.info("Initialized YahooFinanceProvider (Live Mode).")
        
    def _save_disk_cache(self):
        """Saves current memory cache to disk asynchronously"""
        def save():
            try:
                now = time.time()
                with self._cache_lock:
                    cache_copy = {
                        k: v for k, v in self._cache.items()
                        if isinstance(v, dict)
                        and (now - v.get('timestamp', 0) < self._cache_ttl)
                        and is_cache_entry_sufficient(
                            v.get('data'),
                            interval=v.get('interval'),
                            period=v.get('period'),
                            cache_key=k,
                        )
                    }
                with open(self._disk_cache_file, "wb") as f:
                    import pickle
                    pickle.dump(cache_copy, f)
            except Exception as e:
                logger.error(f"Failed to save disk cache: {e}")
        threading.Thread(target=save, daemon=True).start()

    def connect(self) -> bool:
        """
        Establishes a connection state for the Yahoo Finance API.
        
        Returns:
            bool: True if connection state is active.
        """
        logger.info("Connecting to Yahoo Finance API...")
        self._is_connected = True
        logger.info("Successfully connected to Yahoo Finance.")
        return True

    def disconnect(self) -> bool:
        """
        Closes the connection state to the Yahoo Finance API.
        
        Returns:
            bool: True if disconnected successfully.
        """
        logger.info("Disconnecting from Yahoo Finance API...")
        self._is_connected = False
        self._session.close()
        logger.info("Disconnected successfully.")
        return True

    def is_connected(self) -> bool:
        """
        Checks if the provider is currently connected.
        
        Returns:
            bool: Connection status.
        """
        return self._is_connected

    def _format_symbol(self, symbol: str) -> str:
        """
        Ensures the symbol is properly formatted for Yahoo Finance NSE mapping.
        """
        clean_symbol = symbol.upper().strip().lstrip("$@#")
        if not clean_symbol.startswith("^") and not clean_symbol.endswith(".NS") and not clean_symbol.endswith(".BO"):
            clean_symbol = f"{clean_symbol}.NS"
        return clean_symbol

    def get_last_price(self, symbol: str) -> float:
        """
        Retrieves the last traded price (LTP) for a symbol using yfinance.
        
        Args:
            symbol: The stock symbol to query.
            
        Returns:
            float: The last traded price.
        """
        logger.debug(f"Fetching last price for {symbol} from Yahoo Finance.")
        if not self._is_connected:
            logger.info("Yahoo Provider disconnected. Auto-reconnecting...")
            self.connect()
            with self._cache_lock:
                self.stats["reconnect_count"] += 1
            
        formatted_symbol = self._format_symbol(symbol)
        
        # Check if we have recent eligible intraday OHLCV data in cache (1m, 5m, 15m only)
        # Historical intervals (1h, 1d, 1wk, 1mo) are never eligible as live LTP fallback
        eligible_intervals = ("1m", "5m", "15m")
        with self._cache_lock:
            now_ts = time.time()
            for interval in eligible_intervals:
                best_entry = None
                best_ts = -1.0
                for k, v in self._cache.items():
                    if k.startswith(f"{formatted_symbol}_{interval}_"):
                        if isinstance(v, dict) and (now_ts - v.get('timestamp', 0.0) < self._cache_ttl):
                            cached_data = v.get('data')
                            if cached_data:
                                entry_ts = v.get('timestamp', 0.0)
                                if entry_ts > best_ts:
                                    best_ts = entry_ts
                                    best_entry = cached_data
                if best_entry:
                    return float(best_entry[-1].close)

        try:
            ticker = yf.Ticker(formatted_symbol, session=self._session)
            try:
                price = ticker.fast_info['lastPrice']
                return float(price)
            except Exception:
                df = ticker.history(period="1d", interval="1d")
                if not df.empty:
                    return float(df['Close'].iloc[-1])
        except Exception as e:
            logger.debug(f"Failed to fetch last price for {formatted_symbol}: {e}")

        return 0.0

    def pre_cache(self, symbols: List[str], interval: str = "1d", period: str = "3mo") -> None:
        """
        Pre-fetches data for multiple symbols in bulk using yfinance.download with sequential batching,
        inter-batch pacing, and bounded exponential backoff on transient errors.
        """
        if not self._is_connected:
            self.connect()
            with self._cache_lock:
                self.stats["reconnect_count"] += 1
                
        if not symbols:
            return
            
        # Filter symbols that are already in cache or active negative cache
        missing_symbols = []
        with self._cache_lock:
            for s in symbols:
                f_sym = self._format_symbol(s)
                cache_key = f"{f_sym}_{interval}_{period}"
                if cache_key in self._cache and (time.time() - self._cache[cache_key]['timestamp'] < self._cache_ttl):
                    cached_data = self._cache[cache_key].get('data')
                    if is_cache_entry_sufficient(cached_data, interval=interval, period=period, cache_key=cache_key):
                        continue
                    else:
                        del self._cache[cache_key]
                if cache_key in self._negative_cache and (time.time() - self._negative_cache[cache_key] < self._negative_cache_ttl):
                    continue
                missing_symbols.append(s)
                
        if not missing_symbols:
            logger.debug(f"All {len(symbols)} symbols already cached for {interval} {period}.")
            return
            
        logger.info(f"Bulk downloading {len(missing_symbols)} missing symbols for {interval} {period}")
        formatted_symbols = [self._format_symbol(s) for s in missing_symbols]
        
        chunk_size = getattr(self, "precache_chunk_size", DEFAULT_PRECACHE_CHUNK_SIZE)
        chunk_delay = getattr(self, "precache_chunk_delay", DEFAULT_PRECACHE_CHUNK_DELAY)
        max_retries = getattr(self, "precache_max_retries", DEFAULT_PRECACHE_MAX_RETRIES)
        backoff_delays = getattr(self, "precache_backoff_delays", DEFAULT_PRECACHE_BACKOFF_DELAYS)

        total_missing = len(missing_symbols)
        import warnings

        for c_idx in range(0, total_missing, chunk_size):
            chunk_missing = missing_symbols[c_idx:c_idx + chunk_size]
            chunk_formatted = formatted_symbols[c_idx:c_idx + chunk_size]
            sym_str = " ".join(chunk_formatted)
            is_final_chunk = (c_idx + chunk_size >= total_missing)

            for attempt in range(max_retries + 1):
                if attempt > 0:
                    delay = backoff_delays[attempt - 1] if (attempt - 1) < len(backoff_delays) else (2.0 ** attempt)
                    logger.warning(
                        f"Transient error on bulk download for batch {chunk_formatted[:3]}... "
                        f"(attempt {attempt}/{max_retries}). Backing off for {delay}s before retry..."
                    )
                    time.sleep(delay)

                try:
                    with warnings.catch_warnings():
                        warnings.simplefilter("ignore")
                        df = yf.download(
                            sym_str,
                            period=period,
                            interval=interval,
                            group_by="ticker",
                            threads=True,
                            progress=False
                        )

                    parsed_symbols = []
                    missing_or_empty = []
                    with self._cache_lock:
                        for orig_sym, f_sym in zip(chunk_missing, chunk_formatted):
                            cache_key = f"{f_sym}_{interval}_{period}"
                            sym_df = pd.DataFrame()
                            req_cols = ['Open', 'High', 'Low', 'Close', 'Volume']

                            if df is not None and isinstance(df.columns, pd.MultiIndex):
                                if f_sym in df.columns or (hasattr(df.columns, 'levels') and f_sym in df.columns.levels[0]):
                                    raw_sym_df = df[f_sym]
                                    if all(col in raw_sym_df.columns for col in req_cols):
                                        sym_df = raw_sym_df.dropna(subset=req_cols)
                            elif df is not None and not df.empty and len(chunk_missing) == 1:
                                if all(col in df.columns for col in req_cols):
                                    sym_df = df.dropna(subset=req_cols)

                            if not sym_df.empty:
                                ohlcv_list = []
                                for index, row in sym_df.iterrows():
                                    ohlcv_list.append(
                                        OHLCV(
                                            timestamp=index.to_pydatetime() if hasattr(index, 'to_pydatetime') else index,
                                            open=float(row['Open']),
                                            high=float(row['High']),
                                            low=float(row['Low']),
                                            close=float(row['Close']),
                                            volume=int(row['Volume'])
                                        )
                                    )
                                if is_cache_entry_sufficient(ohlcv_list, interval=interval, period=period, cache_key=cache_key):
                                    self._cache[cache_key] = {
                                        'timestamp': time.time(),
                                        'data': ohlcv_list,
                                        'interval': interval,
                                        'period': period
                                    }
                                    self._negative_cache.pop(cache_key, None)
                                    self._batch_misses.pop(cache_key, None)
                                    parsed_symbols.append(f_sym)
                                else:
                                    logger.warning(
                                        f"Pre-cache: Insufficient candles for {f_sym} ({interval}, {period}): "
                                        f"got {len(ohlcv_list)}, required {get_minimum_candles(interval, period)}. "
                                        f"Not caching as successful entry."
                                    )
                                    missing_or_empty.append(f_sym)
                                    self._batch_misses[cache_key] = time.time()
                                    self.stats["batch_misses"] += 1
                                # Never delete previously valid cached data on empty or missing symbol response
                            else:
                                missing_or_empty.append(f_sym)
                                self._batch_misses[cache_key] = time.time()
                                self.stats["batch_misses"] += 1
                                # Never delete previously valid cached data on empty or missing symbol response

                    for m_sym in missing_or_empty:
                        logger.debug(f"Pre-cache: No valid OHLCV candles returned for {m_sym} ({interval}, {period})")

                    if parsed_symbols:
                        with self._cache_lock:
                            self.stats["success"] += 1
                            self.stats["successful_downloads"] += len(parsed_symbols)

                    # Batch request completed without exception (full or partial success)
                    break

                except Exception as e:
                    is_transient = is_transient_error(e)
                    err_msg = str(e)
                    if (
                        "429" in err_msg
                        or "too many requests" in err_msg.lower()
                        or "rate limit" in err_msg.lower()
                        or getattr(getattr(e, "response", None), "status_code", None) == 429
                    ):
                        with self._cache_lock:
                            self.stats["http_429"] += 1

                    if is_transient and attempt < max_retries:
                        logger.warning(
                            f"Transient failure downloading batch of {len(chunk_formatted)} symbols "
                            f"(attempt {attempt + 1}/{max_retries + 1}) for {interval} {period}: {e}"
                        )
                        continue
                    elif is_transient:
                        logger.error(
                            f"Bulk download exhausted all {max_retries + 1} attempts for batch {chunk_formatted} "
                            f"timeframe={interval} period={period}: {e}"
                        )
                        with self._cache_lock:
                            self.stats["failure"] += 1
                            self.stats["failed_symbols"] += len(chunk_missing)
                        break
                    else:
                        logger.error(
                            f"Non-transient error downloading batch {chunk_formatted} "
                            f"timeframe={interval} period={period}: {e}"
                        )
                        with self._cache_lock:
                            self.stats["failure"] += 1
                            self.stats["failed_symbols"] += len(chunk_missing)
                        break

            # Controlled pacing delay between completed batches (not after final batch)
            if not is_final_chunk and chunk_delay > 0:
                time.sleep(chunk_delay)

        self._save_disk_cache()

    def get_ohlcv(self, symbol: str, interval: str = "1d", period: str = "3mo") -> List[OHLCV]:
        """
        Retrieves historical or real-time OHLCV data for a symbol.
        Supports specific intervals (e.g., '1d', '15m') and handles retries.
        Preserves and serves expired/stale cache entries if a refresh fails.
        
        Args:
            symbol: The stock symbol to query.
            interval: The timeframe (e.g., '1d', '15m'). Default '1d'.
            period: The lookback period (e.g., '3mo', '1mo'). Default '3mo'.
            
        Returns:
            List[OHLCV]: A standardized list of candlestick data.
        """
        t0 = time.time()
        with self._cache_lock:
            self.stats["total_requests"] += 1

        if not self._is_connected:
            logger.info("Yahoo Provider disconnected. Auto-reconnecting...")
            self.connect()
            with self._cache_lock:
                self.stats["reconnect_count"] += 1
            
        formatted_symbol = self._format_symbol(symbol)
        cache_key = f"{formatted_symbol}_{interval}_{period}"
        
        stale_fallback_data = None
        stale_timestamp = 0.0

        with self._cache_lock:
            # Check bounded negative cache
            if cache_key in self._negative_cache:
                neg_ts = self._negative_cache[cache_key]
                if time.time() - neg_ts < self._negative_cache_ttl:
                    logger.debug(f"Negative cache HIT for {cache_key} (skipping redundant fetch)")
                    self.stats["cache_hits"] += 1
                    self.stats["negative_cache_hits"] += 1
                    lat = (time.time() - t0) * 1000
                    self.stats["total_latency_ms"] += lat
                    self.stats["average_latency_ms"] = round(self.stats["total_latency_ms"] / max(1, self.stats["total_requests"]), 1)
                    # Serve stale cache entry if available and sufficient
                    if cache_key in self._cache:
                        entry = self._cache[cache_key]
                        if isinstance(entry, dict) and bool(entry.get('data')):
                            data = entry.get('data')
                            if is_cache_entry_sufficient(data, interval=interval, period=period, cache_key=cache_key):
                                logger.warning(
                                    f"Serving stale cached OHLCV data for {cache_key} under negative cache guard"
                                )
                                return data
                            else:
                                del self._cache[cache_key]
                    return []
                else:
                    del self._negative_cache[cache_key]

            if cache_key in self._cache:
                entry = self._cache[cache_key]
                if isinstance(entry, dict) and bool(entry.get('data')):
                    data = entry.get('data')
                    if is_cache_entry_sufficient(data, interval=interval, period=period, cache_key=cache_key):
                        entry_ts = entry.get('timestamp', 0.0)
                        if time.time() - entry_ts < self._cache_ttl:
                            logger.debug(f"Returning CACHED OHLCV data for {cache_key}")
                            self.stats["cache_hits"] += 1
                            self.stats["success"] += 1
                            lat = (time.time() - t0) * 1000
                            self.stats["total_latency_ms"] += lat
                            self.stats["average_latency_ms"] = round(self.stats["total_latency_ms"] / max(1, self.stats["total_requests"]), 1)
                            return data
                        else:
                            # Expired entry: retain as fallback; do NOT eagerly delete
                            stale_fallback_data = data
                            stale_timestamp = entry_ts
                    else:
                        # Insufficient data in cache: remove invalid entry
                        logger.warning(
                            f"Purging insufficient cached data for {cache_key} "
                            f"({len(data)} candles, required {get_minimum_candles(interval, period)})"
                        )
                        del self._cache[cache_key]
                else:
                    # Corrupted or empty entry: remove safely
                    del self._cache[cache_key]
            # In-flight single-flight check
            if cache_key in self._in_flight:
                in_flight_event = self._in_flight[cache_key]
                is_owner = False
            else:
                in_flight_event = threading.Event()
                self._in_flight[cache_key] = in_flight_event
                is_owner = True
                self.stats["cache_misses"] += 1

        if not is_owner:
            logger.debug(f"Waiting for in-flight request for {cache_key}")
            with self._cache_lock:
                self.stats["dedup_waits"] += 1

            in_flight_event.wait(timeout=self.in_flight_timeout)

            with self._cache_lock:
                # 1. Fresh positive cache check
                if cache_key in self._cache:
                    entry = self._cache[cache_key]
                    if isinstance(entry, dict) and bool(entry.get('data')):
                        data = entry.get('data')
                        if is_cache_entry_sufficient(data, interval=interval, period=period, cache_key=cache_key):
                            entry_ts = entry.get('timestamp', 0.0)
                            if time.time() - entry_ts < self._cache_ttl:
                                logger.debug(f"Returning freshly cached OHLCV data for {cache_key} to waiting thread")
                                self.stats["cache_hits"] += 1
                                self.stats["success"] += 1
                                lat = (time.time() - t0) * 1000
                                self.stats["total_latency_ms"] += lat
                                self.stats["average_latency_ms"] = round(self.stats["total_latency_ms"] / max(1, self.stats["total_requests"]), 1)
                                return data

                # 2. Negative cache check
                if cache_key in self._negative_cache:
                    neg_ts = self._negative_cache[cache_key]
                    if time.time() - neg_ts < self._negative_cache_ttl:
                        self.stats["cache_hits"] += 1
                        self.stats["negative_cache_hits"] += 1
                        lat = (time.time() - t0) * 1000
                        self.stats["total_latency_ms"] += lat
                        self.stats["average_latency_ms"] = round(self.stats["total_latency_ms"] / max(1, self.stats["total_requests"]), 1)
                        if cache_key in self._cache:
                            entry = self._cache[cache_key]
                            if isinstance(entry, dict) and bool(entry.get('data')):
                                data = entry.get('data')
                                if is_cache_entry_sufficient(data, interval=interval, period=period, cache_key=cache_key):
                                    return data
                        elif stale_fallback_data and is_cache_entry_sufficient(stale_fallback_data, interval=interval, period=period, cache_key=cache_key):
                            return stale_fallback_data
                        return []

                # 3. Retained stale cache entry check
                if cache_key in self._cache:
                    entry = self._cache[cache_key]
                    if isinstance(entry, dict) and bool(entry.get('data')):
                        data = entry.get('data')
                        if is_cache_entry_sufficient(data, interval=interval, period=period, cache_key=cache_key):
                            return data

                # 4. Captured stale fallback data
                if stale_fallback_data and is_cache_entry_sufficient(stale_fallback_data, interval=interval, period=period, cache_key=cache_key):
                    return stale_fallback_data

                return []

        # Owner thread execution
        fetch_success = False
        ohlcv_list = []

        try:
            try:
                ticker = yf.Ticker(formatted_symbol, session=self._session)
                df = ticker.history(period=period, interval=interval)

                if df is not None and not df.empty:
                    df.dropna(subset=['Open', 'High', 'Low', 'Close', 'Volume'], inplace=True)
                    if not df.empty:
                        ohlcv_list = []
                        for index, row in df.iterrows():
                            ohlcv_list.append(
                                OHLCV(
                                    timestamp=index.to_pydatetime() if hasattr(index, 'to_pydatetime') else index,
                                    open=float(row['Open']),
                                    high=float(row['High']),
                                    low=float(row['Low']),
                                    close=float(row['Close']),
                                    volume=int(row['Volume'])
                                )
                            )
                        if ohlcv_list:
                            fetch_success = True

                if not fetch_success:
                    logger.warning(f"Yahoo Finance returned empty history for {formatted_symbol} ({interval}, {period})")
            except Exception as e:
                err_msg = str(e)
                if "429" in err_msg or "Too Many Requests" in err_msg:
                    with self._cache_lock:
                        self.stats["http_429"] += 1
                    logger.warning(f"Yahoo Finance rate limit (429) hit for {formatted_symbol}: {e}")
                else:
                    logger.warning(f"Fetch failed for {formatted_symbol} ({interval}, {period}): {e}")

            if fetch_success:
                now_ts = time.time()
                lat = (now_ts - t0) * 1000
                if is_cache_entry_sufficient(ohlcv_list, interval=interval, period=period, cache_key=cache_key):
                    with self._cache_lock:
                        self._cache[cache_key] = {
                            'timestamp': now_ts,
                            'data': ohlcv_list,
                            'interval': interval,
                            'period': period
                        }
                        self._negative_cache.pop(cache_key, None)
                        self._batch_misses.pop(cache_key, None)
                        self.stats["success"] += 1
                        self.stats["successful_downloads"] += 1
                        self.stats["total_latency_ms"] += lat
                        self.stats["average_latency_ms"] = round(self.stats["total_latency_ms"] / max(1, self.stats["total_requests"]), 1)
                    return ohlcv_list
                else:
                    logger.warning(
                        f"Fetch for {formatted_symbol} ({interval}, {period}) returned only "
                        f"{len(ohlcv_list)} candles (minimum required: {get_minimum_candles(interval, period)}). "
                        f"Not caching as successful full-TTL entry."
                    )
                    with self._cache_lock:
                        self.stats["total_latency_ms"] += lat
                        self.stats["average_latency_ms"] = round(self.stats["total_latency_ms"] / max(1, self.stats["total_requests"]), 1)
                    return ohlcv_list

            # Failed refresh handling: record negative cache, preserve failure statistics, and serve stale cached data if available and sufficient
            with self._cache_lock:
                self._negative_cache[cache_key] = time.time()
                self.stats["failed_symbols"] += 1
                self.stats["failure"] += 1

                current_entry = self._cache.get(cache_key)
                if isinstance(current_entry, dict) and bool(current_entry.get('data')):
                    data = current_entry.get('data')
                    if is_cache_entry_sufficient(data, interval=interval, period=period, cache_key=cache_key):
                        # Check if another thread completed a successful refresh in the meantime
                        if current_entry.get('timestamp', 0.0) > stale_timestamp:
                            logger.info(f"Serving newer cache entry for {cache_key} updated by concurrent request")
                            return data
                        else:
                            # Serve the retained stale entry without modifying its original timestamp
                            age_sec = round(time.time() - current_entry.get('timestamp', 0.0), 1)
                            logger.warning(
                                f"Serving stale cached OHLCV data for {cache_key} (age: {age_sec}s) because refresh failed"
                            )
                            return data
                    else:
                        del self._cache[cache_key]
                elif stale_fallback_data and is_cache_entry_sufficient(stale_fallback_data, interval=interval, period=period, cache_key=cache_key):
                    # If current_entry was purged externally, restore our captured fallback data with original timestamp
                    self._cache[cache_key] = {
                        'timestamp': stale_timestamp,
                        'data': stale_fallback_data,
                        'interval': interval,
                        'period': period
                    }
                    logger.warning(
                        f"Restoring and serving stale cached OHLCV data for {cache_key} because refresh failed"
                    )
                    return stale_fallback_data

                # No valid cache entry exists
                if cache_key in self._cache:
                    del self._cache[cache_key]

            return []
        finally:
            with self._cache_lock:
                self._in_flight.pop(cache_key, None)
                in_flight_event.set()

    def get_volume(self, symbol: str) -> int:
        """
        Retrieves the current daily volume for a symbol.
        """
        logger.debug(f"Fetching volume for {symbol} from Yahoo Finance.")
        
        formatted_symbol = self._format_symbol(symbol)
        cache_key = f"{formatted_symbol}_1d_3mo"
        with self._cache_lock:
            if cache_key in self._cache and (time.time() - self._cache[cache_key]['timestamp'] < self._cache_ttl):
                cached_data = self._cache[cache_key]['data']
                if cached_data and is_cache_entry_sufficient(cached_data, interval="1d", period="3mo", cache_key=cache_key):
                    return cached_data[-1].volume
                else:
                    return 0
                    
        ohlcv = self.get_ohlcv(symbol, interval="1d", period="1d")
        if ohlcv:
            return ohlcv[-1].volume
        return 0

    def get_market_status(self) -> MarketStatus:
        """
        Retrieves the overall market status.
        Yahoo Finance doesn't offer a direct exchange status endpoint reliably without parsing web data,
        so this remains structurally functional but statically evaluated based on time if needed in the future.
        """
        logger.debug("Fetching market status from Yahoo Finance.")
        return MarketStatus(
            is_open=True,
            status_message="Yahoo Finance data is delayed by 15 mins. Status is assumed Open during market hours."
        )

    def get_option_chain(self, symbol: str, expiry: str = None) -> Dict[str, Any]:
        """Fetch Option Chain from Yahoo Finance (Not implemented)"""
        logger.warning("Option Chain not supported for Yahoo Finance in this implementation.")
        return {}

    def fetch_stock_data(self, symbol: str, period: str = "1mo", interval: str = "1d") -> pd.DataFrame:
        """Helper method to return DataFrame directly for DataManager compatibility."""
        formatted_symbol = self._format_symbol(symbol)
        try:
            ticker = yf.Ticker(formatted_symbol, session=self._session)
            df = ticker.history(period=period, interval=interval)
            return df if df is not None and not df.empty else pd.DataFrame()
        except Exception as e:
            logger.error(f"Error fetching stock data for {symbol}: {e}")
            return pd.DataFrame()

    def get_stock_data(self, symbol: str, period: str = "1mo", interval: str = "1d") -> pd.DataFrame:
        """Alias for fetch_stock_data."""
        return self.fetch_stock_data(symbol, period, interval)

    def get_historical(self, symbol: str, interval: str = "1d", period: str = "1mo") -> Any:
        """TASK-2: Historical Provider ONLY (Daily / Weekly)."""
        return self.get_ohlcv(symbol, interval=interval, period=period)

    def get_intraday(self, symbol: str, interval: str = "15m", period: str = "5d") -> Any:
        """Yahoo does NOT serve live intraday signals under SPRINT-193 rules."""
        logger.debug(f"YahooFinanceProvider: Intraday historical requested for {symbol}")
        return self.get_ohlcv(symbol, interval=interval, period=period)

    def get_quote(self, symbol: str) -> Dict[str, Any]:
        ltp = self.get_last_price(symbol)
        vol = self.get_volume(symbol)
        return {"symbol": symbol, "last_price": ltp, "volume": vol, "provider": "YahooFinance"}

    def health(self) -> Dict[str, Any]:
        from market.provider_health_manager import ProviderHealthManager
        return ProviderHealthManager.get_instance().providers.get("YahooFinance", {"status": "HEALTHY"})

    def latency(self) -> float:
        return self.stats.get("average_latency_ms", 15.0)
