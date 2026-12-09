"""
Dhan API data provider implementation for RAHUUL_RADAR.
Uses DhanHQ for blazing-fast real-time data, with Yahoo Finance as a fallback for historical OHLCV if needed.
"""
import os
import csv
import urllib.request
import calendar
import math
from datetime import datetime, timedelta, timezone
import pandas as pd
from typing import List, Dict, Any, Optional, Tuple

from market.data_provider import MarketDataProvider, OHLCV, MarketStatus
from market.yahoo_provider import YahooFinanceProvider
from utils.logger import get_logger

logger = get_logger(__name__)

IST_TZ = timezone(timedelta(hours=5, minutes=30))

class DhanProvider(MarketDataProvider):
    """
    Concrete implementation of MarketDataProvider for Dhan API.
    Provides fast real-time data and historical data using dhanhq.
    """

    # Class-level caches and mappings for BSE Cash Equity (STEP 234-A)
    _bse_symbol_to_security_id: Dict[str, str] = {}
    _bse_symbol_to_metadata: Dict[str, Dict[str, Any]] = {}
    _bse_security_id_to_metadata: Dict[str, Dict[str, Any]] = {}

    def __init__(self, client_id: str, access_token: str) -> None:
        self.client_id = client_id
        self.access_token = access_token
        self._is_connected = False
        self.dhan = None
        self.yahoo_fallback = YahooFinanceProvider()
        
        # Caches
        self.symbol_to_security_id = {}
        self.bse_symbol_to_security_id = {}
        self.bse_symbol_to_metadata = {}
        self.bse_security_id_to_metadata = {}
        self._cache_ltp = {}
        self._cache_ttl = 30 # seconds
        
        logger.info("Initialized DhanProvider.")

    def connect(self) -> bool:
        """
        Establishes connection to Dhan API using DhanContext.
        """
        try:
            from dhanhq import dhanhq, DhanContext
            # New dhanhq API: requires DhanContext object
            context = DhanContext(self.client_id, self.access_token)
            self.dhan = dhanhq(context)
            
            # Verify connection by getting fund limits
            funds = self.dhan.get_fund_limits()
            if isinstance(funds, dict) and funds.get('status') == 'success':
                self._is_connected = True
                logger.info("[SUCCESS] Successfully connected to Dhan API.")
                self._load_instruments()
                self.yahoo_fallback.connect()
                return True
            else:
                logger.warning(f"Dhan connected but fund check returned: {funds}")
                # Still mark connected — API responded
                self._is_connected = True
                self._load_instruments()
                self.yahoo_fallback.connect()
                return True
        except Exception as e:
            logger.error(f"Error connecting to Dhan: {e}")
            self.yahoo_fallback.connect()
            return False


    def disconnect(self) -> bool:
        self._is_connected = False
        self.yahoo_fallback.disconnect()
        return True

    def is_connected(self) -> bool:
        return self._is_connected

    def _load_instruments(self):
        """
        Downloads and parses the Dhan API scrip master CSV.
        Maps NSE symbols (e.g. RELIANCE) to security_id and preserves
        BSE Cash Equity metadata in dedicated exchange-aware mappings.
        """
        try:
            url = "https://images.dhan.co/api-data/api-scrip-master.csv"
            import tempfile
            temp_path = os.path.join(tempfile.gettempdir(), "api-scrip-master.csv")
            
            if not os.path.exists(temp_path) or (datetime.now().timestamp() - os.path.getmtime(temp_path) > 86400):
                try:
                    logger.info("Downloading Dhan instrument master CSV...")
                    urllib.request.urlretrieve(url, temp_path)
                except Exception as dl_err:
                    if os.path.exists(temp_path):
                        logger.warning(f"Could not refresh Dhan instrument CSV ({dl_err}); falling back to local cache.")
                    else:
                        raise dl_err
            
            # Read CSV and build map
            df = pd.read_csv(temp_path, low_memory=False)
            
            # Filter for NSE EQUITY
            nse_df = df[(df['SEM_EXM_EXCH_ID'] == 'NSE') & ((df['SEM_SERIES'] == 'EQ') | (df['SEM_SERIES'] == 'IN'))] if 'SEM_EXM_EXCH_ID' in df.columns else df
            
            for index, row in nse_df.iterrows():
                if 'SEM_TRADING_SYMBOL' in row and 'SEM_SMST_SECURITY_ID' in row:
                    sym = str(row['SEM_TRADING_SYMBOL']).strip()
                    sec_id = str(row['SEM_SMST_SECURITY_ID']).strip()
                    self.symbol_to_security_id[sym] = sec_id
                
            # Explicit mappings for indices
            # Dhan historically listed under IDX; modern CSVs list under SEM_EXM_EXCH_ID == 'NSE' with SEM_INSTRUMENT_NAME == 'INDEX' or SEM_SEGMENT == 'I'
            idx_mask = (df['SEM_EXM_EXCH_ID'] == 'IDX') if 'SEM_EXM_EXCH_ID' in df.columns else False
            if 'SEM_INSTRUMENT_NAME' in df.columns and 'SEM_EXM_EXCH_ID' in df.columns:
                idx_mask = idx_mask | ((df['SEM_EXM_EXCH_ID'] == 'NSE') & ((df['SEM_INSTRUMENT_NAME'] == 'INDEX') | (df.get('SEM_SEGMENT') == 'I')))
            idx_df = df[idx_mask] if isinstance(idx_mask, pd.Series) else df
            for index, row in idx_df.iterrows():
                if 'SEM_TRADING_SYMBOL' in row and 'SEM_SMST_SECURITY_ID' in row:
                    sym = str(row['SEM_TRADING_SYMBOL']).strip()
                    sec_id = str(row['SEM_SMST_SECURITY_ID']).strip()
                    self.symbol_to_security_id[sym] = sec_id
                    custom = str(row.get('SEM_CUSTOM_SYMBOL', '') or '').strip()
                    if custom:
                        self.symbol_to_security_id[custom] = sec_id

            # Mapping for RAHUUL_RADAR symbols
            if 'NIFTY 50' in self.symbol_to_security_id:
                self.symbol_to_security_id['^NSEI'] = self.symbol_to_security_id['NIFTY 50']
            elif 'NIFTY-50' in self.symbol_to_security_id:
                 self.symbol_to_security_id['^NSEI'] = self.symbol_to_security_id['NIFTY-50']
            elif 'NIFTY' in self.symbol_to_security_id:
                 self.symbol_to_security_id['^NSEI'] = self.symbol_to_security_id['NIFTY']
                 
            if 'NIFTY BANK' in self.symbol_to_security_id:
                self.symbol_to_security_id['^NSEBANK'] = self.symbol_to_security_id['NIFTY BANK']
            elif 'BANKNIFTY' in self.symbol_to_security_id:
                self.symbol_to_security_id['^NSEBANK'] = self.symbol_to_security_id['BANKNIFTY']

            logger.info(f"Loaded {len(self.symbol_to_security_id)} Dhan instruments.")

            # ── BSE Cash Equity Ingestion (STEP 234-A) ───────────────────────────
            # Separate mapping strictly for BSE Cash Equity to prevent collision with NSE.
            if not hasattr(self, 'bse_symbol_to_security_id') or self.bse_symbol_to_security_id is None:
                self.bse_symbol_to_security_id = {}
            if not hasattr(self, 'bse_symbol_to_metadata') or self.bse_symbol_to_metadata is None:
                self.bse_symbol_to_metadata = {}
            if not hasattr(self, 'bse_security_id_to_metadata') or self.bse_security_id_to_metadata is None:
                self.bse_security_id_to_metadata = {}

            if 'SEM_EXM_EXCH_ID' in df.columns and 'SEM_SEGMENT' in df.columns:
                bse_mask = (df['SEM_EXM_EXCH_ID'] == 'BSE') & (df['SEM_SEGMENT'] == 'E')
                if 'SEM_INSTRUMENT_NAME' in df.columns:
                    bse_mask = bse_mask & (df['SEM_INSTRUMENT_NAME'] == 'EQUITY')
                bse_df = df[bse_mask]

                # Deterministic deduplication: sort by security ID so loading order is reproducible
                if 'SEM_SMST_SECURITY_ID' in bse_df.columns:
                    bse_df = bse_df.sort_values(by='SEM_SMST_SECURITY_ID', ascending=True)

                for _, row in bse_df.iterrows():
                    if 'SEM_TRADING_SYMBOL' not in row or 'SEM_SMST_SECURITY_ID' not in row:
                        continue
                    raw_sym = str(row['SEM_TRADING_SYMBOL']).strip()
                    sec_id = str(row['SEM_SMST_SECURITY_ID']).strip()
                    if not raw_sym or not sec_id or raw_sym.lower() == 'nan' or sec_id.lower() == 'nan':
                        continue

                    sym_upper = raw_sym.upper()
                    custom_sym = str(row.get('SEM_CUSTOM_SYMBOL', '') or '').strip()
                    symbol_name = str(row.get('SM_SYMBOL_NAME', '') or '').strip()
                    series = str(row.get('SEM_SERIES', '') or '').strip()
                    segment = str(row.get('SEM_SEGMENT', 'E') or 'E').strip()
                    inst_type = str(row.get('SEM_INSTRUMENT_NAME', 'EQUITY') or 'EQUITY').strip()
                    exchange = str(row.get('SEM_EXM_EXCH_ID', 'BSE') or 'BSE').strip()

                    lot_size = 1
                    try:
                        if 'SEM_LOT_UNITS' in row and pd.notna(row['SEM_LOT_UNITS']):
                            lot_size = int(row['SEM_LOT_UNITS'])
                    except (ValueError, TypeError):
                        lot_size = 1

                    tick_size = 0.05
                    try:
                        if 'SEM_TICK_SIZE' in row and pd.notna(row['SEM_TICK_SIZE']):
                            tick_size = float(row['SEM_TICK_SIZE'])
                    except (ValueError, TypeError):
                        tick_size = 0.05

                    meta: Dict[str, Any] = {
                        "exchange": exchange,
                        "segment": segment,
                        "series": series,
                        "instrument_type": inst_type,
                        "security_id": sec_id,
                        "dhan_security_id": sec_id,
                        "trading_symbol": sym_upper,
                        "custom_symbol": custom_sym,
                        "symbol_name": symbol_name,
                        "lot_size": lot_size,
                        "tick_size": tick_size,
                    }

                    bo_sym = f"{sym_upper}.BO"
                    if sym_upper not in self.bse_symbol_to_security_id:
                        self.bse_symbol_to_security_id[sym_upper] = sec_id
                        self.bse_symbol_to_security_id[bo_sym] = sec_id
                        self.bse_symbol_to_metadata[sym_upper] = meta
                        self.bse_symbol_to_metadata[bo_sym] = meta

                    if sec_id not in self.bse_security_id_to_metadata:
                        self.bse_security_id_to_metadata[sec_id] = meta

                logger.info(
                    f"Loaded {len(self.bse_security_id_to_metadata)} unique BSE Cash Equity instruments."
                )

                # Keep class-level copies updated on DhanProvider
                DhanProvider._bse_symbol_to_security_id = dict(self.bse_symbol_to_security_id)
                DhanProvider._bse_symbol_to_metadata = dict(self.bse_symbol_to_metadata)
                DhanProvider._bse_security_id_to_metadata = dict(self.bse_security_id_to_metadata)
        except Exception as e:
            logger.error(f"Failed to load Dhan instruments: {e}")

    # ── BSE Instrument Accessors (STEP 234-A) ────────────────────────────────

    def get_bse_metadata(self, symbol: str) -> Optional[Dict[str, Any]]:
        """
        Retrieves BSE Cash Equity metadata for a symbol or security ID.
        Supports exchange-qualified symbols (e.g. 'RELIANCE.BO'), raw trading symbols ('RELIANCE'),
        and BSE numeric security IDs ('500325').
        Returns a copy of the metadata dict, or None if not found in BSE instruments.
        """
        if not symbol:
            return None
        clean = str(symbol).strip().upper()
        if not clean:
            return None

        # 1. Check instance metadata cache
        meta = getattr(self, "bse_symbol_to_metadata", {}).get(clean)
        if meta is None and clean.endswith(".BO"):
            base = clean[:-3].strip()
            meta = getattr(self, "bse_symbol_to_metadata", {}).get(base)
        if meta is None and clean.isdigit():
            meta = getattr(self, "bse_security_id_to_metadata", {}).get(clean)

        # 2. Fall back to class-level cache
        if meta is None:
            meta = DhanProvider._bse_symbol_to_metadata.get(clean)
            if meta is None and clean.endswith(".BO"):
                base = clean[:-3].strip()
                meta = DhanProvider._bse_symbol_to_metadata.get(base)
            if meta is None and clean.isdigit():
                meta = DhanProvider._bse_security_id_to_metadata.get(clean)

        return dict(meta) if meta is not None else None

    def get_bse_security_id(self, symbol: str) -> Optional[str]:
        """
        Retrieves Dhan BSE Cash Equity security ID for a symbol.
        Supports exchange-qualified symbols (e.g. 'RELIANCE.BO'), raw trading symbols ('RELIANCE'),
        and valid numeric security IDs ('500325').
        Returns Dhan security ID string, or None if not found in BSE instruments.
        """
        if not symbol:
            return None
        clean = str(symbol).strip().upper()
        if not clean:
            return None

        # 1. Direct instance lookup
        sec_id = getattr(self, "bse_symbol_to_security_id", {}).get(clean)
        if sec_id is None and clean.endswith(".BO"):
            base = clean[:-3].strip()
            sec_id = getattr(self, "bse_symbol_to_security_id", {}).get(base)
        if sec_id is None and clean.isdigit():
            if clean in getattr(self, "bse_security_id_to_metadata", {}):
                return clean

        # 2. Fall back to class-level cache
        if sec_id is None:
            sec_id = DhanProvider._bse_symbol_to_security_id.get(clean)
            if sec_id is None and clean.endswith(".BO"):
                base = clean[:-3].strip()
                sec_id = DhanProvider._bse_symbol_to_security_id.get(base)
            if sec_id is None and clean.isdigit():
                if clean in DhanProvider._bse_security_id_to_metadata:
                    return clean

        return str(sec_id).strip() if sec_id else None

    def _get_clean_symbol(self, symbol: str) -> str:
        s = symbol.upper().replace('.NS', '').replace('.BO', '')
        return s

    def get_last_price(self, symbol: str) -> float:
        if not self._is_connected:
            return self.yahoo_fallback.get_last_price(symbol)
            
        clean_sym = self._get_clean_symbol(symbol)
        sec_id = self.symbol_to_security_id.get(clean_sym)
        
        exchange = "NSE_EQ"
        if clean_sym in ["^NSEI", "^NSEBANK"] or not sec_id:
             exchange = "IDX_I"

        if not sec_id:
            # Maybe the user appended -EQ or something, try mapping fallback
            sec_id = self.symbol_to_security_id.get(f"{clean_sym}-EQ")
            if not sec_id:
                return self.yahoo_fallback.get_last_price(symbol)
            
        try:
            now = datetime.now()
            if symbol in self._cache_ltp:
                cached_time, price = self._cache_ltp[symbol]
                if (now - cached_time).total_seconds() < 5:
                    return price
            
            # Fetch LTP from Dhan Market Quote API. 
            # Note: For free dhanhq we can use market quote or rely on fallback if it fails.
            # Some segments like IDX_I might require different endpoints in v2.
            # We wrap this in try-catch so it safely falls back to Yahoo.
            # Using standard dict format for market_quote in dhanhq: 
            # dhan.market_quote({'exchange_segment': 'NSE_EQ', 'security_id': sec_id})
            
            try:
                 res = self.dhan.market_quote({sec_id: exchange})
                 if hasattr(res, 'get') and res.get('status') == 'success':
                     data = res.get('data', {})
                     if data:
                         first_key = list(data.keys())[0]
                         ltp = data[first_key].get('last_price', 0.0)
                         if ltp > 0:
                             self._cache_ltp[symbol] = (now, float(ltp))
                             return float(ltp)
            except Exception as e:
                 logger.debug(f"Dhan market_quote parsing failed for {sec_id}: {e}")
                 
        except Exception as e:
            logger.error(f"Dhan API LTP error for {symbol}: {e}")
            
        return self.yahoo_fallback.get_last_price(symbol)

    def get_ohlcv(self, symbol: str, interval: str = "1d", period: str = "3mo") -> List[OHLCV]:
        """
        Fallback to yahoo if requested by get_ohlcv.
        But for strictly Dhan, get_historical_data should be used.
        """
        return self.yahoo_fallback.get_ohlcv(symbol, interval, period)
        
    def pre_cache(self, symbols: List[str], interval: str = "1d", period: str = "3mo") -> None:
        """Delegates pre-caching to the Yahoo fallback provider."""
        if hasattr(self.yahoo_fallback, 'pre_cache'):
            self.yahoo_fallback.pre_cache(symbols, interval, period)

    def get_daily_candles(
        self,
        symbol: str,
        interval: str = "1d",
        period: str = "3mo"
    ) -> List[OHLCV]:
        """
        Retrieves native daily historical OHLCV candles for BSE Cash Equity instruments
        via Dhan's historical_daily_data API endpoint.
        
        Args:
            symbol: BSE ticker symbol ending in '.BO' (e.g. 'RELIANCE.BO').
            interval: Timeframe interval (strictly '1d').
            period: Lookback period (default '3mo').
            
        Returns:
            List[OHLCV]: Chronologically sorted list of standard OHLCV candle objects.
        """
        # A. Input Validation
        if not symbol or not isinstance(symbol, str):
            return []

        norm_sym = symbol.strip().upper()
        if not norm_sym.endswith(".BO"):
            logger.debug(f"DhanProvider.get_daily_candles rejected non-BSE symbol: {symbol}")
            return []

        if str(interval).strip().lower() != "1d":
            logger.debug(f"DhanProvider.get_daily_candles rejected unsupported interval: {interval}")
            return []

        norm_period = str(period or "3mo").strip().lower()
        date_range = self._calculate_daily_date_range(norm_period)
        if not date_range:
            logger.debug(f"DhanProvider.get_daily_candles rejected unsupported period: {period}")
            return []
        from_date, to_date = date_range

        # Connection check
        if not self._is_connected or self.dhan is None:
            logger.warning("DhanProvider.get_daily_candles: Dhan client is not connected.")
            return []

        # B. Resolve Security ID using existing BSE mapping
        sec_id = self.get_bse_security_id(norm_sym)
        if not sec_id:
            logger.warning(f"DhanProvider.get_daily_candles: BSE Security ID not found for {norm_sym}")
            return []

        # D. Native Dhan API Call
        try:
            res = self.dhan.historical_daily_data(
                security_id=str(sec_id).strip(),
                exchange_segment="BSE_EQ",
                instrument_type="EQUITY",
                from_date=from_date,
                to_date=to_date,
                expiry_code=0,
                oi=False
            )
        except Exception as e:
            logger.error(f"Dhan API historical_daily_data exception for {norm_sym}: {type(e).__name__}: {e}")
            return []

        # E. Response Parsing & Validation
        return self._parse_dhan_historical_response(res, norm_sym)

    @staticmethod
    def _calculate_daily_date_range(period: str) -> Optional[Tuple[str, str]]:
        """
        Calculates (from_date, to_date) as YYYY-MM-DD strings for Dhan daily historical query.
        """
        norm = str(period or "").strip().lower()
        now = datetime.now()
        to_date = now.strftime("%Y-%m-%d")

        if norm == "3mo":
            year = now.year
            month = now.month - 3
            if month <= 0:
                month += 12
                year -= 1
            max_days = calendar.monthrange(year, month)[1]
            from_dt = datetime(year, month, min(now.day, max_days))
            return from_dt.strftime("%Y-%m-%d"), to_date
        elif norm == "1mo":
            year = now.year
            month = now.month - 1
            if month <= 0:
                month += 12
                year -= 1
            max_days = calendar.monthrange(year, month)[1]
            from_dt = datetime(year, month, min(now.day, max_days))
            return from_dt.strftime("%Y-%m-%d"), to_date
        elif norm == "6mo":
            year = now.year
            month = now.month - 6
            if month <= 0:
                month += 12
                year -= 1
            max_days = calendar.monthrange(year, month)[1]
            from_dt = datetime(year, month, min(now.day, max_days))
            return from_dt.strftime("%Y-%m-%d"), to_date
        elif norm in ("1y", "12mo"):
            year = now.year - 1
            max_days = calendar.monthrange(year, now.month)[1]
            from_dt = datetime(year, now.month, min(now.day, max_days))
            return from_dt.strftime("%Y-%m-%d"), to_date
        elif norm in ("2y", "24mo"):
            year = now.year - 2
            max_days = calendar.monthrange(year, now.month)[1]
            from_dt = datetime(year, now.month, min(now.day, max_days))
            return from_dt.strftime("%Y-%m-%d"), to_date
        elif norm in ("5y", "60mo"):
            year = now.year - 5
            max_days = calendar.monthrange(year, now.month)[1]
            from_dt = datetime(year, now.month, min(now.day, max_days))
            return from_dt.strftime("%Y-%m-%d"), to_date
        return None

    @classmethod
    def _parse_dhan_historical_response(cls, res: Any, symbol: str) -> List[OHLCV]:
        """
        Parses Dhan columnar response into a list of validated OHLCV objects.
        """
        if not isinstance(res, dict):
            logger.warning(f"DhanProvider: Invalid response type for {symbol}: {type(res).__name__}")
            return []

        status = str(res.get("status", "")).strip().lower()
        if status != "success":
            remarks = res.get("remarks") or res.get("message") or "Unknown API failure"
            logger.warning(f"DhanProvider: API returned non-success for {symbol}: {remarks}")
            return []

        data = res.get("data")
        if not isinstance(data, dict) or not data:
            logger.warning(f"DhanProvider: Missing data dictionary in response for {symbol}")
            return []

        ts_arr = (
            data.get("timestamp") or 
            data.get("start_Time") or 
            data.get("time") or 
            data.get("date")
        )
        open_arr = data.get("open")
        high_arr = data.get("high")
        low_arr = data.get("low")
        close_arr = data.get("close")
        vol_arr = data.get("volume")

        if not all(isinstance(arr, (list, tuple)) for arr in [ts_arr, open_arr, high_arr, low_arr, close_arr]):
            logger.warning(f"DhanProvider: Required OHLCV columnar arrays missing or malformed for {symbol}")
            return []

        n = len(ts_arr)
        if n == 0 or len(open_arr) != n or len(high_arr) != n or len(low_arr) != n or len(close_arr) != n:
            logger.warning(f"DhanProvider: Columnar array length mismatch for {symbol}")
            return []

        if vol_arr is not None and isinstance(vol_arr, (list, tuple)) and len(vol_arr) != n:
            logger.warning(f"DhanProvider: Volume array length mismatch for {symbol}")
            return []

        candles: List[OHLCV] = []
        for i in range(n):
            try:
                raw_ts = ts_arr[i]
                dt = cls._parse_timestamp(raw_ts)
                if dt is None:
                    continue

                o = float(open_arr[i])
                h = float(high_arr[i])
                l = float(low_arr[i])
                c = float(close_arr[i])
                v = int(float(vol_arr[i])) if vol_arr and i < len(vol_arr) and vol_arr[i] is not None else 0

                if not (math.isfinite(o) and math.isfinite(h) and math.isfinite(l) and math.isfinite(c) and math.isfinite(v)):
                    continue
                if o <= 0 or h <= 0 or l <= 0 or c <= 0 or v < 0:
                    continue

                if h < max(o, c, l) or l > min(o, c, h):
                    continue

                candles.append(OHLCV(
                    timestamp=dt,
                    open=o,
                    high=h,
                    low=l,
                    close=c,
                    volume=v
                ))
            except (ValueError, TypeError, OverflowError):
                continue

        candles.sort(key=lambda x: x.timestamp)
        return candles

    @staticmethod
    def _parse_timestamp(raw_ts: Any) -> Optional[datetime]:
        """
        Parses epoch seconds, epoch milliseconds, ISO string, or date string into IST-aware datetime.
        """
        if raw_ts is None:
            return None
        if isinstance(raw_ts, datetime):
            if raw_ts.tzinfo is None:
                return raw_ts.replace(tzinfo=IST_TZ)
            return raw_ts.astimezone(IST_TZ)

        if isinstance(raw_ts, (int, float)):
            try:
                val = float(raw_ts)
                if not math.isfinite(val) or val <= 0:
                    return None
                if val > 1e11:
                    val /= 1000.0
                return datetime.fromtimestamp(val, tz=IST_TZ)
            except (ValueError, OverflowError, OSError):
                return None

        if isinstance(raw_ts, str):
            s = raw_ts.strip()
            if not s:
                return None
            try:
                val = float(s)
                if val > 1e11:
                    val /= 1000.0
                return datetime.fromtimestamp(val, tz=IST_TZ)
            except ValueError:
                pass

            try:
                dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    return dt.replace(tzinfo=IST_TZ)
                return dt.astimezone(IST_TZ)
            except ValueError:
                pass

            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d-%m-%Y %H:%M:%S", "%d-%m-%Y"):
                try:
                    return datetime.strptime(s, fmt).replace(tzinfo=IST_TZ)
                except ValueError:
                    continue

        return None
        
    def get_historical_data(self, symbol: str, interval: str = "1", days: int = 2) -> List[OHLCV]:
        if not self._is_connected:
            raise Exception("Dhan API not connected")
            
        clean_sym = self._get_clean_symbol(symbol)
        sec_id = self.symbol_to_security_id.get(clean_sym)
        if not sec_id:
            raise Exception(f"Security ID not found for {clean_sym}")
            
        exchange = "NSE_EQ"
        if clean_sym in ["^NSEI", "^NSEBANK"]:
            exchange = "IDX_I"
            
        try:
            to_date = datetime.now().strftime("%Y-%m-%d")
            from_date = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
            
            # Map interval correctly (dhanhq typically supports 1, 5, 15, 25, 60)
            int_map = {"1": 1, "5": 5, "15": 15, "30": 15, "60": 60}
            dhan_interval = int_map.get(interval, 1)
            
            res = self.dhan.intraday_minute_data(
                security_id=sec_id,
                exchange_segment=exchange,
                instrument_type='EQUITY' if exchange == 'NSE_EQ' else 'INDEX',
                from_date=from_date,
                to_date=to_date,
                interval=dhan_interval
            )
            
            if res and hasattr(res, 'get') and res.get('status') == 'success':
                data = res.get('data', {})
                if not data or not data.get('start_Time'):
                    return []
                    
                ohlcv_list = []
                # Dhan returns lists of columns
                starts = data.get('start_Time', [])
                opens = data.get('open', [])
                highs = data.get('high', [])
                lows = data.get('low', [])
                closes = data.get('close', [])
                volumes = data.get('volume', [])
                
                for i in range(len(starts)):
                    # Convert Dhan timestamp to ISO format string
                    # Dhan timestamp might be integer or string (epoch or custom format)
                    # Let's rely on standard datetime conversion if possible, or just raw string if it's already string
                    try:
                        ts = int(starts[i])
                        dt = datetime.fromtimestamp(ts).isoformat()
                    except (ValueError, TypeError):
                        dt = str(starts[i])
                        
                    ohlcv_list.append(OHLCV(
                        open=float(opens[i]),
                        high=float(highs[i]),
                        low=float(lows[i]),
                        close=float(closes[i]),
                        volume=int(volumes[i]) if volumes else 0,
                        timestamp=dt
                    ))
                return ohlcv_list
            else:
                logger.error(f"Dhan API historical data error for {symbol}: {res}")
                return []
                
        except Exception as e:
            logger.error(f"Error fetching historical data from Dhan for {symbol}: {e}")
            return []

    def get_volume(self, symbol: str) -> int:
        return self.yahoo_fallback.get_volume(symbol)

    def get_market_status(self) -> MarketStatus:
        return self.yahoo_fallback.get_market_status()

    def get_historical(self, symbol: str, interval: str = "1d", period: str = "1mo") -> Any:
        return self.yahoo_fallback.get_historical(symbol, interval, period)

    def get_intraday(self, symbol: str, interval: str = "15m", period: str = "5d") -> Any:
        return self.yahoo_fallback.get_intraday(symbol, interval, period)

    def get_quote(self, symbol: str) -> Dict[str, Any]:
        return self.yahoo_fallback.get_quote(symbol)

    def get_option_chain(self, symbol: str, expiry: str = None) -> Dict[str, Any]:
        return self.yahoo_fallback.get_option_chain(symbol, expiry)

    def health(self) -> Dict[str, Any]:
        return {
            "status": "connected" if self._is_connected else "disconnected",
            "provider": "DhanProvider",
            "instruments_loaded": len(self.symbol_to_security_id),
            "bse_instruments_loaded": len(getattr(self, "bse_security_id_to_metadata", {})),
        }

    def latency(self) -> float:
        return 0.0
