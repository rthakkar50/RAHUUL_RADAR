import unittest
from datetime import datetime, timedelta

from strategy.uts.liquidity_engine import LiquiditySweepResult, LiquidityConfig
from strategy.uts.signal_engine import SignalResult
from strategy.uts.strategy_controller import StrategyController
from strategy.uts.structure_engine import StructureConfig, StructureResult
from strategy.uts.timeframe_manager import TimeframeAlignmentResult
from strategy.uts.trade_plan_engine import TradePlanResult
from strategy.uts.trend_engine import TrendConfig


STAMP = datetime(2026, 3, 4, 10, 15)


def alignment(status="READY", direction="BULLISH"):
    return TimeframeAlignmentResult(
        status=status,
        alignment=direction if status == "READY" else "INCOMPLETE",
        direction=direction if status == "READY" else "UNKNOWN",
        required_timeframes=("1h", "15m", "5m"),
        evaluations=(),
        missing_timeframes=(),
        reasons=("mtf fixture",),
    )


def liquidity():
    return LiquiditySweepResult(
        status="READY",
        direction="BULLISH",
        sweep_type="SELL_SIDE",
        reference_level=100.0,
        sweep_extreme=99.0,
        close=105.0,
        penetration=1.0,
        bars_used=25,
        last_bar_timestamp=STAMP,
        reasons=("liquidity fixture",),
    )


def structure(bias="BULLISH"):
    return StructureResult(
        status="READY",
        direction="UP" if bias == "BULLISH" else "DOWN",
        event="BOS_UP" if bias == "BULLISH" else "BOS_DOWN",
        market_bias=bias,
        swing_high=110.0,
        swing_low=100.0,
        swing_high_index=20,
        swing_low_index=18,
        break_level=110.0 if bias == "BULLISH" else 100.0,
        close=105.0,
        bars_used=25,
        last_bar_timestamp=STAMP,
        reasons=("structure fixture",),
    )


def signal(status="CANDIDATE", decision="BUY"):
    return SignalResult(
        status=status,
        decision=decision if status == "CANDIDATE" else status,
        direction="BULLISH" if decision == "BUY" else "BEARISH",
        symbol="TEST",
        entry_timeframe="5m",
        entry_price=105.0,
        signal_timestamp=STAMP,
        signal_id="UTS-TEST" if status == "CANDIDATE" else None,
        execution_eligible=False,
        risk_approved=False,
        trend_alignment="BULLISH" if decision == "BUY" else "BEARISH",
        liquidity_sweep="SELL_SIDE" if decision == "BUY" else "BUY_SIDE",
        structure_event="BOS_UP" if decision == "BUY" else "BOS_DOWN",
        reasons=("signal fixture",),
    )


def plan(status="READY", decision="BUY"):
    return TradePlanResult(
        status=status,
        decision=decision if status == "READY" else "NO_TRADE",
        symbol="TEST",
        entry_timeframe="5m",
        signal_id="UTS-TEST",
        entry=105.0,
        stop_loss=100.0,
        target_1=115.0,
        target_2=120.0,
        risk_per_unit=5.0,
        reward_per_unit=10.0,
        rr_ratio=2.0,
        risk_score=80,
        execution_eligible=False,
        risk_approved=False,
        reasons=("plan fixture",),
    )


class StubTimeframeManager:
    def __init__(self, result):
        self.result = result
        self.args = None

    def evaluate(self, data, **kwargs):
        self.args = (data, kwargs)
        return self.result


class StubLiquidityEngine:
    def __init__(self, result):
        self.result = result
        self.candles = None

    def evaluate(self, candles):
        self.candles = candles
        return self.result


class StubStructureEngine:
    def __init__(self, result):
        self.result = result
        self.candles = None
        self.market_bias = None

    def evaluate(self, candles, *, market_bias):
        self.candles = candles
        self.market_bias = market_bias
        return self.result


class StubSignalEngine:
    def __init__(self, result):
        self.result = result
        self.kwargs = None

    def evaluate(self, **kwargs):
        self.kwargs = kwargs
        return self.result


class StubTradePlanEngine:
    def __init__(self, result):
        self.result = result
        self.kwargs = None

    def evaluate(self, **kwargs):
        self.kwargs = kwargs
        return self.result


def input_candles():
    return {
        "1H": [{"close": 1}],
        "15M": [{"close": 2}],
        "5M": [{"close": 3}],
    }


class TestUTSStrategyController(unittest.TestCase):
    def make_stub_controller(
        self,
        *,
        mtf=None,
        liq=None,
        struct=None,
        candidate=None,
        trade_plan=None,
    ):
        self.mtf = StubTimeframeManager(mtf or alignment())
        self.liq = StubLiquidityEngine(liq or liquidity())
        self.struct = StubStructureEngine(struct or structure())
        self.signal = StubSignalEngine(candidate or signal())
        self.plan = StubTradePlanEngine(trade_plan or plan())
        return StrategyController(
            timeframe_manager=self.mtf,
            liquidity_engine=self.liq,
            structure_engine=self.struct,
            signal_engine=self.signal,
            trade_plan_engine=self.plan,
        )

    def test_candidate_flows_through_trade_plan(self):
        controller = self.make_stub_controller()
        result = controller.evaluate(
            symbol="test",
            timeframe_candles=input_candles(),
            required_timeframes=("1H", "15M", "5M"),
            entry_timeframe="5M",
        )
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.decision, "BUY")
        self.assertFalse(result.execution_eligible)
        self.assertFalse(result.risk_approved)
        self.assertEqual(result.symbol, "TEST")
        self.assertEqual(self.struct.market_bias, "BULLISH")
        self.assertEqual(self.liq.candles, input_candles()["5M"])
        self.assertEqual(self.signal.kwargs["entry_timeframe"], "5m")
        self.assertEqual(self.plan.kwargs["signal"].decision, "BUY")

    def test_bearish_alignment_is_passed_to_structure_engine(self):
        controller = self.make_stub_controller(
            mtf=alignment(direction="BEARISH"),
            struct=structure("BEARISH"),
            candidate=signal(decision="SELL"),
            trade_plan=plan(decision="SELL"),
        )
        result = controller.evaluate(
            symbol="TEST",
            timeframe_candles=input_candles(),
            required_timeframes=("1h", "15m", "5m"),
            entry_timeframe="5m",
        )
        self.assertEqual(self.struct.market_bias, "BEARISH")
        self.assertEqual(result.decision, "SELL")

    def test_incomplete_alignment_fails_closed(self):
        controller = self.make_stub_controller(
            mtf=alignment(status="INCOMPLETE"),
            candidate=signal(status="NO_TRADE"),
            trade_plan=plan(status="NO_TRADE"),
        )
        result = controller.evaluate(
            symbol="TEST",
            timeframe_candles=input_candles(),
            required_timeframes=("1h", "15m", "5m"),
            entry_timeframe="5m",
        )
        self.assertEqual(result.status, "INCOMPLETE")
        self.assertEqual(result.decision, "NO_TRADE")
        self.assertEqual(self.struct.market_bias, "NEUTRAL")

    def test_watch_signal_does_not_become_trade(self):
        controller = self.make_stub_controller(
            candidate=signal(status="WATCH"),
            trade_plan=plan(status="NO_TRADE"),
        )
        result = controller.evaluate(
            symbol="TEST",
            timeframe_candles=input_candles(),
            required_timeframes=("1h", "15m", "5m"),
            entry_timeframe="5m",
        )
        self.assertEqual(result.status, "READY")
        self.assertEqual(result.decision, "WATCH")

    def test_rejected_trade_plan_blocks_candidate(self):
        controller = self.make_stub_controller(
            trade_plan=plan(status="REJECTED"),
        )
        result = controller.evaluate(
            symbol="TEST",
            timeframe_candles=input_candles(),
            required_timeframes=("1h", "15m", "5m"),
            entry_timeframe="5m",
        )
        self.assertEqual(result.status, "REJECTED")
        self.assertEqual(result.decision, "NO_TRADE")

    def test_input_timeframe_names_are_normalized(self):
        controller = self.make_stub_controller()
        controller.evaluate(
            symbol="test",
            timeframe_candles=input_candles(),
            required_timeframes=("1H", "15M", "5M"),
            entry_timeframe="5M",
        )
        data, kwargs = self.mtf.args
        self.assertEqual(set(data), {"1h", "15m", "5m"})
        self.assertEqual(kwargs["required_timeframes"], ("1h", "15m", "5m"))

    def test_duplicate_timeframe_keys_are_rejected(self):
        controller = self.make_stub_controller()
        with self.assertRaises(ValueError):
            controller.evaluate(
                symbol="TEST",
                timeframe_candles={"5m": [], "5M": []},
                required_timeframes=("5m",),
                entry_timeframe="5m",
            )

    def test_entry_timeframe_must_be_required(self):
        controller = self.make_stub_controller()
        with self.assertRaises(ValueError):
            controller.evaluate(
                symbol="TEST",
                timeframe_candles=input_candles(),
                required_timeframes=("1h", "15m"),
                entry_timeframe="5m",
            )

    def test_non_mapping_data_is_rejected(self):
        controller = self.make_stub_controller()
        with self.assertRaises(TypeError):
            controller.evaluate(
                symbol="TEST",
                timeframe_candles=[],
                required_timeframes=("5m",),
                entry_timeframe="5m",
            )

    def test_empty_symbol_is_rejected(self):
        controller = self.make_stub_controller()
        with self.assertRaises(ValueError):
            controller.evaluate(
                symbol=" ",
                timeframe_candles=input_candles(),
                required_timeframes=("1h", "15m", "5m"),
                entry_timeframe="5m",
            )

    def test_real_engines_run_end_to_end_without_false_trade(self):
        controller = StrategyController(
            trend_config=TrendConfig(
                ema_fast_period=3,
                ema_mid_period=5,
                ema_slow_period=10,
                atr_period=5,
                adx_period=5,
            ),
            liquidity_config=LiquidityConfig(lookback=5),
            structure_config=StructureConfig(left_bars=2, right_bars=2, max_scan_bars=100),
        )

        def rising_candles(count=30):
            rows = []
            price = 100.0
            for index in range(count):
                close = price + 0.5
                rows.append({
                    "timestamp": STAMP - timedelta(minutes=5 * (count - index - 1)),
                    "open": price,
                    "high": close + 0.2,
                    "low": price - 0.2,
                    "close": close,
                    "volume": 1000 + index,
                })
                price = close
            return rows

        data = {
            "1h": rising_candles(),
            "15m": rising_candles(),
            "5m": rising_candles(),
        }
        result = controller.evaluate(
            symbol="TEST",
            timeframe_candles=data,
            required_timeframes=("1h", "15m", "5m"),
            entry_timeframe="5m",
        )
        self.assertEqual(result.timeframe_alignment.status, "READY")
        self.assertEqual(result.liquidity.status, "READY")
        self.assertEqual(result.structure.status, "READY")
        self.assertIn(result.decision, {"WATCH", "NO_TRADE"})
        self.assertFalse(result.execution_eligible)
        self.assertFalse(result.risk_approved)


if __name__ == "__main__":
    unittest.main()
