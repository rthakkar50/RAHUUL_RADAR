import asyncio
from unittest.mock import patch
import pytest

import api.main as main_mod
from fastapi import HTTPException


class LegacySwingScannerService:
    """Simulates Production SwingScannerService without _resolve_swing_universe or universe/exchange kwargs."""

    def __init__(self):
        self.calls = []

    def execute_swing_scan(self, progress_callback=None, *, market_data_manager=None):
        self.calls.append(
            {"progress_callback": progress_callback, "market_data_manager": market_data_manager}
        )
        return {"qualified_results": [], "total_universe": 200}


class ModernSwingScannerService:
    """Simulates newer SwingScannerService with _resolve_swing_universe and universe/exchange kwargs."""

    def __init__(self):
        self.calls = []

    @classmethod
    def _resolve_swing_universe(cls, exchange: str, universe):
        if universe is None:
            return ("NIFTY 200", "NSE")
        aliases = {
            "NIFTY 200": ("NIFTY 200", "NSE"),
            "F&O": ("F&O Stocks", "NSE"),
            "NIFTY 50": ("Nifty 50", "NSE"),
            "BSE": ("BSE", "BSE"),
        }
        res = aliases.get(str(universe).strip().upper())
        if res is None:
            raise ValueError(f"Unsupported universe '{universe}'")
        return res

    def execute_swing_scan(
        self,
        progress_callback=None,
        *,
        market_data_manager=None,
        exchange: str = "NSE",
        universe=None,
    ):
        self.calls.append(
            {
                "progress_callback": progress_callback,
                "market_data_manager": market_data_manager,
                "exchange": exchange,
                "universe": universe,
            }
        )
        return {"qualified_results": [], "universe": universe, "exchange": exchange}


class TestSwingUniverseResolverCompatibility:
    def test_legacy_service_allows_default_nifty200_and_aliases(self):
        with patch("application.swing_scanner_service.SwingScannerService", LegacySwingScannerService):
            assert main_mod._resolve_swing_api_universe(None) == "NIFTY 200"
            assert main_mod._resolve_swing_api_universe("NIFTY 200") == "NIFTY 200"
            assert main_mod._resolve_swing_api_universe("nifty200") == "NIFTY 200"
            assert main_mod._resolve_swing_api_universe("NIFTY_200") == "NIFTY 200"

    def test_legacy_service_rejects_non_default_universe_with_400(self):
        with patch("application.swing_scanner_service.SwingScannerService", LegacySwingScannerService):
            for req in ("Nifty 50", "F&O Stocks", "BSE"):
                with pytest.raises(HTTPException) as exc:
                    main_mod._resolve_swing_api_universe(req)
                assert exc.value.status_code == 400
                assert "not supported" in exc.value.detail

    def test_legacy_service_rejects_invalid_universe_with_400(self):
        with patch("application.swing_scanner_service.SwingScannerService", LegacySwingScannerService):
            for bad in ("NIFTY 500", "UNKNOWN_INDEX", ""):
                with pytest.raises(HTTPException) as exc:
                    main_mod._resolve_swing_api_universe(bad)
                assert exc.value.status_code == 400

    def test_modern_service_delegates_to_resolve_swing_universe(self):
        with patch("application.swing_scanner_service.SwingScannerService", ModernSwingScannerService):
            assert main_mod._resolve_swing_api_universe(None) == "NIFTY 200"
            assert main_mod._resolve_swing_api_universe("F&O") == "F&O Stocks"
            assert main_mod._resolve_swing_api_universe("Nifty 50") == "Nifty 50"
            assert main_mod._resolve_swing_api_universe("BSE") == "BSE"
            with pytest.raises(HTTPException) as exc:
                main_mod._resolve_swing_api_universe("INVALID")
            assert exc.value.status_code == 400


class TestExecuteSwingScanSignatureCompatibility:
    def test_legacy_execute_swing_scan_omits_unsupported_kwargs_for_default_universe(self):
        svc = LegacySwingScannerService()
        cb = lambda *_: None
        mdm = object()

        res = main_mod._call_execute_swing_scan(
            svc,
            universe="NIFTY 200",
            exchange="NSE",
            progress_callback=cb,
            market_data_manager=mdm,
        )

        assert res["total_universe"] == 200
        assert len(svc.calls) == 1
        assert svc.calls[0]["progress_callback"] is cb
        assert svc.calls[0]["market_data_manager"] is mdm

    def test_legacy_execute_swing_scan_rejects_non_default_universe_or_exchange(self):
        svc = LegacySwingScannerService()
        with pytest.raises(ValueError):
            main_mod._call_execute_swing_scan(svc, universe="Nifty 50")
        with pytest.raises(ValueError):
            main_mod._call_execute_swing_scan(svc, exchange="BSE")
        assert svc.calls == []

    def test_modern_execute_swing_scan_receives_universe_and_exchange(self):
        svc = ModernSwingScannerService()
        res = main_mod._call_execute_swing_scan(
            svc,
            universe="Nifty 50",
            exchange="NSE",
        )
        assert res["universe"] == "Nifty 50"
        assert res["exchange"] == "NSE"
        assert len(svc.calls) == 1
        assert svc.calls[0]["universe"] == "Nifty 50"
        assert svc.calls[0]["exchange"] == "NSE"


class TestRunSwingScannerRouteWithLegacyService:
    def test_run_swing_scanner_default_succeeds_without_attribute_error(self):
        fake_entry = {
            "data": {
                "status": "COMPLETED",
                "total_universe": 200,
                "total_scanned": 200,
                "qualified_count": 0,
                "qualified_results": [],
            },
            "last_updated": 9999999999.0,
            "is_scanning": False,
        }
        with (
            patch("application.swing_scanner_service.SwingScannerService", LegacySwingScannerService),
            patch.object(main_mod, "_get_swing_cache_entry", return_value=fake_entry),
        ):
            res = asyncio.run(main_mod.run_swing_scanner(debug=False, universe=None))
        assert isinstance(res, dict)
        assert res.get("status") in ("COMPLETED", "OK")

    def test_run_swing_scanner_non_default_returns_400_on_legacy_service(self):
        with patch("application.swing_scanner_service.SwingScannerService", LegacySwingScannerService):
            with pytest.raises(HTTPException) as exc:
                asyncio.run(main_mod.run_swing_scanner(debug=False, universe="Nifty 50"))
            assert exc.value.status_code == 400
