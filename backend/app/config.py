from functools import lru_cache
import os
from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Proveedor LLM principal (cerebras | gemini)
    # Google Search Grounding siempre usa Gemini; Cerebras acelera afinamiento, síntesis, evaluación y resumen.
    llm_provider: str = "cerebras"

    # Cerebras Cloud SDK
    cerebras_api_key: str = ""
    cerebras_model: str = "qwen-3.8-27b"

    # Gemini (búsqueda con Google Search Grounding + proveedor alternativo/fallback)
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.1-flash-lite"

    # Supabase (Secret / Private Key - SOLO Backend)
    supabase_url: str = ""
    supabase_secret_key: str = ""
    tariff_publish_token: SecretStr = SecretStr("")

    # LlamaParse se habilita únicamente para solicitudes que eligen ese proveedor.
    llama_cloud_api_key: SecretStr = SecretStr("")

    # Redis (Long-term memory + summary)
    redis_url: str = "redis://localhost:6379/0"
    redis_ttl_seconds: int = 60 * 60 * 24 * 7  # 7 días
    redis_recent_window: int = 8

    # LangSmith Tracing & Feedback
    langsmith_tracing: bool = True
    langsmith_endpoint: str = "https://api.smith.langchain.com"
    langsmith_api_key: str = ""
    langsmith_project: str = ""
    langsmith_agent_id: str = "supabase-banks"
    langsmith_agent_environment: str = "local"

    # Scraping & Graph settings
    scrape_cache_hours: int = 6
    max_urls_to_scrape: int = 10
    scrape_concurrency: int = 4
    scrape_timeout_seconds: int = 25
    max_markdown_chars_per_page: int = 8000
    max_graph_retries: int = 1

    # CORS
    cors_origins: str = "http://localhost:3000"

    @property
    def active_llm_provider(self) -> str:
        provider = (self.llm_provider or "gemini").strip().lower()
        if provider == "cerebras" and self.cerebras_api_key.strip():
            return "cerebras"
        return "gemini"

    @property
    def active_llm_model(self) -> str:
        if self.active_llm_provider == "cerebras":
            return self.cerebras_model
        return self.gemini_model

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    def configure_langsmith_env(self) -> None:
        """Expone las variables estándar que lee el SDK de LangSmith/LangGraph."""
        if self.langsmith_tracing and self.langsmith_api_key:
            os.environ["LANGSMITH_TRACING"] = "true"
            os.environ["LANGSMITH_ENDPOINT"] = self.langsmith_endpoint
            os.environ["LANGSMITH_API_KEY"] = self.langsmith_api_key
            # LangSmith SDK prohíbe definir LANGSMITH_PROJECT y LANGSMITH_AGENT_* a la vez
            if self.langsmith_project.strip():
                os.environ["LANGSMITH_PROJECT"] = self.langsmith_project.strip()
                os.environ.pop("LANGSMITH_AGENT_ID", None)
                os.environ.pop("LANGSMITH_AGENT_ENVIRONMENT", None)
            else:
                os.environ.pop("LANGSMITH_PROJECT", None)
                os.environ["LANGSMITH_AGENT_ID"] = self.langsmith_agent_id
                os.environ["LANGSMITH_AGENT_ENVIRONMENT"] = self.langsmith_agent_environment
        else:
            os.environ["LANGSMITH_TRACING"] = "false"


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.configure_langsmith_env()
    return settings
