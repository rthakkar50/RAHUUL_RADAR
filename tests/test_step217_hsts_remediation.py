import unittest
from starlette.requests import Request
from starlette.responses import Response
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
from api.main import add_security_headers


class TestHstsSecurityRemediation(unittest.IsolatedAsyncioTestCase):
    """
    STEP 217: Dedicated HSTS transport security remediation tests.
    Verifies that Strict-Transport-Security is strictly suppressed on unencrypted
    HTTP responses and emitted on HTTPS responses per RFC 6797 Section 7.2.
    """

    async def _dummy_call_next(self, request: Request):
        return Response("OK", status_code=200)

    # -----------------------------------------------------------------
    # Scenario 1: Direct HTTP Request
    # -----------------------------------------------------------------
    async def test_direct_plain_http_omits_hsts(self):
        """1. Direct plain HTTP request: HSTS absent; all 3 other security headers present."""
        scope = {
            "type": "http",
            "scheme": "http",
            "server": ("127.0.0.1", 8000),
            "method": "GET",
            "path": "/health",
            "headers": [(b"host", b"localhost:8000")],
        }
        req = Request(scope)
        response = await add_security_headers(req, self._dummy_call_next)

        self.assertNotIn("strict-transport-security", response.headers)
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(response.headers["x-frame-options"], "DENY")
        self.assertEqual(response.headers["x-xss-protection"], "1; mode=block")

    # -----------------------------------------------------------------
    # Scenario 2: Direct HTTPS Request
    # -----------------------------------------------------------------
    async def test_direct_https_emits_hsts(self):
        """2. Direct HTTPS request: HSTS present with expected value; other headers present."""
        scope = {
            "type": "http",
            "scheme": "https",
            "server": ("127.0.0.1", 443),
            "method": "GET",
            "path": "/health",
            "headers": [(b"host", b"api.rahuulradar.com")],
        }
        req = Request(scope)
        response = await add_security_headers(req, self._dummy_call_next)

        self.assertIn("strict-transport-security", response.headers)
        self.assertEqual(
            response.headers["strict-transport-security"],
            "max-age=31536000; includeSubDomains"
        )
        self.assertEqual(response.headers["x-content-type-options"], "nosniff")
        self.assertEqual(response.headers["x-frame-options"], "DENY")
        self.assertEqual(response.headers["x-xss-protection"], "1; mode=block")

    # -----------------------------------------------------------------
    # Helper for ProxyHeadersMiddleware Integration Scenarios (3, 4, 5)
    # -----------------------------------------------------------------
    async def _run_through_proxy_headers_middleware(
        self, client_ip: str, headers: list, trusted_hosts: list
    ):
        """
        Executes an ASGI request through Uvicorn's ProxyHeadersMiddleware,
        captures the inner_scope delivered to the application, invokes the
        FastAPI add_security_headers middleware, and captures outbound response headers.
        """
        initial_scope = {
            "type": "http",
            "scheme": "http",
            "server": ("127.0.0.1", 8000),
            "client": (client_ip, 50000),
            "method": "GET",
            "path": "/health",
            "headers": headers,
        }

        captured_inner_scope = {}
        captured_response = {}

        async def inner_app(inner_scope, receive, send):
            # Capture the actual inner_scope processed and passed by ProxyHeadersMiddleware
            nonlocal captured_inner_scope
            captured_inner_scope.update(inner_scope)

            # Invoke FastAPI add_security_headers middleware
            req = Request(inner_scope, receive)
            resp = await add_security_headers(req, self._dummy_call_next)
            await resp(inner_scope, receive, send)

        async def fake_receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def fake_send(message):
            if message["type"] == "http.response.start":
                captured_response["status"] = message["status"]
                captured_response["headers"] = {
                    k.decode("latin-1").lower(): v.decode("latin-1")
                    for k, v in message["headers"]
                }

        proxy_app = ProxyHeadersMiddleware(inner_app, trusted_hosts=trusted_hosts)
        await proxy_app(initial_scope, fake_receive, fake_send)

        return captured_inner_scope, captured_response.get("headers", {})

    # -----------------------------------------------------------------
    # Scenario 3: Trusted Proxy Forwarding HTTPS
    # -----------------------------------------------------------------
    async def test_scenario_a_trusted_proxy_forwarding_https(self):
        """3. Trusted proxy (127.0.0.1) forwarding HTTPS -> inner scheme=https, HSTS present."""
        inner_scope, headers = await self._run_through_proxy_headers_middleware(
            client_ip="127.0.0.1",
            headers=[
                (b"host", b"api.rahuulradar.com"),
                (b"x-forwarded-proto", b"https"),
            ],
            trusted_hosts=["127.0.0.1"],
        )

        self.assertEqual(inner_scope.get("scheme"), "https")
        self.assertIn("strict-transport-security", headers)
        self.assertEqual(
            headers["strict-transport-security"],
            "max-age=31536000; includeSubDomains",
        )
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(headers.get("x-frame-options"), "DENY")
        self.assertEqual(headers.get("x-xss-protection"), "1; mode=block")

    # -----------------------------------------------------------------
    # Scenario 4: Trusted Proxy Forwarding HTTP
    # -----------------------------------------------------------------
    async def test_scenario_b_trusted_proxy_forwarding_http(self):
        """4. Trusted proxy (127.0.0.1) forwarding HTTP -> inner scheme=http, HSTS absent."""
        inner_scope, headers = await self._run_through_proxy_headers_middleware(
            client_ip="127.0.0.1",
            headers=[
                (b"host", b"api.rahuulradar.com"),
                (b"x-forwarded-proto", b"http"),
            ],
            trusted_hosts=["127.0.0.1"],
        )

        self.assertEqual(inner_scope.get("scheme"), "http")
        self.assertNotIn("strict-transport-security", headers)
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(headers.get("x-frame-options"), "DENY")
        self.assertEqual(headers.get("x-xss-protection"), "1; mode=block")

    # -----------------------------------------------------------------
    # Scenario 5: Untrusted External Client Spoofing HTTPS
    # -----------------------------------------------------------------
    async def test_scenario_c_untrusted_client_spoofed_https(self):
        """5. Untrusted client (203.0.113.195) sending X-Forwarded-Proto: https -> inner scheme=http, HSTS absent."""
        inner_scope, headers = await self._run_through_proxy_headers_middleware(
            client_ip="203.0.113.195",
            headers=[
                (b"host", b"80.225.242.87:8000"),
                (b"x-forwarded-proto", b"https"),
            ],
            trusted_hosts=["127.0.0.1"],
        )

        self.assertEqual(inner_scope.get("scheme"), "http")
        self.assertNotIn("strict-transport-security", headers)
        self.assertEqual(headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(headers.get("x-frame-options"), "DENY")
        self.assertEqual(headers.get("x-xss-protection"), "1; mode=block")


if __name__ == "__main__":
    unittest.main()
