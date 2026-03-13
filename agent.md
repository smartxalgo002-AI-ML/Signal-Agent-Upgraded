# AI Trading Agent System Documentation

This document provides a detailed technical analysis of the AI Trading Agent architecture, data flow, and internal logic.

## Data Flow Diagram

The system follows a linear pipeline orchestrated by LangGraph. Each step enriches the state with new data or analysis.

```mermaid
graph LR
    Redis[Redis Signal] --> Validator[SignalValidator]
    Validator --> Context[MarketContextAgent]
    Context --> News[NewsAgent]
    News --> Scorer[TradeScorer]
    Scorer --> Decision[DecisionAgent]
    Decision --> Action{BUY/HOLD}
```

---

## ── Agent Documentation ──

### SignalValidator
*   **Purpose**: Initial gatekeeper that performs deterministic validation of the signal object.
*   **Input Data**: `TradeSignal` (Pydantic model containing symbol, index, direction, strategy).
*   **Data Sources**: Redis message queue.
*   **Calculations / Logic**:
    *   **Field Validation**: Ensures mandatory fields (price, strike, symbol) are present.
    *   **RSI Filter**: Checks if RSI is in extreme zones (LONG disallowed if RSI > 80, SHORT if RSI < 20).
    *   **Stoploss Logic**: Validates that SL and Target prices are provided and consistent with the trade direction.
*   **Output**: Updated `AgentState` with `validation_passed`.
*   **Next Agent**: MarketContextAgent.

### MarketContextAgent
*   **Purpose**: Enriches signals with real-time technical and sentiment context.
*   **Input Data**: `AgentState` with `TradeSignal`.
*   **Data Sources**: Dhan API (`get_quote`, `get_intraday_candles`, `get_option_chain_for_pcr`).
*   **Calculations / Logic**:
    *   **Gap Calculation**: `(Open - PrevClose) / PrevClose * 100`.
    *   **Regime Detection**: Calculates price slope and Volatility (CV) from 15m candles to classify regime (BULLISH/BEARISH/SIDEWAYS).
    *   **VWAP Alignment**: Checks if price is above or below the 1m VWAP.
    *   **PCR Calculation**: Derived from the nearest index option chain.
*   **Output**: `macro_context` string and enriched `MarketData` object.
*   **Next Agent**: NewsAgent.

### NewsAgent
*   **Purpose**: Analyzes global news to assess macro-economic risk.
*   **Input Data**: Symbol, Index, and current date.
*   **Data Sources**: Tavily Search API.
*   **Calculations / Logic**:
    *   **Prompting**: Asks LLM to evaluate RBI policy, inflation data, and FII/DII flows.
    *   **Scoring**: The LLM assigns a `macro_risk_penalty` (0-20) based on news severity.
*   **Output**: `macro_risk_penalty` (float).
*   **Next Agent**: TradeScorer.

### TradeScorer
*   **Purpose**: Central engine for calculating the quantitative trade confidence score.
*   **Input Data**: Signal, MarketContext, and News risk.
*   **Calculations / Logic**: Uses a weighted sum of 11 factors:
    1.  **Market Regime (10%)**: Boosts score for trend alignment.
    2.  **VWAP (12%)**: High priority for intraday trend.
    3.  **Option Imbalance (12%)**: High priority for smart money flow via Option Chain.
    4.  **Others**: HTF alignment, Gap, Volume, Liquidity, Support/Resistance, Breadth, Time Window, Gamma.
    *   **Final Formula**: `Score = max(0, WeightedSum - NewsPenalty)`.
*   **Output**: `TradeScore` object with total score and breakdown.
*   **Next Agent**: DecisionAgent.

### DecisionAgent
*   **Purpose**: Final supervisory review of the high-score signals.
*   **Input Data**: Full `AgentState` including scores and macro context.
*   **Calculations / Logic**: 
    *   Applies a hard threshold (`MIN_TRADE_SCORE`).
    *   Uses LLM to perform a "sanity check" (e.g., verifying if the trade is being taken directly into a massive resistance wall).
*   **Output**: `TradeDecision` (BUY/HOLD) with reasoning.

---

## ── Specialized Sections ──

### OHLCV Data Usage
*   **Source**: Fetched from Dhan API `get_intraday_candles`.
*   **Timeframes**: 15-minute (Primary), 1-minute (Real-time).
*   **Calculations**:
    *   **Regime**: `Slope` calculation over last 20 candles.
    *   **Indicators**: Derived ATR for volatility scaling and RSI for exhaustion checks.
    *   **Indicators derived**: VWAP, ATR, MA10.

### Option Data Analysis
*   **Calculation**:
    *   **PCR (Put-Call Ratio)**: `Total Put OI / Total Call OI`. Calculated by `MarketContextAgent`.
    *   **Liquidity Score**: Checks contract Volume vs OI to ensure easy entry/exit.
    *   **Concentration**: Identifies "OI Walls" (max OI strikes) to determine Support/Resistance levels.
    *   **Gamma**: Monitors near-expiry volatility risk.

### News Processing
*   **Fetching**: Currently utilizes the **Tavily Search** engine.
*   **Prompting**: A specialized Macro Analyst prompt evaluates systemic risk (Fed policy, RBI action, etc.).
*   **Systemic Risk**: Converts qualitative news into a quantitative `macro_risk_penalty` that directly subtracts from the trade score.

### Trade Scoring Logic
The score is a composite of technical, derivative, and sentimental data:
- **Technical**: Regime, VWAP, HTF Alignment, Gap, Volume, S/R.
- **Derivative**: Option Imbalance, Liquidity, Gamma Hedging.
- **Sentimental/Broad**: Market Breadth, Time Window, Macro News.

### Final Decision Logic
A trade is only executed if:
1.  **Validation Passes**: No data errors or extreme RSI.
2.  **Score Threshold Met**: Total Score >= `MIN_TRADE_SCORE` (default: 60).
3.  **LLM Approval**: DecisionAgent finds no critical contradictions in the macro/technicals.

---

## Support Services
- **Dhan Connector**: Handles all raw API communication and segment mapping.
- **Orchestrator**: Manages the LangGraph state and conditional routing.
- **LLM Factory**: Provides model instances (Gemini-1.5-Flash by default).
