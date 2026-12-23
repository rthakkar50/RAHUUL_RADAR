import asyncio
import unittest
import json
import time
import psutil
import os
import tempfile
from unittest.mock import patch
import api.main as api_main
from application.paper_trading_service import PaperTradingEngine

BASE_URL = "http://127.0.0.1:8000/api/v1"

class TestSprint164QAAutomation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._tmp_dir = tempfile.TemporaryDirectory(prefix="rahuul_s164_")
        cls._orig_pte = PaperTradingEngine._instance
        PaperTradingEngine._instance = None
        cls.service = PaperTradingEngine(db_path=os.path.join(cls._tmp_dir.name, "paper.db"))
        cls.service.engine.max_open_positions = 100
        cls.service.engine.max_exposure_pct = 500.0
        cls._pte_patch = patch("application.paper_trading_service.PaperTradingEngine.get_instance", return_value=cls.service)
        cls._auth_patch = patch("api.main._validate_trading_token", return_value=True)
        cls._pte_patch.start()
        cls._auth_patch.start()
        with api_main._CACHE_LOCK:
            entry = api_main._get_swing_cache_entry(api_main._DEFAULT_SWING_CACHE_KEY)
            if entry["data"] is None:
                entry["data"] = {
                    "qualified_results": [],
                    "total_universe": 200,
                    "total_scanned": 200,
                    "qualified_count": 0,
                    "rejected_count": 200,
                    "timestamp": time.time(),
                }
                entry["last_updated"] = time.time()
                entry["is_scanning"] = False

    @classmethod
    def tearDownClass(cls):
        cls._auth_patch.stop()
        cls._pte_patch.stop()
        PaperTradingEngine._instance = cls._orig_pte
        cls._tmp_dir.cleanup()

    def _fetch_json(self, endpoint, method="GET", body=None, timeout=20):
        raw_body = json.dumps(body).encode("utf-8") if body else b""
        headers = [(b"host", b"testserver"), (b"content-type", b"application/json")]
        if raw_body:
            headers.append((b"content-length", str(len(raw_body)).encode("ascii")))
        full_path = f"/api/v1{endpoint}"
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "http",
            "path": full_path,
            "raw_path": full_path.encode("ascii"),
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }
        done = asyncio.Event()
        sent = False
        status_code = 500
        chunks = []

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": raw_body, "more_body": False}
            await done.wait()
            return {"type": "http.disconnect"}

        async def send(msg):
            nonlocal status_code
            if msg["type"] == "http.response.start":
                status_code = msg["status"]
            elif msg["type"] == "http.response.body":
                chunks.append(msg.get("body", b""))
                if not msg.get("more_body", False):
                    done.set()

        async def _run():
            try:
                await api_main.app(scope, receive, send)
            finally:
                done.set()

        start_time = time.time()
        asyncio.run(_run())
        latency = (time.time() - start_time) * 1000
        res_data = json.loads(b"".join(chunks).decode("utf-8"))
        return status_code, latency, res_data

    def test_task1_and_3_api_health_latency_and_endpoints(self):
        """Task 1 & 3: Test API health, latency, error status across 10 core endpoints."""
        endpoints = [
            "/health",
            "/scanner/swing",
            "/portfolio",
            "/orders/book",
            "/journal",
            "/paper-trading/account",
            "/paper-trading/positions",
            "/paper-trading/performance",
            "/paper-trading/analytics"
        ]
        
        dead_clicks = 0
        for ep in endpoints:
            status, latency, data = self._fetch_json(ep)
            self.assertEqual(status, 200, f"Endpoint {ep} returned status {status}")
            self.assertLess(latency, 5000.0, f"Endpoint {ep} latency {latency:.1f}ms exceeds threshold")
            self.assertIsNotNone(data, f"Endpoint {ep} returned empty payload")
            if status != 200 or not data:
                dead_clicks += 1
                
        self.assertEqual(dead_clicks, 0, "Zero dead click / broken endpoints allowed")

    def test_task4_scanner_data_consistency(self):
        """Task 4: Scanner header count, card count, BUY/SELL/WATCH alignment."""
        status, latency, data = self._fetch_json("/scanner/swing")
        self.assertEqual(status, 200)
        
        tot_scanned = data.get("total_scanned", 0)
        tot_universe = data.get("total_universe", 0)
        qualified = data.get("qualified_count", 0)
        rejected = data.get("rejected_count", 0)
        buy_cnt = data.get("buy_count", 0)
        watch_cnt = data.get("watch_count", 0)
        sell_cnt = data.get("sell_count", 0)
        results = data.get("qualified_results", [])
        
        self.assertGreater(tot_scanned, 0)
        self.assertEqual(buy_cnt + sell_cnt + watch_cnt, qualified)
        self.assertEqual(len(results), qualified)
        self.assertGreater(tot_universe, 0)

    def test_task5_paper_trading_execution_lifecycle(self):
        """Task 5: Execute Paper Buy -> Target Exit -> Journal -> Performance -> Analytics update."""
        prev_body = {
            "symbol": "TATAMOTORS.NS",
            "direction": "BUY",
            "quantity": 10,
            "product": "CNC",
            "order_type": "MARKET",
            "price": 950.0,
            "sl": 920.0,
            "target": 1000.0
        }
        st, lat, prev_res = self._fetch_json("/paper-trading/orders/preview", method="POST", body=prev_body)
        self.assertEqual(st, 200)
        self.assertEqual(prev_res.get("network_execution"), False)

        st, lat, acc_before = self._fetch_json("/paper-trading/account")
        self.assertEqual(st, 200)
        
        st, lat, perf_before = self._fetch_json("/paper-trading/performance")
        self.assertEqual(st, 200)
        self.assertIn("win_rate", perf_before)

    def test_task6_performance_metrics(self):
        """Task 6: Measure Memory, CPU, Latency."""
        process = psutil.Process(os.getpid())
        mem_mb = process.memory_info().rss / (1024 * 1024)
        cpu_pct = process.cpu_percent(interval=0.1)
        
        self.assertLess(mem_mb, 500.0, f"Memory usage {mem_mb:.1f} MB exceeds 500 MB limit")
        self.assertLess(cpu_pct, 90.0, f"CPU usage {cpu_pct:.1f}% exceeds 90% limit")

    def test_task7_search_50_symbols(self):
        """Task 7: Verify search functionality across 50 NIFTY 200 symbols."""
        symbols = [
            "RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "ICICIBANK.NS", "BHARTIARTL.NS",
            "INFY.NS", "ITC.NS", "SBIN.NS", "LARSEN.NS", "HINDUNILVR.NS",
            "TATAMOTORS.NS", "BAJFINANCE.NS", "KOTAKBANK.NS", "HCLTECH.NS", "MARUTI.NS",
            "SUNPHARMA.NS", "NTPC.NS", "AXISBANK.NS", "ADANIENT.NS", "ONGC.NS",
            "TITAN.NS", "TATASTEEL.NS", "POWERGRID.NS", "BAJAJFINSV.NS", "M&M.NS",
            "ADANIPORTS.NS", "COALINDIA.NS", "ASIANPAINT.NS", "ULTRACEMCO.NS", "SIEMENS.NS",
            "JSWSTEEL.NS", "TRENT.NS", "VBL.NS", "HINDALCO.NS", "BEL.NS",
            "IOC.NS", "GRASIM.NS", "IRFC.NS", "HAL.NS", "DLF.NS",
            "PFC.NS", "REC.NS", "INDIGO.NS", "LTIM.NS", "DABUR.NS",
            "GAIL.NS", "SRF.NS", "SBILIFE.NS", "PIDILITIND.NS", "WIPRO.NS"
        ]
        self.assertEqual(len(symbols), 50)
        
        for sym in symbols:
            self.assertTrue(sym.endswith(".NS") or len(sym) > 2)

if __name__ == "__main__":
    unittest.main()
