"""
config/settings.py
------------------
Centralized configuration management using pydantic-settings.
All values are loaded from environment variables / .env file.
"""

from functools import lru_cache
from pydantic_settings import BaseSettings
from pydantic import Field


class Settings(BaseSettings):
    # ── LLM ──────────────────────────────────────────────────────────────
    llm_provider: str = Field("gemini", env="LLM_PROVIDER")
    llm_model: str = Field("gemini-1.5-pro", env="LLM_MODEL")
    gemini_api_key: str = Field("", env="GEMINI_API_KEY")
    groq_api_key: str = Field("", env="GROQ_API_KEY")
    ollama_base_url: str = Field("http://localhost:11434", env="OLLAMA_BASE_URL")

    # ── Redis ─────────────────────────────────────────────────────────────
    redis_host: str = Field("localhost", env="REDIS_HOST")
    redis_port: int = Field(6379, env="REDIS_PORT")
    redis_password: str = Field("", env="REDIS_PASSWORD")
    redis_db: int = Field(0, env="REDIS_DB")
    signal_channel: str = Field("signals.strategy.to_ai", env="SIGNAL_CHANNEL")

    # ── Dhan ─────────────────────────────────────────────────────────────
    dhan_client_id: str = Field("", env="DHAN_CLIENT_ID")
    dhan_access_token: str = Field("", env="DHAN_ACCESS_TOKEN")

    # ── Tavily ────────────────────────────────────────────────────────────
    tavily_api_key: str = Field("", env="TAVILY_API_KEY")

    # ── Google Sheets ─────────────────────────────────────────────────────
    google_sheets_credentials_file: str = Field("credentials.json", env="GOOGLE_SHEETS_CREDENTIALS_FILE")
    google_sheets_spreadsheet_id: str = Field("", env="GOOGLE_SHEETS_SPREADSHEET_ID")

    # ── Trade thresholds ─────────────────────────────────────────────────
    min_trade_score: int = Field(60, env="MIN_TRADE_SCORE")
    monitoring_interval_seconds: int = Field(30, env="MONITORING_INTERVAL_SECONDS")
    monitoring_exit_score_threshold: int = Field(35, env="MONITORING_EXIT_SCORE_THRESHOLD")
    max_concurrent_trades: int = Field(5, env="MAX_CONCURRENT_TRADES")

    # ── Logging ───────────────────────────────────────────────────────────
    log_level: str = Field("INFO", env="LOG_LEVEL")
    log_file: str = Field("logs/trading_agent.log", env="LOG_FILE")

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        extra = "ignore"


@lru_cache()
def get_settings() -> Settings:
    return Settings()
