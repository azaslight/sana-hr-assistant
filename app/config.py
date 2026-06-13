from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    All configuration is loaded from environment variables (or .env file).
    Never hard-code secrets in source code.
    """

    # ── Anthropic ──────────────────────────────────────────────────────────────
    anthropic_api_key: str

    # ── Model ──────────────────────────────────────────────────────────────────
    model_name: str = "claude-sonnet-4-6"
    max_tokens: int = 1024
    temperature: float = 0.3          # low → consistent, on-topic responses

    # ── Storage ────────────────────────────────────────────────────────────────
    sessions_dir: str = "data/sessions"   # JSON session files go here
    reports_dir: str = "data/reports"     # final candidate reports go here

    # ── Server ─────────────────────────────────────────────────────────────────
    host: str = "0.0.0.0"
    port: int = 8000

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )


# Singleton — imported everywhere
settings = Settings()  # type: ignore[call-arg]
