import os
import sys
import json
import asyncio
import subprocess
import unittest
from pathlib import Path
from collections import Counter
from unittest.mock import patch, MagicMock

from starlette.requests import Request
from fastapi import HTTPException

from api.main import (
    app,
    v1_router,
    _validate_trading_token,
    _validate_admin_token,
    _validate_emergency_action_token,
    _is_api_auth_enforced,
    get_portfolio,
    rebalance_portfolio,
    send_test_alert,
    activate_kill_switch,
    deactivate_kill_switch,
    disable_auto_trading,
    enable_auto_trading,
    switch_broker,
    clear_alert_history,
    dispatch_alerts,
    reset_paper_account_alias,
)


class TestSwaggerAndCorsSubprocess(unittest.TestCase):
    """
    Subprocess-isolated tests for app-initialization configurations:
    Swagger/OpenAPI documentation whitelist and CORS credentials.
    """

    def _run_isolated_script(self, code: str, custom_env: dict) -> str:
        repo_root = Path(__file__).resolve().parents[1]
        env = os.environ.copy()
        env.update(custom_env)
        env["PYTHONPATH"] = str(repo_root)
        res = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            cwd=repo_root,
        )
        if res.returncode != 0:
            raise RuntimeError(f"Subprocess failed with code {res.returncode}:\nSTDERR: {res.stderr}\nSTDOUT: {res.stdout}")
        return res.stdout.strip()

    def test_swagger_disabled_when_environment_missing_and_auth_false(self):
        """Case 1: ENVIRONMENT unset + ENFORCE_API_AUTH=false -> docs must be disabled (404)."""
        code = """
from api.main import app
doc_paths = [r.path for r in app.routes if getattr(r, 'path', None) in ('/docs', '/openapi.json')]
print('DOCS_COUNT:', len(doc_paths))
"""
        env = {"ENVIRONMENT": "", "ENFORCE_API_AUTH": "false", "ENABLE_API_DOCS": ""}
        out = self._run_isolated_script(code, env)
        self.assertIn("DOCS_COUNT: 0", out)

    def test_swagger_disabled_in_production_even_if_enable_docs_true(self):
        """Case 2: ENVIRONMENT=production + ENABLE_API_DOCS=true -> production safety overrides, docs disabled."""
        code = """
from api.main import app
doc_paths = [r.path for r in app.routes if getattr(r, 'path', None) in ('/docs', '/openapi.json')]
print('DOCS_COUNT:', len(doc_paths))
"""
        env = {"ENVIRONMENT": "production", "ENABLE_API_DOCS": "true"}
        out = self._run_isolated_script(code, env)
        self.assertIn("DOCS_COUNT: 0", out)

    def test_swagger_disabled_in_staging(self):
        """Case 3: ENVIRONMENT=staging (unknown/non-whitelisted) + ENABLE_API_DOCS=true -> docs disabled."""
        code = """
from api.main import app
doc_paths = [r.path for r in app.routes if getattr(r, 'path', None) in ('/docs', '/openapi.json')]
print('DOCS_COUNT:', len(doc_paths))
"""
        env = {"ENVIRONMENT": "staging", "ENABLE_API_DOCS": "true"}
        out = self._run_isolated_script(code, env)
        self.assertIn("DOCS_COUNT: 0", out)

    def test_swagger_enabled_only_in_whitelisted_env_with_opt_in(self):
        """Case 4: ENVIRONMENT=development + ENABLE_API_DOCS=true -> docs safely enabled."""
        code = """
from api.main import app
doc_paths = [r.path for r in app.routes if getattr(r, 'path', None) in ('/docs', '/openapi.json')]
print('DOCS_COUNT:', len(doc_paths))
"""
        env = {"ENVIRONMENT": "development", "ENABLE_API_DOCS": "true", "ENFORCE_API_AUTH": "false"}
        out = self._run_isolated_script(code, env)
        self.assertIn("DOCS_COUNT: 2", out)

    def test_cors_wildcard_forces_credentials_false(self):
        """CORS Rule: If '*' is in ALLOWED_ORIGINS, allow_credentials must be forced False."""
        code = """
from api.main import app
from starlette.middleware.cors import CORSMiddleware
cors_mw = next(m for m in app.user_middleware if m.cls == CORSMiddleware)
print('ALLOW_CREDS:', cors_mw.kwargs.get('allow_credentials'))
"""
        env = {"ALLOWED_ORIGINS": "*", "CORS_ALLOW_CREDENTIALS": "true"}
        out = self._run_isolated_script(code, env)
        self.assertIn("ALLOW_CREDS: False", out)

    def test_cors_explicit_origin_with_credentials_true(self):
        """CORS Rule: Explicit origin + CORS_ALLOW_CREDENTIALS=true -> allow_credentials is True."""
        code = """
from api.main import app
from starlette.middleware.cors import CORSMiddleware
cors_mw = next(m for m in app.user_middleware if m.cls == CORSMiddleware)
print('ALLOW_CREDS:', cors_mw.kwargs.get('allow_credentials'))
print('ALLOW_ORIGINS:', cors_mw.kwargs.get('allow_origins'))
"""
        env = {"ALLOWED_ORIGINS": "https://app.rahuulradar.com", "CORS_ALLOW_CREDENTIALS": "true"}
        out = self._run_isolated_script(code, env)
        self.assertIn("ALLOW_CREDS: True", out)
        self.assertIn("https://app.rahuulradar.com", out)

    def test_cors_explicit_origin_with_credentials_default_false(self):
        """CORS Rule: Explicit origin with CORS_ALLOW_CREDENTIALS unset -> allow_credentials defaults False."""
        code = """
from api.main import app
from starlette.middleware.cors import CORSMiddleware
cors_mw = next(m for m in app.user_middleware if m.cls == CORSMiddleware)
print('ALLOW_CREDS:', cors_mw.kwargs.get('allow_credentials'))
"""
        env = {"ALLOWED_ORIGINS": "https://app.rahuulradar.com", "CORS_ALLOW_CREDENTIALS": ""}
        out = self._run_isolated_script(code, env)
        self.assertIn("ALLOW_CREDS: False", out)


class TestStep199SecurityRemediation(unittest.TestCase):
    """
    Comprehensive isolated tests for Step 199 API Security Remediation.
    Tests every tier of authentication, least-privilege, multi-header inspection,
    server secret semantics, route inventory completeness, and direct-call safety.
    """

    def setUp(self):
        self.original_env = {}
        for var in ["ENFORCE_API_AUTH", "RADAR_API_KEY", "RADAR_ADMIN_TOKEN", "ADMIN_API_KEY"]:
            if var in os.environ:
                self.original_env[var] = os.environ[var]
                del os.environ[var]

    def tearDown(self):
        for var in ["ENFORCE_API_AUTH", "RADAR_API_KEY", "RADAR_ADMIN_TOKEN", "ADMIN_API_KEY"]:
            if var in self.original_env:
                os.environ[var] = self.original_env[var]
            elif var in os.environ:
                del os.environ[var]

    def _make_request(self, method="GET", path="/", headers=None):
        header_tuples = []
        if headers:
            if isinstance(headers, dict):
                for k, v in headers.items():
                    header_tuples.append((k.lower().encode("latin1"), v.encode("latin1")))
            elif isinstance(headers, list):
                for k, v in headers:
                    header_tuples.append((k.lower().encode("latin1"), v.encode("latin1")))

        scope = {
            "type": "http",
            "method": method,
            "path": path,
            "headers": header_tuples,
        }
        return Request(scope)

    # =========================================================================
    # Section 1: Route Inventory Duplicate Detection & Exact 87-Route Match
    # =========================================================================

    def test_route_inventory_no_duplicates_and_exact_87(self):
        """Preserves exact route paths without rstrip and asserts zero duplicates across all routes."""
        def join_prefixes(parent: str, child: str) -> str:
            if not parent:
                return child
            if parent.endswith("/") and child.startswith("/"):
                return parent + child[1:]
            if not parent.endswith("/") and not child.startswith("/"):
                return parent + "/" + child
            return parent + child

        def extract_exact_routes(app_or_router, prefix=""):
            routes = []
            route_list = getattr(app_or_router, "routes", [])
            for r in route_list:
                if hasattr(r, "methods") and hasattr(r, "path"):
                    for m in r.methods:
                        if m != "HEAD":
                            full_p = join_prefixes(prefix, r.path)
                            routes.append((m, full_p))
                elif hasattr(r, "original_router"):
                    sub_prefix = join_prefixes(prefix, getattr(r, "prefix", ""))
                    routes.extend(extract_exact_routes(r.original_router, prefix=sub_prefix))
                elif hasattr(r, "routes"):
                    sub_prefix = join_prefixes(prefix, getattr(r, "prefix", ""))
                    routes.extend(extract_exact_routes(r, prefix=sub_prefix))
            return routes

        all_route_pairs = extract_exact_routes(app)
        docs_paths = {"/docs", "/redoc", "/openapi.json", "/docs/oauth2-redirect"}
        business_pairs = [pair for pair in all_route_pairs if pair[1] not in docs_paths]

        # Use collections.Counter to detect duplicates
        counts = Counter(business_pairs)
        duplicates = {pair: c for pair, c in counts.items() if c > 1}
        self.assertEqual(len(duplicates), 0, f"Unexpected route duplicates detected: {duplicates}")

        approved_87_routes = {
            # Category 1: Public (20)
            ("GET", "/"), ("GET", "/api/v1"), ("GET", "/api/v1/version"), ("GET", "/api/v1/health"),
            ("GET", "/api/v1/telemetry"), ("GET", "/api/v1/metrics"), ("GET", "/api/v1/scanner/swing"),
            ("GET", "/api/v1/scanner/intraday"), ("GET", "/api/v1/scanner/audit"), ("GET", "/api/v1/scanner/audit/csv"),
            ("GET", "/api/v1/market"), ("GET", "/api/v1/dashboard"), ("GET", "/api/v1/sentinel"),
            ("GET", "/api/v1/news"), ("GET", "/api/v1/macro"), ("GET", "/api/v1/fno/option-chain"),
            ("GET", "/api/v1/stream/status"), ("GET", "/api/v1/replay/sessions"), ("GET", "/api/v1/replay/data"),
            ("GET", "/api/v1/replay/statistics"),
            # Category 2: Strict Admin-Only (7)
            ("POST", "/api/v1/risk/kill-switch/deactivate"), ("POST", "/api/v1/risk/auto-trading/enable"),
            ("POST", "/api/v1/brokers/switch"), ("DELETE", "/api/v1/alerts/history"),
            ("POST", "/api/v1/alerts/dispatch"), ("DELETE", "/api/v1/paper/reset"),
            ("POST", "/api/v1/alerts/test"),
            # Category 3: Emergency Dual-Auth (2)
            ("POST", "/api/v1/risk/kill-switch/activate"), ("POST", "/api/v1/risk/auto-trading/disable"),
            # Category 4: Staged Trading-Key (58)
            ("POST", "/api/v1/orders/preview"), ("POST", "/api/v1/orders/execute"),
            ("GET", "/api/v1/orders/book"), ("GET", "/api/v1/orders/trades"),
            ("POST", "/api/v1/orders/cancel/{order_id}"), ("GET", "/api/v1/orders/audit-log"),
            ("GET", "/api/v1/portfolio"), ("GET", "/api/v1/journal/open"),
            ("GET", "/api/v1/journal/closed"), ("GET", "/api/v1/journal/{trade_id}"),
            ("GET", "/api/v1/journal"), ("GET", "/api/v1/forensics"),
            ("GET", "/api/v1/portfolio-optimizer"), ("GET", "/api/v1/risk-command"),
            ("GET", "/api/v1/quant/backtest"), ("GET", "/api/v1/risk/report"),
            ("POST", "/api/v1/risk/validate"), ("GET", "/api/v1/risk/state"),
            ("GET", "/api/v1/paper-trading/account"), ("POST", "/api/v1/paper-trading/orders/preview"),
            ("POST", "/api/v1/paper-trading/orders/execute"), ("GET", "/api/v1/paper-trading/positions"),
            ("POST", "/api/v1/paper-trading/positions/{pos_id}/close"), ("GET", "/api/v1/paper-trading/journal"),
            ("GET", "/api/v1/paper-trading/performance"), ("GET", "/api/v1/paper-trading/analytics"),
            ("GET", "/api/v1/paper/portfolio"), ("GET", "/api/v1/paper/orders"),
            ("GET", "/api/v1/paper/history"), ("GET", "/api/v1/paper/replays"),
            ("GET", "/api/v1/brokers"), ("GET", "/api/v1/watchlists"),
            ("POST", "/api/v1/watchlists"), ("PUT", "/api/v1/watchlists/{watchlist_id}"),
            ("DELETE", "/api/v1/watchlists/{watchlist_id}"), ("GET", "/api/v1/watchlists/{watchlist_id}/analysis"),
            ("GET", "/api/v1/alerts"), ("GET", "/api/v1/alerts/unread"),
            ("POST", "/api/v1/alerts/{alert_id}/ack"), ("GET", "/api/v1/journal/pro"),
            ("GET", "/api/v1/journal/analytics"), ("GET", "/api/v1/journal/review"),
            ("GET", "/api/v1/journal/replay"), ("POST", "/api/v1/journal/tag"),
            ("POST", "/api/v1/journal/note"), ("POST", "/api/v1/journal/review"),
            ("GET", "/api/v1/copilot/context"), ("POST", "/api/v1/copilot/chat"),
            ("GET", "/api/v1/copilot/history"), ("DELETE", "/api/v1/copilot/history"),
            ("GET", "/api/v1/portfolio/analytics"), ("GET", "/api/v1/portfolio/risk"),
            ("GET", "/api/v1/portfolio/stress"), ("GET", "/api/v1/portfolio/benchmark"),
            ("POST", "/api/v1/portfolio/rebalance"), ("POST", "/api/v1/replay/start"),
            ("POST", "/api/v1/replay/stop"), ("POST", "/api/v1/replay/bookmark"),
        }

        registered_set = set(business_pairs)
        missing = approved_87_routes - registered_set
        self.assertEqual(len(missing), 0, f"Missing approved routes: {missing}")

        extra = registered_set - approved_87_routes
        # Approved post-Step-199 extensions:
        # - ("GET", "/api/v1/"): trailing-slash alias for v1_root (Public)
        # - ("POST", "/api/v1/orders/reconcile"): B3 execution reconciliation (_validate_trading_token)
        # - ("GET", "/api/v1/brokers/holdings"): B4 live broker holdings (_validate_trading_token on HTTP Request)
        # - ("POST", "/api/v1/brokers/paytm/oauth/start"): B4 Paytm OAuth initiation (_validate_trading_token)
        # - ("GET", "/api/v1/brokers/paytm/oauth/callback"): B4 Paytm OAuth browser callback (one-time cryptographic state validation)
        # - ("GET", "/api/v1/brokers/paytm/oauth/status"): B4 Paytm OAuth status polling (_validate_trading_token)
        approved_extension_routes = {
            ("GET", "/api/v1/"),
            ("POST", "/api/v1/orders/reconcile"),
            ("GET", "/api/v1/brokers/funds"),
            ("GET", "/api/v1/brokers/holdings"),
            ("GET", "/api/v1/brokers/positions"),
            ("POST", "/api/v1/brokers/paytm/oauth/start"),
            ("GET", "/api/v1/brokers/paytm/oauth/callback"),
            ("GET", "/api/v1/brokers/paytm/oauth/status"),
            ("GET", "/api/v1/risk/drawdown/config"),
            ("PUT", "/api/v1/risk/drawdown/config"),
            ("GET", "/api/v1/risk/drawdown/state"),
            ("GET", "/api/v1/risk/drawdown/audit"),
            # Stage-11B paper position SL/Target modification (_validate_trading_token)
            ("POST", "/api/v1/paper-trading/positions/{pos_id}/modify-levels"),
            # Stage-15A stock historical OHLCV endpoint
            ("GET", "/api/v1/stocks/{symbol}/ohlcv"),
            # Stage-16 Price Alerts & Stock News endpoints
            ("GET", "/api/v1/price-alerts"),
            ("POST", "/api/v1/price-alerts"),
            ("DELETE", "/api/v1/price-alerts/{alert_id}"),
            ("GET", "/api/v1/stocks/{symbol}/news"),
        }
        self.assertEqual(extra, approved_extension_routes, f"Unexpected extra routes: {extra - approved_extension_routes}")
        self.assertEqual(len(registered_set), len(approved_87_routes) + len(approved_extension_routes))

    # =========================================================================
    # Section 2: Server Secret 503 Semantics & Duplicate Header Defense
    # =========================================================================

    def test_server_secret_missing_returns_503(self):
        """When client credentials are provided but server secret is unset, must return HTTP 503."""
        # Trading helper
        req_trading = self._make_request(headers={"X-Api-Key": "provided_key"})
        with self.assertRaises(HTTPException) as cm:
            _validate_trading_token(req_trading)
        self.assertEqual(cm.exception.status_code, 503)

        # Admin helper
        req_admin = self._make_request(headers={"X-Admin-Token": "provided_admin"})
        with self.assertRaises(HTTPException) as cm:
            _validate_admin_token(req_admin)
        self.assertEqual(cm.exception.status_code, 503)

        # Emergency helper with trading key
        with self.assertRaises(HTTPException) as cm:
            _validate_emergency_action_token(req_trading)
        self.assertEqual(cm.exception.status_code, 503)

        # Emergency helper with admin token
        with self.assertRaises(HTTPException) as cm:
            _validate_emergency_action_token(req_admin)
        self.assertEqual(cm.exception.status_code, 503)

    def test_duplicate_headers_rejected_with_401(self):
        """Ambiguous duplicate credential headers must be rejected with HTTP 401."""
        os.environ["RADAR_API_KEY"] = "secret_trading"
        os.environ["RADAR_ADMIN_TOKEN"] = "secret_admin"

        # Duplicate X-Api-Key
        req_dup_key = self._make_request(headers=[("X-Api-Key", "k1"), ("X-Api-Key", "k2")])
        with self.assertRaises(HTTPException) as cm:
            _validate_trading_token(req_dup_key)
        self.assertEqual(cm.exception.status_code, 401)
        self.assertIn("duplicate", cm.exception.detail.lower())

        # Duplicate Authorization
        req_dup_auth = self._make_request(headers=[("Authorization", "Bearer a1"), ("Authorization", "Bearer a2")])
        with self.assertRaises(HTTPException) as cm:
            _validate_trading_token(req_dup_auth)
        self.assertEqual(cm.exception.status_code, 401)

        # Duplicate X-Admin-Token
        req_dup_admin = self._make_request(headers=[("X-Admin-Token", "adm1"), ("X-Admin-Token", "adm2")])
        with self.assertRaises(HTTPException) as cm:
            _validate_admin_token(req_dup_admin)
        self.assertEqual(cm.exception.status_code, 401)

    def test_malformed_and_empty_bearer_schemes_rejected_with_401(self):
        """Malformed Authorization schemes (e.g. Basic) or empty Bearer tokens must return HTTP 401."""
        os.environ["RADAR_API_KEY"] = "secret_trading"
        os.environ["RADAR_ADMIN_TOKEN"] = "secret_admin"

        # Basic scheme
        req_basic = self._make_request(headers={"Authorization": "Basic dXNlcjpwYXNz"})
        with self.assertRaises(HTTPException) as cm:
            _validate_trading_token(req_basic)
        self.assertEqual(cm.exception.status_code, 401)

        with self.assertRaises(HTTPException) as cm:
            _validate_admin_token(req_basic)
        self.assertEqual(cm.exception.status_code, 401)

        # Empty Bearer
        req_empty = self._make_request(headers={"Authorization": "Bearer "})
        with self.assertRaises(HTTPException) as cm:
            _validate_trading_token(req_empty)
        self.assertEqual(cm.exception.status_code, 401)

    # =========================================================================
    # Section 3: Category 4 Trading Token Multi-Header Tests
    # =========================================================================

    def test_category4_valid_admin_token_alone_in_staged_mode_rejected(self):
        """A valid Admin Token alone in staged mode must be rejected with 401 (never falls through)."""
        os.environ["ENFORCE_API_AUTH"] = "false"
        os.environ["RADAR_ADMIN_TOKEN"] = "secret_admin"
        os.environ["RADAR_API_KEY"] = "secret_trading"

        req = self._make_request(headers={"X-Admin-Token": "secret_admin"})
        with self.assertRaises(HTTPException) as cm:
            _validate_trading_token(req)
        self.assertEqual(cm.exception.status_code, 401)
        self.assertIn("Admin Token alone insufficient", cm.exception.detail)

    def test_category4_valid_admin_token_with_valid_trading_key_authorized(self):
        """Valid Admin Token + valid Trading Key -> Authorized."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_ADMIN_TOKEN"] = "secret_admin"
        os.environ["RADAR_API_KEY"] = "secret_trading"

        req = self._make_request(headers={"X-Admin-Token": "secret_admin", "X-Api-Key": "secret_trading"})
        self.assertTrue(_validate_trading_token(req))

    def test_category4_invalid_admin_token_with_valid_trading_key_rejected(self):
        """Invalid Admin Token + valid Trading Key -> Rejected with 401."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_ADMIN_TOKEN"] = "secret_admin"
        os.environ["RADAR_API_KEY"] = "secret_trading"

        req = self._make_request(headers={"X-Admin-Token": "wrong_admin", "X-Api-Key": "secret_trading"})
        with self.assertRaises(HTTPException) as cm:
            _validate_trading_token(req)
        self.assertEqual(cm.exception.status_code, 401)

    def test_category4_valid_trading_key_with_invalid_bearer_rejected(self):
        """Valid X-Api-Key + invalid Bearer -> Fail closed with 401."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "secret_trading"

        req = self._make_request(headers={"X-Api-Key": "secret_trading", "Authorization": "Bearer wrong_bearer"})
        with self.assertRaises(HTTPException) as cm:
            _validate_trading_token(req)
        self.assertEqual(cm.exception.status_code, 401)

    def test_category4_invalid_trading_key_with_valid_bearer_rejected(self):
        """Invalid X-Api-Key + valid Bearer -> Fail closed with 401."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "secret_trading"

        req = self._make_request(headers={"X-Api-Key": "wrong_trading", "Authorization": "Bearer secret_trading"})
        with self.assertRaises(HTTPException) as cm:
            _validate_trading_token(req)
        self.assertEqual(cm.exception.status_code, 401)

    def test_category4_zero_credentials_staged_vs_enforced(self):
        """Zero credentials in staged mode -> True (with warning). Zero credentials in enforced -> 401."""
        os.environ["RADAR_API_KEY"] = "secret_trading"
        req = self._make_request(headers={})

        # Staged mode
        os.environ["ENFORCE_API_AUTH"] = "false"
        self.assertTrue(_validate_trading_token(req))

        # Enforced mode
        os.environ["ENFORCE_API_AUTH"] = "true"
        with self.assertRaises(HTTPException) as cm:
            _validate_trading_token(req)
        self.assertEqual(cm.exception.status_code, 401)

    # =========================================================================
    # Section 4: Category 2 Admin Token Multi-Header Tests
    # =========================================================================

    def test_category2_trading_key_alone_rejected_with_401(self):
        """Trading key alone cannot perform Admin operations."""
        os.environ["RADAR_ADMIN_TOKEN"] = "secret_admin"
        os.environ["RADAR_API_KEY"] = "secret_trading"

        req = self._make_request(headers={"X-Api-Key": "secret_trading"})
        with self.assertRaises(HTTPException) as cm:
            _validate_admin_token(req)
        self.assertEqual(cm.exception.status_code, 401)

    def test_category2_valid_admin_with_invalid_bearer_rejected(self):
        """Valid Admin Token + invalid Bearer -> Fail closed with 401."""
        os.environ["RADAR_ADMIN_TOKEN"] = "secret_admin"

        req = self._make_request(headers={"X-Admin-Token": "secret_admin", "Authorization": "Bearer wrong"})
        with self.assertRaises(HTTPException) as cm:
            _validate_admin_token(req)
        self.assertEqual(cm.exception.status_code, 401)

    def test_category2_valid_admin_with_invalid_trading_key_rejected(self):
        """Valid Admin Token + conflicting invalid X-Api-Key -> Fail closed with 401."""
        os.environ["RADAR_ADMIN_TOKEN"] = "secret_admin"
        os.environ["RADAR_API_KEY"] = "secret_trading"

        req = self._make_request(headers={"X-Admin-Token": "secret_admin", "X-Api-Key": "wrong_trading"})
        with self.assertRaises(HTTPException) as cm:
            _validate_admin_token(req)
        self.assertEqual(cm.exception.status_code, 401)

    def test_category2_alerts_test_requires_admin_token(self):
        """POST /api/v1/alerts/test is Category 2 Admin-only; rejected without Admin Token."""
        os.environ["RADAR_ADMIN_TOKEN"] = "secret_admin"
        os.environ["RADAR_API_KEY"] = "secret_trading"

        # Missing token
        req_unauth = self._make_request(method="POST", path="/api/v1/alerts/test", headers={})
        with self.assertRaises(HTTPException) as cm:
            asyncio.run(send_test_alert(req_unauth))
        self.assertEqual(cm.exception.status_code, 401)

        # Trading key alone
        req_trade = self._make_request(method="POST", path="/api/v1/alerts/test", headers={"X-Api-Key": "secret_trading"})
        with self.assertRaises(HTTPException) as cm:
            asyncio.run(send_test_alert(req_trade))
        self.assertEqual(cm.exception.status_code, 401)

        # Admin token alone with mocked AlertManager
        req_admin = self._make_request(method="POST", path="/api/v1/alerts/test", headers={"X-Admin-Token": "secret_admin"})
        # Attach empty json body to request
        async def json_receive():
            return {"type": "http.request", "body": b'{"symbol": "NIFTY", "channel": "IN_APP"}'}
        req_admin._receive = json_receive

        with patch("alerts.alert_manager.AlertManager") as mock_am_cls:
            mock_am = MagicMock()
            mock_am.create_alert.return_value = {"id": "alt_001", "delivery_status": "SENT"}
            mock_am_cls.return_value = mock_am
            res = asyncio.run(send_test_alert(req_admin))
            self.assertEqual(res["status"], "ok")

    # =========================================================================
    # Section 5: Category 3 Emergency Dual-Auth Tests
    # =========================================================================

    def test_category3_emergency_invalid_admin_with_valid_trading_rejected(self):
        """Emergency Precedence: Invalid Admin Token + valid Trading Key must be rejected (NO fallback)."""
        os.environ["RADAR_ADMIN_TOKEN"] = "secret_admin"
        os.environ["RADAR_API_KEY"] = "secret_trading"

        req = self._make_request(headers={"X-Admin-Token": "wrong_admin", "X-Api-Key": "secret_trading"})
        with self.assertRaises(HTTPException) as cm:
            _validate_emergency_action_token(req)
        self.assertEqual(cm.exception.status_code, 401)

    def test_category3_emergency_valid_admin_with_invalid_trading_rejected(self):
        """Emergency Conflict: Valid Admin Token + invalid Trading Key must fail closed with 401."""
        os.environ["RADAR_ADMIN_TOKEN"] = "secret_admin"
        os.environ["RADAR_API_KEY"] = "secret_trading"

        req = self._make_request(headers={"X-Admin-Token": "secret_admin", "X-Api-Key": "wrong_trading"})
        with self.assertRaises(HTTPException) as cm:
            _validate_emergency_action_token(req)
        self.assertEqual(cm.exception.status_code, 401)

    def test_category3_emergency_valid_admin_or_trading_alone_authorized(self):
        """Emergency action authorized with either valid Admin Token alone OR valid Trading Key alone."""
        os.environ["RADAR_ADMIN_TOKEN"] = "secret_admin"
        os.environ["RADAR_API_KEY"] = "secret_trading"

        req_adm = self._make_request(headers={"X-Admin-Token": "secret_admin"})
        self.assertTrue(_validate_emergency_action_token(req_adm))

        req_trade = self._make_request(headers={"X-Api-Key": "secret_trading"})
        self.assertTrue(_validate_emergency_action_token(req_trade))

    @patch("core.live_risk_engine.LiveRiskEngine")
    def test_category3_endpoints_emergency_authorization(self, mock_risk_cls):
        """Kill-switch activate and auto-trading disable accept either valid Admin or Trading key."""
        os.environ["RADAR_ADMIN_TOKEN"] = "secret_admin"
        os.environ["RADAR_API_KEY"] = "secret_trading"

        mock_engine = MagicMock()
        mock_engine.activate_kill_switch.return_value = None
        mock_engine.cancel_all_pending.return_value = 0
        mock_engine.disable_auto_trading.return_value = None
        mock_risk_cls.get_instance.return_value = mock_engine

        # Activate kill switch with Trading Key
        req_trade = self._make_request(method="POST", path="/api/v1/risk/kill-switch/activate", headers={"X-Api-Key": "secret_trading"})
        res = asyncio.run(activate_kill_switch(req_trade))
        self.assertTrue(res["kill_switch"])

        # Disable auto trading with Admin Token
        req_admin = self._make_request(method="POST", path="/api/v1/risk/auto-trading/disable", headers={"X-Admin-Token": "secret_admin"})
        res_at = asyncio.run(disable_auto_trading(req_admin))
        self.assertFalse(res_at["auto_trading_enabled"])

    # =========================================================================
    # Section 6: Public Endpoints Non-Assertive Access
    # =========================================================================

    async def _call_asgi_get(self, path, headers=None):
        hdrs = [(b"host", b"testserver")]
        if headers:
            for k, v in headers.items():
                hdrs.append((k.lower().encode("ascii"), v.encode("ascii")))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode("ascii"),
            "query_string": b"",
            "headers": hdrs,
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        }
        done = asyncio.Event()
        sent = False
        status_code = 500
        body_chunks = []

        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await done.wait()
            return {"type": "http.disconnect"}

        async def send(msg):
            nonlocal status_code
            if msg["type"] == "http.response.start":
                status_code = msg["status"]
            elif msg["type"] == "http.response.body":
                body_chunks.append(msg.get("body", b""))
                if not msg.get("more_body", False):
                    done.set()

        try:
            await app(scope, receive, send)
        finally:
            done.set()
        return status_code, b"".join(body_chunks).decode("utf-8")

    def test_public_endpoints_accessible_without_auth(self):
        """Public Category 1 endpoints must never reject unauthenticated callers with 401 or 403."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "secret_trading"

        public_paths = [
            "/api/v1", "/api/v1/version", "/api/v1/health",
            "/api/v1/metrics", "/api/v1/scanner/swing", "/api/v1/scanner/intraday",
            "/api/v1/scanner/audit", "/api/v1/scanner/audit/csv", "/api/v1/market",
            "/api/v1/dashboard", "/api/v1/sentinel", "/api/v1/news", "/api/v1/macro",
            "/api/v1/fno/option-chain", "/api/v1/stream/status", "/api/v1/replay/sessions",
            "/api/v1/replay/data", "/api/v1/replay/statistics"
        ]

        with patch("api.main._run_background_scan"), \
             patch("api.main._run_background_intraday_scan"):
            for p in public_paths:
                status, _ = asyncio.run(self._call_asgi_get(p))
                self.assertNotIn(status, (401, 403), f"Public endpoint {p} was unexpectedly rejected with HTTP {status}")

    def test_telemetry_requires_trading_key_auth(self):
        """Stage-13L: GET /api/v1/telemetry requires valid trading key auth."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "secret_trading"

        # Missing API key -> HTTP 401
        status_missing, _ = asyncio.run(self._call_asgi_get("/api/v1/telemetry"))
        self.assertEqual(status_missing, 401)

        # Invalid API key -> HTTP 401
        status_invalid, _ = asyncio.run(self._call_asgi_get("/api/v1/telemetry", headers={"X-Api-Key": "wrong_key"}))
        self.assertEqual(status_invalid, 401)

        # Valid test API key -> HTTP 200 with telemetry payload
        status_ok, body_ok = asyncio.run(self._call_asgi_get("/api/v1/telemetry", headers={"X-Api-Key": "secret_trading"}))
        self.assertEqual(status_ok, 200)
        payload = json.loads(body_ok)
        self.assertIn("paytm_websocket", payload)

    # =========================================================================
    # Section 7: Portfolio Rebalance Advisory Safety & Direct Coroutine Calls
    # =========================================================================

    @patch("core.paytm_order_engine.PaytmOrderEngine")
    def test_portfolio_rebalance_advisory_only_zero_broker_execution(self, mock_order_engine_cls):
        """POST /api/v1/portfolio/rebalance calculates target allocations and executes zero broker orders."""
        os.environ["ENFORCE_API_AUTH"] = "true"
        os.environ["RADAR_API_KEY"] = "secret_trading"

        mock_engine = MagicMock()
        mock_order_engine_cls.return_value = mock_engine

        req = self._make_request(method="POST", path="/api/v1/portfolio/rebalance", headers={"X-Api-Key": "secret_trading"})
        res = asyncio.run(rebalance_portfolio(req))

        self.assertEqual(res["status"], "ok")
        self.assertIn("rebalance_actions", res)
        # Assert broker execution was never called
        self.assertEqual(mock_engine.execute_live_order.call_count, 0)
        self.assertEqual(mock_engine.place_order.call_count, 0)

    def test_direct_coroutine_calls_compatibility(self):
        """Direct coroutine call await get_portfolio() executes cleanly without arguments or TypeError."""
        res = asyncio.run(get_portfolio())
        self.assertIsInstance(res, dict)
        self.assertIn("summary", res)


if __name__ == "__main__":
    unittest.main()
