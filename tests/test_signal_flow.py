"""
tests/test_signal_flow.py
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import datetime
from data.models import (
    TradeSignal, MarketData, RiskParameters, CandleData,
    OptionLeg, OptionType, EntryCondition, ExitCondition,
    OptionChainLevel, Decision
)
from agents.signal_validator import SignalValidator
from agents.market_context_agent import MarketContextAnalyzer
from agents.trade_scorer import TradeScorer


def make_mock_signal() -> TradeSignal:
    candles_5m = [
        CandleData(timestamp=datetime(2024, 1, 15, 9, 15+i), open=22400+i*10,
                   high=22450+i*10, low=22380+i*10, close=22430+i*10,
                   volume=500_000+i*10_000, timeframe="5m")
        for i in range(25)
    ]
    candles_15m = [
        CandleData(timestamp=datetime(2024, 1, 15, 9+i, 0), open=22350+i*20,
                   high=22400+i*20, low=22330+i*20, close=22380+i*20,
                   volume=1_500_000, timeframe="15m")
        for i in range(6)
    ]
    option_chain = [
        OptionChainLevel(strike=22400+i*50, call_oi=500_000-i*20_000,
                         put_oi=300_000+i*15_000, call_volume=50_000, put_volume=40_000)
        for i in range(10)
    ]
    return TradeSignal(
        signal_id="TEST-001", strategy_name="ORB_Breakout_v2",
        symbol="NIFTY", index="NIFTY", direction="LONG", timeframe="5m",
        entry_conditions=[
            EntryCondition(indicator="VWAP", condition="price_above", value=22430, actual_value=22445),
            EntryCondition(indicator="RSI",  condition="gt",          value=55,    actual_value=62),
        ],
        exit_conditions=[
            ExitCondition(indicator="SL",     condition="price_below", value=22380),
            ExitCondition(indicator="TARGET", condition="price_above", value=22600),
        ],
        option_legs=[OptionLeg(
            symbol="NIFTY24JAN22500CE", option_type=OptionType.CALL,
            strike=22500, expiry="2024-01-25", lot_size=50,
            entry_premium=120.0, current_premium=135.0,
            delta=0.45, gamma=0.03, theta=-5.2, iv=12.5,
            oi=800_000, volume=120_000,
        )],
        option_chain=option_chain, candles_5m=candles_5m, candles_15m=candles_15m,
        market_data=MarketData(
            symbol="NIFTY", ltp=22445.0, open=22380.0, high=22480.0, low=22360.0, close=22420.0,
            vwap=22430.0, rsi=62.0, volume=2_500_000, avg_volume=1_800_000,
            market_breadth=1.8, india_vix=14.5, nifty_pcr=1.1,
        ),
        risk_parameters=RiskParameters(
            max_loss_pct=2.0, target_pct=4.0, stop_loss_price=22380.0,
            target_price=22600.0, max_holding_minutes=120,
        ),
    )


def test_signal_validation():
    print("\n── Test: Signal Validation ──")
    signal = make_mock_signal()
    is_valid, reason = SignalValidator().validate(signal)
    assert is_valid, f"Expected valid signal, got: {reason}"
    print(f"  PASS  valid={is_valid}  reason={reason}")


def test_market_context():
    print("\n── Test: Market Context ──")
    signal = make_mock_signal()
    ctx = MarketContextAnalyzer().analyze(signal)
    assert "regime" in ctx
    assert ctx["vwap_position"] in ("ABOVE", "AT", "BELOW")
    print(f"  PASS  context={ctx}")


def test_trade_scorer():
    print("\n── Test: Trade Scorer ──")
    signal = make_mock_signal()
    ctx = MarketContextAnalyzer().analyze(signal)
    result = TradeScorer().score(signal, ctx, macro_penalty=0.0)
    assert 0 <= result.total_score <= 100
    assert result.grade in ("EXCELLENT", "GOOD", "WEAK", "REJECT")
    print(f"  PASS  score={result.total_score}  grade={result.grade}  rec={result.recommendation}")


def test_low_score_rejection():
    print("\n── Test: Low-Score Trade Rejected ──")
    signal = make_mock_signal()
    # Degrade signal quality significantly
    signal.market_data.ltp        = 21000.0   # far below VWAP
    signal.market_data.vwap       = 22430.0
    signal.market_data.rsi        = 78.0
    signal.market_data.volume     = 100_000
    signal.market_data.avg_volume = 2_000_000
    signal.market_data.india_vix  = 24.0
    for leg in signal.option_legs:
        leg.oi = 500
        leg.volume = 50
        leg.gamma = 0.25
    ctx = MarketContextAnalyzer().analyze(signal)
    result = TradeScorer().score(signal, ctx, macro_penalty=15.0)
    print(f"  score={result.total_score}  grade={result.grade}  rec={result.recommendation}")
    assert result.total_score < 60, f"Expected score < 60, got {result.total_score}"
    assert result.recommendation == Decision.HOLD, f"Expected HOLD, got {result.recommendation}"
    print("  PASS")


if __name__ == "__main__":
    test_signal_validation()
    test_market_context()
    test_trade_scorer()
    test_low_score_rejection()
    print("\n✅  All unit tests passed")
