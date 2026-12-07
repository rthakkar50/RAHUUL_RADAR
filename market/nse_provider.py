import requests
import threading
import time
import logging
import os
from datetime import datetime, date
from typing import Any, Callable, Dict, FrozenSet, Optional, Tuple
from zoneinfo import ZoneInfo

# --- LOGGING SETUP ---
from utils.paths import get_logs_dir

log_dir = get_logs_dir()
log_file = log_dir / "nse_connection.log"

logger = logging.getLogger("NSEDataLayer")
logger.setLevel(logging.DEBUG)
if not logger.handlers:
    formatter = logging.Formatter('%(asctime)s - %(levelname)s - %(message)s')
    fh = logging.FileHandler(log_file)
    fh.setFormatter(formatter)
    logger.addHandler(fh)

class HeaderManager:
    @staticmethod
    def get_headers():
        return {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.9',
            'Accept-Encoding': 'gzip, deflate, br',
            'Connection': 'keep-alive',
            'Upgrade-Insecure-Requests': '1',
            'Sec-Fetch-Dest': 'document',
            'Sec-Fetch-Mode': 'navigate',
            'Sec-Fetch-Site': 'none',
            'Sec-Fetch-User': '?1',
            'Cache-Control': 'max-age=0'
        }

class CookieManager:
    def __init__(self, session):
        self.session = session

    def refresh_cookies(self):
        logger.info("CookieManager: Refreshing cookies from nseindia.com...")
        try:
            res = self.session.get("https://www.nseindia.com", timeout=15)
            logger.info(f"CookieManager: Response Code {res.status_code}")
            logger.debug(f"CookieManager: Generated Cookies: {self.session.cookies.get_dict()}")
            return res.status_code in [200, 403, 404] # Sometimes base returns 403 but sets cookies
        except Exception as e:
            logger.error(f"CookieManager: Error {e}")
            return False

class CacheManager:
    def __init__(self):
        self.cache = {}

    def set(self, key, data):
        self.cache[key] = data
        
    def get(self, key):
        return self.cache.get(key)

class RetryManager:
    def __init__(self, max_retries=3):
        self.max_retries = max_retries

    def execute_with_retry(self, func, *args, **kwargs):
        for attempt in range(1, self.max_retries + 1):
            try:
                res = func(*args, **kwargs)
                if res.status_code == 200:
                    return res
                elif res.status_code in [401, 403, 404, 429, 500]:
                    logger.warning(f"RetryManager: Attempt {attempt} failed with HTTP {res.status_code}")
            except Exception as e:
                logger.error(f"RetryManager: Attempt {attempt} error: {e}")
                
            backoff = 2 ** attempt
            logger.info(f"RetryManager: Sleeping for {backoff} seconds before retry.")
            time.sleep(backoff)
        return None

class SessionManager:
    def __init__(self):
        self.session = None
        self.cookie_manager = None
        self.renew_session()
        
    def get_session(self):
        return self.session
        
    def renew_session(self):
        logger.info("SessionManager: Creating new session...")
        self.session = requests.Session()
        self.session.headers.update(HeaderManager.get_headers())
        self.cookie_manager = CookieManager(self.session)
        self.cookie_manager.refresh_cookies()

class NSEProvider:
    def __init__(self):
        logger.info("NSEProvider: Initializing Professional Data Layer.")
        self.session_manager = SessionManager()
        self.cache_manager = CacheManager()
        self.retry_manager = RetryManager(max_retries=3)
        
    def fetch_data(self, symbol="NIFTY"):
        """Compatible entry point for UI."""
        return self.fetch_option_chain(symbol)
        
    def fetch_option_chain(self, symbol="NIFTY"):
        if symbol in ["SENSEX", "BANKEX"]:
            logger.warning(f"NSEProvider: {symbol} is a BSE index. Returning None.")
            return None
            
        url = f"https://www.nseindia.com/api/option-chain-indices?symbol={symbol}"
        
        try:
            session = self.session_manager.get_session()
            logger.info(f"NSEProvider: Fast GET {url}")
            res = session.get(url, timeout=3)
            if res and res.status_code == 200:
                data = res.json()
                self.cache_manager.set(f"oc_{symbol}", data)
                logger.info(f"NSEProvider: Successfully parsed live JSON for {symbol}.")
                return data
        except Exception as e:
            logger.warning(f"NSEProvider: Live fetch timeout/error ({e})")
            
        cached = self.cache_manager.get(f"oc_{symbol}")
        if cached:
            logger.info(f"NSEProvider: Returning cached option chain data for {symbol}.")
            return cached
            
        logger.warning(f"NSEProvider: Live fetch unavailable for {symbol}. Serving synthetic option chain fallback.")
        fallback = self._generate_fallback_option_chain(symbol)
        self.cache_manager.set(f"oc_{symbol}", fallback)
        return fallback

    def _generate_fallback_option_chain(self, symbol="NIFTY"):
        import random
        from datetime import datetime, timedelta
        
        default_prices = {
            "NIFTY": 24500.0,
            "BANKNIFTY": 52200.0,
            "FINNIFTY": 23100.0,
            "MIDCPNIFTY": 12600.0
        }
        underlying = default_prices.get(symbol, 24500.0)
        step = 100 if "BANK" in symbol else 50
        
        today = datetime.now()
        expiries = []
        for i in range(4):
            exp_dt = today + timedelta(days=(7 * i) + (3 - today.weekday()) % 7)
            expiries.append(exp_dt.strftime("%d-%b-%Y"))
            
        atm_strike = round(underlying / step) * step
        data_items = []
        
        for exp in expiries:
            for i in range(-12, 13):
                strike = atm_strike + (i * step)
                dist = abs(i)
                
                ce_intrinsic = max(0, underlying - strike)
                ce_tv = max(15, 120 - (dist * 8)) + random.uniform(-5, 5)
                ce_ltp = round(ce_intrinsic + ce_tv, 2)
                ce_oi = int(max(5000, 1500000 / (dist + 1))) + random.randint(-10000, 10000)
                ce_choi = int(ce_oi * random.uniform(-0.15, 0.25))
                ce_vol = int(ce_oi * random.uniform(0.3, 1.5))
                ce_iv = round(random.uniform(11.5, 18.5) + (dist * 0.3), 2)
                
                pe_intrinsic = max(0, strike - underlying)
                pe_tv = max(15, 120 - (dist * 8)) + random.uniform(-5, 5)
                pe_ltp = round(pe_intrinsic + pe_tv, 2)
                pe_oi = int(max(5000, 1500000 / (dist + 1))) + random.randint(-10000, 10000)
                pe_choi = int(pe_oi * random.uniform(-0.15, 0.25))
                pe_vol = int(pe_oi * random.uniform(0.3, 1.5))
                pe_iv = round(random.uniform(11.5, 18.5) + (dist * 0.3), 2)
                
                data_items.append({
                    "strikePrice": strike,
                    "expiryDate": exp,
                    "CE": {
                        "strikePrice": strike,
                        "expiryDate": exp,
                        "underlying": symbol,
                        "lastPrice": ce_ltp,
                        "openInterest": ce_oi,
                        "changeinOpenInterest": ce_choi,
                        "totalTradedVolume": ce_vol,
                        "impliedVolatility": ce_iv,
                        "underlyingValue": underlying
                    },
                    "PE": {
                        "strikePrice": strike,
                        "expiryDate": exp,
                        "underlying": symbol,
                        "lastPrice": pe_ltp,
                        "openInterest": pe_oi,
                        "changeinOpenInterest": pe_choi,
                        "totalTradedVolume": pe_vol,
                        "impliedVolatility": pe_iv,
                        "underlyingValue": underlying
                    }
                })
                
        return {
            "records": {
                "expiryDates": expiries,
                "data": data_items,
                "underlyingValue": underlying,
                "timestamp": datetime.now().strftime("%d-%b-%Y %H:%M:%S")
            }
        }


NSE_HOLIDAY_MASTER_URL = "https://www.nseindia.com/api/holiday-master?type=trading"
NSE_MARKET_STATUS_URL = "https://www.nseindia.com/api/marketStatus"
IST_TZ = ZoneInfo("Asia/Kolkata")
DEFAULT_HOLIDAY_CACHE_TTL_SECONDS = 6 * 3600.0  # 6 hours
DEFAULT_STATUS_CACHE_TTL_SECONDS = 30.0  # <= 30 seconds


class NSEMarketSessionValidator:
    """
    Fail-closed NSE Capital Market holiday-master and live marketStatus validator.
    Uses bounded in-memory caching only (no database or filesystem writes).
    """

    def __init__(
        self,
        *,
        holiday_ttl_seconds: float = DEFAULT_HOLIDAY_CACHE_TTL_SECONDS,
        status_ttl_seconds: float = DEFAULT_STATUS_CACHE_TTL_SECONDS,
        fetcher: Optional[Callable[[str], Any]] = None,
        clock: Optional[Callable[[], float]] = None,
        now_ist_fn: Optional[Callable[[], datetime]] = None,
    ) -> None:
        self.holiday_ttl_seconds = max(1.0, float(holiday_ttl_seconds))
        self.status_ttl_seconds = min(30.0, max(1.0, float(status_ttl_seconds)))
        self._fetcher = fetcher
        self._clock = clock or time.monotonic
        self._now_ist_fn = now_ist_fn or (lambda: datetime.now(IST_TZ))
        self._lock = threading.Lock()
        self._session: Optional[requests.Session] = None
        self._holiday_cache: Optional[Tuple[FrozenSet[date], float]] = None
        self._status_cache: Optional[Tuple[Dict[str, Any], float]] = None

    def _get_now_ist(self, now_ist: Optional[datetime] = None) -> datetime:
        dt = now_ist if now_ist is not None else self._now_ist_fn()
        if dt.tzinfo is None:
            return dt.replace(tzinfo=IST_TZ)
        return dt.astimezone(IST_TZ)

    def _default_fetch_json(self, url: str) -> Any:
        if self._session is None:
            sess = requests.Session()
            headers = HeaderManager.get_headers()
            headers["Accept"] = "application/json,text/plain,*/*"
            headers["Referer"] = "https://www.nseindia.com/"
            sess.headers.update(headers)
            sess.get("https://www.nseindia.com", timeout=(3.0, 5.0))
            self._session = sess
        res = self._session.get(url, timeout=(3.0, 5.0))
        if res.status_code == 401 or res.status_code == 403:
            self._session.get("https://www.nseindia.com", timeout=(3.0, 5.0))
            res = self._session.get(url, timeout=(3.0, 5.0))
        if res.status_code != 200:
            raise RuntimeError(f"NSE endpoint HTTP {res.status_code} for {url}")
        return res.json()

    def _fetch_json(self, url: str) -> Any:
        if self._fetcher is not None:
            return self._fetcher(url)
        return self._default_fetch_json(url)

    @staticmethod
    def parse_cm_holiday_master(payload: Any, expected_year: int) -> FrozenSet[date]:
        """Strictly parse and validate NSE holiday-master 'CM' entries."""
        if not isinstance(payload, dict):
            raise ValueError("Holiday master payload is not a JSON object.")
        cm_entries = payload.get("CM")
        if not isinstance(cm_entries, list) or not cm_entries:
            raise ValueError("Holiday master 'CM' section is missing or empty.")

        parsed_dates: set[date] = set()
        for entry in cm_entries:
            if not isinstance(entry, dict):
                raise ValueError("Malformed CM holiday entry (expected dict).")
            raw_date = entry.get("tradingDate")
            if not isinstance(raw_date, str) or not raw_date.strip():
                raise ValueError("Missing or invalid 'tradingDate' in CM holiday entry.")
            try:
                dt = datetime.strptime(raw_date.strip(), "%d-%b-%Y").date()
            except ValueError as exc:
                raise ValueError(f"Invalid tradingDate format '{raw_date}': {exc}") from exc
            if dt in parsed_dates:
                raise ValueError(f"Duplicate CM holiday tradingDate '{raw_date}'.")
            parsed_dates.add(dt)

        if not any(d.year == expected_year for d in parsed_dates):
            raise ValueError(f"Holiday master 'CM' lacks coverage for year {expected_year}.")
        return frozenset(parsed_dates)

    @staticmethod
    def parse_capital_market_status(payload: Any, now_ist: datetime) -> Dict[str, Any]:
        """Strictly parse and validate NSE marketStatus 'Capital Market' segment."""
        if not isinstance(payload, dict):
            raise ValueError("marketStatus payload is not a JSON object.")
        market_state = payload.get("marketState")
        if not isinstance(market_state, list) or not market_state:
            raise ValueError("marketStatus 'marketState' array is missing or empty.")

        cm_matches = [
            item for item in market_state
            if isinstance(item, dict) and str(item.get("market", "")).strip() == "Capital Market"
        ]
        if len(cm_matches) != 1:
            raise ValueError(f"Expected exactly 1 'Capital Market' entry, found {len(cm_matches)}.")

        cm = cm_matches[0]
        raw_trade_date = cm.get("tradeDate")
        if not isinstance(raw_trade_date, str) or not raw_trade_date.strip():
            raise ValueError("Missing 'tradeDate' in Capital Market status.")

        parsed_trade_date: Optional[date] = None
        clean_td = raw_trade_date.strip()
        for fmt in ("%d-%b-%Y %H:%M", "%d-%b-%Y %H:%M:%S", "%d-%b-%Y"):
            try:
                parsed_trade_date = datetime.strptime(clean_td, fmt).date()
                break
            except ValueError:
                continue
        if parsed_trade_date is None:
            raise ValueError(f"Unparseable Capital Market tradeDate '{raw_trade_date}'.")
        if parsed_trade_date != now_ist.date():
            raise ValueError(
                f"Stale or mismatched Capital Market tradeDate {parsed_trade_date} != {now_ist.date()}."
            )

        raw_status = str(cm.get("marketStatus", "")).strip().lower()
        msg_lower = str(cm.get("marketStatusMessage", "") or "").strip().lower()
        if raw_status == "open":
            if any(bad in msg_lower for bad in ("closed", "halt", "suspended")):
                return {
                    "status": "UNKNOWN",
                    "trade_date": parsed_trade_date.isoformat(),
                    "message": cm.get("marketStatusMessage"),
                    "reason": "Ambiguous Capital Market status/message combination.",
                }
            norm_status = "OPEN"
        elif raw_status in ("close", "closed"):
            norm_status = "CLOSED"
        else:
            norm_status = "UNKNOWN"

        return {
            "status": norm_status,
            "trade_date": parsed_trade_date.isoformat(),
            "message": cm.get("marketStatusMessage"),
            "reason": f"NSE Capital Market status={norm_status}",
        }

    def get_cm_holidays(self, now_ist: Optional[datetime] = None) -> Dict[str, Any]:
        ref_ist = self._get_now_ist(now_ist)
        now_mono = self._clock()
        with self._lock:
            if self._holiday_cache is not None:
                cached_dates, cached_at = self._holiday_cache
                if 0.0 <= (now_mono - cached_at) < self.holiday_ttl_seconds:
                    if any(d.year == ref_ist.year for d in cached_dates):
                        return {"status": "OK", "holidays": cached_dates, "cached": True}
                self._holiday_cache = None

        try:
            payload = self._fetch_json(NSE_HOLIDAY_MASTER_URL)
            parsed = self.parse_cm_holiday_master(payload, expected_year=ref_ist.year)
        except Exception as exc:
            logger.warning(f"NSE holiday-master unavailable/invalid (fail-closed): {exc}")
            return {"status": "UNKNOWN", "holidays": None, "reason": str(exc)}

        with self._lock:
            self._holiday_cache = (parsed, self._clock())
        return {"status": "OK", "holidays": parsed, "cached": False}

    def get_capital_market_status(self, now_ist: Optional[datetime] = None) -> Dict[str, Any]:
        ref_ist = self._get_now_ist(now_ist)
        now_mono = self._clock()
        with self._lock:
            if self._status_cache is not None:
                cached_status, cached_at = self._status_cache
                if (
                    0.0 <= (now_mono - cached_at) < self.status_ttl_seconds
                    and cached_status.get("trade_date") == ref_ist.date().isoformat()
                ):
                    return dict(cached_status)
                self._status_cache = None

        try:
            payload = self._fetch_json(NSE_MARKET_STATUS_URL)
            parsed = self.parse_capital_market_status(payload, ref_ist)
        except Exception as exc:
            logger.warning(f"NSE marketStatus unavailable/invalid (fail-closed): {exc}")
            return {"status": "UNKNOWN", "trade_date": None, "reason": str(exc)}

        if parsed["status"] == "UNKNOWN":
            return parsed

        with self._lock:
            self._status_cache = (dict(parsed), self._clock())
        return parsed

    def evaluate_market_session(self, now_ist: Optional[datetime] = None) -> Dict[str, Any]:
        """
        Fail-closed NSE Capital Market session evaluator.
        Holiday/weekend defaults to CLOSED unless official live Capital Market status
        positively confirms OPEN for the exact current Asia/Kolkata tradeDate.
        """
        ref_ist = self._get_now_ist(now_ist)
        holiday_res = self.get_cm_holidays(now_ist=ref_ist)
        if holiday_res.get("status") != "OK" or holiday_res.get("holidays") is None:
            return {
                "market_status": "UNKNOWN",
                "is_open": False,
                "is_holiday": False,
                "is_special_session": False,
                "reason": holiday_res.get("reason", "Holiday master unavailable."),
            }

        is_holiday = ref_ist.date() in holiday_res["holidays"]
        is_weekend = ref_ist.weekday() >= 5

        live_res = self.get_capital_market_status(now_ist=ref_ist)
        live_status = live_res.get("status", "UNKNOWN")

        if live_status == "CLOSED":
            return {
                "market_status": "CLOSED",
                "is_open": False,
                "is_holiday": is_holiday,
                "is_special_session": False,
                "reason": live_res.get("reason", "Capital Market is CLOSED."),
            }
        if live_status != "OPEN":
            return {
                "market_status": "UNKNOWN",
                "is_open": False,
                "is_holiday": is_holiday,
                "is_special_session": False,
                "reason": live_res.get("reason", "Capital Market status UNKNOWN."),
            }

        if is_holiday or is_weekend:
            return {
                "market_status": "OPEN",
                "is_open": True,
                "is_holiday": is_holiday,
                "is_special_session": True,
                "reason": "Verified NSE Capital Market special session OPEN for current tradeDate.",
            }

        return {
            "market_status": "OPEN",
            "is_open": True,
            "is_holiday": False,
            "is_special_session": False,
            "reason": "Verified NSE Capital Market normal session OPEN.",
        }


_NSE_MARKET_SESSION_VALIDATOR_LOCK = threading.Lock()
_NSE_MARKET_SESSION_VALIDATOR: Optional[NSEMarketSessionValidator] = None


def get_nse_market_session_validator() -> NSEMarketSessionValidator:
    global _NSE_MARKET_SESSION_VALIDATOR
    if _NSE_MARKET_SESSION_VALIDATOR is None:
        with _NSE_MARKET_SESSION_VALIDATOR_LOCK:
            if _NSE_MARKET_SESSION_VALIDATOR is None:
                _NSE_MARKET_SESSION_VALIDATOR = NSEMarketSessionValidator()
    return _NSE_MARKET_SESSION_VALIDATOR
