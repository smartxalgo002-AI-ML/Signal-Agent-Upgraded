# AI Stock Market Signal Approval & Trade Monitoring Agent

A production-grade AI supervisor for validating trading signals, scoring trade quality, approving/rejecting trades, and monitoring live positions — built with **LangGraph**, **LangChain**, **Redis Pub/Sub**, **Dhan API**, and **Tavily**.

---

## Architecture Overview

```
Redis Pub/Sub
     │  strategy:signal:paper:trade
     ▼
┌─────────────────────────────────────────────────────┐
│                  LangGraph Workflow                   │
│                                                       │
│  validate_signal → market_context → news_analysis    │
│       → score_trade → decide → [BUY | HOLD]          │
└─────────────────────────────────────────────────────┘
        │ BUY                        │ HOLD
        ▼                            ▼
  TradeMonitor                 FeedbackModule
  (async loop)                 (record hold)
        │
        ▼
  Google Sheets (trade log + learning metrics)
```

---

## Project Structure

```
trading_agent/
├── main.py                      # Entry point
├── requirements.txt
├── .env.example
│
├── config/
│   └── settings.py              # Pydantic settings (loaded from .env)
│
├── data/
│   └── models.py                # All Pydantic domain models
│
├── agents/
│   ├── signal_validator.py      # Rule-based signal validation
│   ├── market_context_agent.py  # Regime, HTF, gap, VWAP, VIX analysis
│   ├── news_agent.py            # Tavily + LLM macro analysis
│   ├── trade_scorer.py          # 11-factor weighted scoring engine (0-100)
│   ├── decision_agent.py        # LLM-powered BUY / HOLD decision
│   └── orchestrator.py          # LangGraph graph builder + signal router
│
├── connectors/
│   ├── redis_connector.py       # Async Redis Pub/Sub listener
│   ├── dhan_connector.py        # Dhan API wrapper (quotes, option chain)
│   └── sheets_connector.py      # Google Sheets writer
│
├── monitoring/
│   └── trade_monitor.py         # Async per-trade monitoring loop
│
├── risk/
│   └── risk_evaluator.py        # Pre-trade + live risk checks
│
├── learning/
│   └── feedback_module.py       # Self-learning: metrics + error patterns
│
├── services/
│   └── llm_factory.py           # LLM provider factory (Gemini/Groq/Ollama)
│
├── utils/
│   └── logger.py                # JSON structured logging
│
└── tests/
    └── test_signal_flow.py      # Integration tests (no external deps needed)
```

---

## Quick Start

### 1. Install dependencies

```bash
pip install -r requirements.txt
```

### 2. Configure environment

```bash
cp .env.example .env
# Edit .env with your API keys
```

### 3. Run tests (no external services needed)

```bash
python tests/test_signal_flow.py
```

### 4. Run the agent

```bash
python main.py
```

---

## Signal Input Format

Publish to Redis channel `strategy:signal:paper:trade`:

```json
{
  "signal_id": "uuid",
  "strategy_name": "ORB_Breakout_v2",
  "symbol": "NIFTY",
  "direction": "LONG",
  "entry_conditions": [
    {"indicator": "VWAP", "condition": "price_above", "value": 22430, "actual_value": 22445}
  ],
  "exit_conditions": [...],
  "option_legs": [{"symbol": "...", "option_type": "CE", "strike": 22500, "expiry": "2024-01-25"}],
  "option_chain": [...],
  "candles_5m": [...],
  "candles_15m": [...],
  "market_data": {"ltp": 22445, "vwap": 22430, "rsi": 62, ...},
  "risk_parameters": {"max_loss_pct": 2.0, "target_pct": 4.0}
}
```

---

## Trade Scoring Factors (Weighted, 0–100)

| Factor                  | Weight |
|-------------------------|--------|
| Market Regime           | 10     |
| HTF Alignment (15m)     | 10     |
| Gap Condition           | 8      |
| VWAP Alignment          | 12     |
| Breakout Volume         | 10     |
| Option Liquidity        | 8      |
| Option Chain Imbalance  | 12     |
| Support / Resistance    | 8      |
| Market Breadth          | 8      |
| Time Window Quality     | 7      |
| Gamma / Hedging Zone    | 7      |
| **Macro Risk Penalty**  | -0 to -20 |

**Thresholds:** 80-100 Excellent · 60-79 Good · 40-59 Weak · 0-39 Reject

---

## LLM Providers

Set `LLM_PROVIDER` in `.env`:

| Value   | Model Example           |
|---------|-------------------------|
| `gemini`| `gemini-1.5-pro`        |
| `groq`  | `llama3-70b-8192`       |
| `ollama`| `llama3` (local)        |

---

## Log Events

Every module emits structured JSON logs:

| Event                   | When                           |
|-------------------------|--------------------------------|
| `signal_received`       | Signal arrives from Redis      |
| `signal_validated`      | Validation complete            |
| `trade_score_calculated`| Scoring complete               |
| `trade_approved`        | BUY decision                   |
| `trade_rejected`        | HOLD decision                  |
| `trade_monitor_update`  | Each monitoring tick           |
| `risk_warning`          | Risk threshold breached        |
| `trade_exit`            | Trade closed                   |
| `learning_update`       | Metrics recalculated           |

---

## Extending the System

- **Add a new scoring factor**: Add field to `ScoreBreakdown`, implement `_score_xxx()` in `TradeScorer`, add to `WEIGHTS`.
- **Add a new agent node**: Create node function, add to `orchestrator.py` graph.
- **Add a new LLM provider**: Add case in `services/llm_factory.py`.
- **Custom exit logic**: Override `_monitor_loop` in `TradeMonitor`.
