"""
agents/news_agent.py
---------------------
News & Macro Analysis Agent.

Uses Tavily to search for:
  • RBI / central bank announcements
  • Inflation data releases
  • Geopolitical events
  • Global market reactions

An LLM then evaluates chain reactions and assigns a macro risk penalty
(0 = no risk, 20 = extreme risk) that reduces the trade score.
"""

from __future__ import annotations
import json
import asyncio
from datetime import date
from typing import Optional, Tuple

from langchain_core.prompts import ChatPromptTemplate
from langchain_core.output_parsers import StrOutputParser

from config.settings import get_settings
from data.models import AgentState, TradeSignal
from services.llm_factory import get_llm
from utils.logger import get_logger, print_agent_start, print_tool_call, print_tool_response
from utils.signal_helpers import safe_signal
from langsmith import traceable

settings = get_settings()
logger = get_logger("news_agent", settings.log_file, settings.log_level)

MACRO_SYSTEM_PROMPT = """You are a senior macro analyst specializing in Indian equity markets.

Given the following recent news headlines and snippets, evaluate:
1. Whether any event creates systemic risk for Indian equities TODAY.
2. Chain reactions: e.g., Fed rate hike → USD strength → FII outflows from India → Nifty pressure.
3. Any RBI policy actions, inflation surprises, or geopolitical escalations.

Return ONLY a JSON object with these keys:
- risk_level: "NONE" | "LOW" | "MODERATE" | "HIGH" | "EXTREME"
- penalty: integer from 0 to 20 (how many points to deduct from trade score)
- summary: one-sentence plain English summary of the macro situation
- key_events: list of up to 3 most impactful events

Example:
{{"risk_level": "MODERATE", "penalty": 8, "summary": "Fed minutes hawkish; mild FII selling expected.", "key_events": ["FOMC minutes released", "WPI inflation above estimates"]}}
"""

MACRO_USER_TEMPLATE = """Today's date: {date}
Index: {index}

Recent news:
{news_text}

Provide your risk assessment as a JSON object only. No preamble."""


class NewsAnalysisAgent:

    def __init__(self) -> None:
        self._tavily = None
        self._llm = get_llm()
        self._chain = (
            ChatPromptTemplate.from_messages([
                ("system", MACRO_SYSTEM_PROMPT),
                ("human", MACRO_USER_TEMPLATE),
            ])
            | self._llm
            | StrOutputParser()
        )

    def _get_tavily(self):
        if self._tavily is None:
            try:
                from tavily import TavilyClient  # type: ignore
                self._tavily = TavilyClient(api_key=settings.tavily_api_key)
            except ImportError:
                logger.warning("tavily-python not installed; skipping news search")
        return self._tavily

    async def analyze(self, index: str = "NIFTY") -> tuple[float, str]:
        """
        Returns (macro_penalty: float, summary: str).
        penalty is subtracted from the trade score.
        """
        from datetime import date
        import json, asyncio

        tavily = self._get_tavily()
        if not tavily:
            return 0.0, "News analysis skipped (Tavily unavailable)"

        queries = [
            f"RBI monetary policy India {date.today().strftime('%B %Y')}",
            f"India inflation GDP data {date.today().year}",
            f"global market risk geopolitical today",
            f"FII DII flows Nifty {date.today().strftime('%d %B %Y')}",
        ]

        # Fetch news (sync inside thread to keep async-clean)
        @traceable(name="TavilySearchTool")
        def _search_all():
            results = []
            for q in queries:
                print_tool_call("NewsAgent", "Tavily Search", q)
                try:
                    r = tavily.search(q, max_results=3)
                    hits = r.get("results", [])
                    print_tool_response(f"{len(hits)} article(s) returned")
                    results.extend(hits)
                except Exception as exc:
                    logger.warning("Tavily search error", extra={"query": q, "error": str(exc)})
            return results

        results = await asyncio.to_thread(_search_all)

        if not results:
            return 0.0, "No macro news found"

        news_text = "\n".join(
            f"- {r.get('title', '')}: {r.get('content', '')[:200]}"
            for r in results[:12]
        )

        # LLM evaluation
        try:
            raw_output = await asyncio.to_thread(
                self._chain.invoke,
                {"date": str(date.today()), "index": index, "news_text": news_text},
            )
            clean = raw_output.strip().removeprefix("```json").removesuffix("```").strip()
            parsed = json.loads(clean)
            penalty = float(parsed.get("penalty", 0))
            summary = parsed.get("summary", "")
            risk_level = parsed.get("risk_level", "NONE")
            logger.info("Macro analysis complete", extra={
                "event":      "news_analysis",
                "risk_level": risk_level,
                "penalty":    penalty,
                "summary":    summary,
            })
            return penalty, summary
        except Exception as exc:
            logger.error("LLM macro analysis failed", extra={"error": str(exc)})
            return 0.0, "Macro analysis failed"


# ── LangGraph node ────────────────────────────────────────────────────────────

from langsmith import traceable

@traceable(name="NewsAgent")
async def news_analysis_node(state: AgentState) -> AgentState:
    """LangGraph async node: fetch macro news and assign risk penalty."""
    from utils.signal_helpers import safe_signal
    from langsmith.run_helpers import get_current_run_tree
    
    run = get_current_run_tree()
    if run:
        run.metadata.update({
            "symbol": safe_signal(state.signal, "symbol", "unknown"),
            "strategy": safe_signal(state.signal, "strategy_name", "unknown")
        })

    print_agent_start("NewsAgent")
    agent = NewsAnalysisAgent()
    index = safe_signal(state.signal, "index", safe_signal(state.signal, "symbol", "NIFTY")) if state.signal else "NIFTY"
    penalty, summary = await agent.analyze(index)
    state.macro_risk_penalty = penalty
    existing = state.macro_context or ""
    state.macro_context = existing + f"\nMacro: {summary}"
    return state
