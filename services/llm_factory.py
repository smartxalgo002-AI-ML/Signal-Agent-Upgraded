"""
services/llm_factory.py
------------------------
Factory that returns the correct LangChain LLM based on settings.
Supports Gemini, Groq, and Ollama.
"""

from __future__ import annotations
from functools import lru_cache
from langchain_core.language_models import BaseChatModel

from config.settings import get_settings
from utils.logger import get_logger

settings = get_settings()
logger = get_logger("llm_factory", settings.log_file, settings.log_level)


@lru_cache()
def get_llm() -> BaseChatModel:
    """
    Return a cached LangChain chat model instance based on LLM_PROVIDER env var.
    """
    provider = settings.llm_provider.lower()
    logger.info("Initializing LLM", extra={"provider": provider, "model": settings.llm_model})

    if provider == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI
        return ChatGoogleGenerativeAI(
            model=settings.llm_model,
            google_api_key=settings.gemini_api_key,
            temperature=0.1,
            convert_system_message_to_human=True,
        )

    elif provider == "groq":
        from langchain_groq import ChatGroq
        return ChatGroq(
            model=settings.llm_model,
            groq_api_key=settings.groq_api_key,
            temperature=0.1,
        )

    elif provider == "ollama":
        from langchain_ollama import ChatOllama
        return ChatOllama(
            model=settings.llm_model,
            base_url=settings.ollama_base_url,
            temperature=0.1,
        )

    else:
        raise ValueError(f"Unsupported LLM_PROVIDER: {provider}. Choose gemini | groq | ollama")
