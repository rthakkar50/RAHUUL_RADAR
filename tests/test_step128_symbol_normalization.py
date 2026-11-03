"""
Regression and Verification Test Suite for STEP 128:
Canonical Symbol Normalization and Deduplication in SignalOrchestrator.

Verifies:
1. Uppercase and lowercase symbol keys ('Symbol' vs 'symbol') are handled seamlessly.
2. Case differences and leading/trailing whitespace are normalized and deduplicated.
3. Bare equity symbols (e.g. RELIANCE) and explicit NSE suffixes (e.g. RELIANCE.NS)
   alias to the same canonical instrument for deduplication.
4. Symbols from distinct exchanges (e.g. RELIANCE.NS vs RELIANCE.BO) remain distinct.
5. ConflictResolver reliably selects a single winning signal per canonical instrument.
6. The winning signal is assigned to exactly one source engine ('swing' or 'intraday').
7. Original display fields and response shapes remain fully compatible with existing schemas.
"""

import unittest
from core.signal_orchestrator import SignalOrchestrator, ConflictResolver


class TestStep128SymbolNormalization(unittest.TestCase):

    def setUp(self):
        self.orchestrator = SignalOrchestrator()

    def test_01_canonical_symbol_key_rules(self):
        """
        Verify that canonical_symbol_key correctly extracts, normalizes,
        and aliased symbols per repository conventions.
        """
        canon = SignalOrchestrator.canonical_symbol_key

        # Bare symbols alias to .NS
        self.assertEqual(canon("RELIANCE"), "RELIANCE.NS")
        self.assertEqual(canon("reliance"), "RELIANCE.NS")
        self.assertEqual(canon("  reliance  "), "RELIANCE.NS")
        self.assertEqual(canon("TCS"), "TCS.NS")

        # Explicit .NS suffix preserved
        self.assertEqual(canon("RELIANCE.NS"), "RELIANCE.NS")
        self.assertEqual(canon("reliance.ns"), "RELIANCE.NS")
        self.assertEqual(canon("  reliance.ns  "), "RELIANCE.NS")

        # Distinct exchange suffixes (.BO for BSE, etc.) preserved
        self.assertEqual(canon("RELIANCE.BO"), "RELIANCE.BO")
        self.assertEqual(canon("reliance.bo"), "RELIANCE.BO")
        self.assertEqual(canon("  tcs.bo  "), "TCS.BO")
        self.assertEqual(canon("VODAFONE.L"), "VODAFONE.L")

        # Indices starting with ^ preserved
        self.assertEqual(canon("^NSEI"), "^NSEI")
        self.assertEqual(canon(" ^nsei "), "^NSEI")
        self.assertEqual(canon("^BSESN"), "^BSESN")

        # Empty / None handling
        self.assertEqual(canon(""), "")
        self.assertEqual(canon("   "), "")
        self.assertEqual(canon(None), "")

    def test_02_symbol_key_casing_handling(self):
        """
        Verify that both uppercase 'Symbol' and lowercase 'symbol' dictionary keys
        are recognized and processed without dropping signals.
        """
        engine_outputs = {
            "swing": [
                {"symbol": "infy.ns", "Signal": "BUY", "Confidence": 80.0, "Score": 80.0}
            ],
            "intraday": [
                {"Symbol": "INFY.NS", "signal": "BUY", "Confidence": 70.0, "Score": 70.0}
            ]
        }

        merged = self.orchestrator.merge_and_resolve(engine_outputs)
        self.assertEqual(len(merged), 1)

        winner = merged[0]
        # Both key casings must be available on the output record
        self.assertEqual(winner.get("Symbol"), "INFY.NS")
        self.assertEqual(winner.get("symbol"), "INFY.NS")
        self.assertEqual(winner.get("source_engine"), "swing")

    def test_03_case_and_whitespace_deduplication(self):
        """
        Verify that equivalent symbols differing only by casing and whitespace
        collapse into a single canonical entry during conflict resolution.
        """
        engine_outputs = {
            "swing": [
                {"Symbol": "  tata motors.ns  ", "Signal": "BUY", "Confidence": 75.0, "Score": 75.0}
            ],
            "intraday": [
                {"Symbol": "TATA MOTORS.NS", "Signal": "SELL", "Confidence": 90.0, "Score": 85.0}
            ]
        }

        merged = self.orchestrator.merge_and_resolve(engine_outputs)
        self.assertEqual(len(merged), 1)

        winner = merged[0]
        # Intraday should win due to higher confidence (90.0 > 75.0)
        self.assertEqual(winner["source_engine"], "intraday")
        self.assertIn("SELL", winner["Signal"])
        self.assertEqual(winner["Symbol"], "TATA MOTORS.NS")

    def test_04_bare_symbol_and_ns_suffix_alias_deduplication(self):
        """
        Verify that bare symbols (RELIANCE) and explicit NSE tickers (RELIANCE.NS)
        resolve to the same instrument without generating duplicate records.
        """
        engine_outputs = {
            "swing": [
                {"Symbol": "RELIANCE.NS", "Signal": "BUY", "Confidence": 92.0, "Score": 88.0}
            ],
            "intraday": [
                {"Symbol": "RELIANCE", "Signal": "SELL", "Confidence": 75.0, "Score": 72.0}
            ]
        }

        merged = self.orchestrator.merge_and_resolve(engine_outputs)
        self.assertEqual(len(merged), 1)

        winner = merged[0]
        # Swing wins on confidence (92.0 > 75.0)
        self.assertEqual(winner["source_engine"], "swing")
        self.assertEqual(winner["Symbol"], "RELIANCE.NS")

    def test_05_distinct_exchange_suffixes_remain_distinct(self):
        """
        Verify that instruments from different exchanges (NSE vs BSE)
        are kept distinct and do not collide during deduplication.
        """
        engine_outputs = {
            "swing": [
                {"Symbol": "RELIANCE.NS", "Signal": "BUY", "Confidence": 85.0, "Score": 80.0},
                {"Symbol": "RELIANCE.BO", "Signal": "BUY", "Confidence": 82.0, "Score": 78.0}
            ]
        }

        merged = self.orchestrator.merge_and_resolve(engine_outputs)
        # Both must survive because .NS and .BO represent different exchange instruments
        self.assertEqual(len(merged), 2)
        symbols = {s["Symbol"] for s in merged}
        self.assertEqual(symbols, {"RELIANCE.NS", "RELIANCE.BO"})

    def test_06_swing_intraday_conflict_single_engine_ownership(self):
        """
        Verify that when a symbol conflicts between Swing and Intraday,
        exactly one engine owns the resolved signal and the loser is eliminated.
        """
        engine_outputs = {
            "swing": [
                {"Symbol": "HDFCBANK.NS", "Signal": "BUY", "Confidence": 80.0, "Score": 80.0},
                {"Symbol": "SBIN.NS", "Signal": "BUY", "Confidence": 95.0, "Score": 90.0}
            ],
            "intraday": [
                {"Symbol": "HDFCBANK", "Signal": "SELL", "Confidence": 90.0, "Score": 85.0},
                {"Symbol": "SBIN.NS", "Signal": "SELL", "Confidence": 70.0, "Score": 70.0}
            ]
        }

        merged = self.orchestrator.merge_and_resolve(engine_outputs)
        self.assertEqual(len(merged), 2)

        final_swing = [s for s in merged if s.get("source_engine") == "swing"]
        final_intra = [s for s in merged if s.get("source_engine") == "intraday"]

        # HDFCBANK won by Intraday (conf 90 vs 80)
        # SBIN won by Swing (conf 95 vs 70)
        self.assertEqual(len(final_swing), 1)
        self.assertEqual(final_swing[0]["Symbol"], "SBIN.NS")

        self.assertEqual(len(final_intra), 1)
        self.assertEqual(final_intra[0]["Symbol"], "HDFCBANK")

        # Zero symbol overlap across engines
        swing_syms = {s["Symbol"] for s in final_swing}
        intra_syms = {s["Symbol"] for s in final_intra}
        self.assertEqual(len(swing_syms.intersection(intra_syms)), 0)

    def test_07_response_shape_compatibility(self):
        """
        Verify that all expected domain fields, scores, and explainability strings
        are properly formatted on the resolved winners.
        """
        engine_outputs = {
            "swing": [
                {
                    "symbol": "wipro",
                    "signal": "buy",
                    "Confidence": 86.0,
                    "Score": 82.0,
                    "Trend": "Bullish",
                    "Risk Reward": "1:2.0"
                }
            ]
        }

        merged = self.orchestrator.merge_and_resolve(engine_outputs)
        self.assertEqual(len(merged), 1)

        item = merged[0]
        self.assertEqual(item["Symbol"], "WIPRO")
        self.assertEqual(item["symbol"], "WIPRO")
        self.assertIn(item["Signal"], ["BUY", "STRONG_BUY", "INSTITUTIONAL_BUY"])
        self.assertEqual(item["signal"], item["Signal"])
        self.assertIn("entry_decision", item)
        self.assertIn("Entry Decision", item)
        self.assertIn("Composite Score", item)
        self.assertIn("Score", item)
        self.assertIn("Pattern", item)
        self.assertEqual(item["source_engine"], "swing")


if __name__ == "__main__":
    unittest.main()
