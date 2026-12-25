"""Application settings, loaded from the environment / .env and validated at startup."""
import re
from functools import lru_cache

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file='.env', env_file_encoding='utf-8', extra='ignore',
                                      hide_input_in_errors=True)  # never print secrets

    # Gemini
    gemini_api_key: SecretStr
    gemini_model: str = 'gemini-3.5-flash-lite'
    gemini_timeout_seconds: float = 60
    gemini_max_retries: int = 3

    # Telegram bot token from @BotFather
    telegram_bot_token: SecretStr

    # Storage: SQLite file by default; Postgres: postgresql+asyncpg://user:pass@host/db
    database_url: str = 'sqlite+aiosqlite:///./data/app.db'

    # Local /chat test endpoint and /admin API: disabled (404) unless a key is set.
    chat_api_key: SecretStr | None = None
    admin_api_key: SecretStr | None = None
    # Password for the shop admin page at /dashboard: disabled (404) unless set.
    dashboard_password: SecretStr | None = None

    # Conversation memory
    history_max_turns: int = 10
    session_ttl_seconds: int = 24 * 3600  # idle conversations start fresh after this

    # Background worker
    worker_concurrency: int = 4
    max_send_attempts: int = 5
    rate_limit_per_hour: int = 30  # per customer; 0 disables
    message_retention_days: int = 30

    # Shop
    shop_name: str = ''  # shown at the top of the admin page
    currency: str = 'EGP'
    owner_telegram_id: str | None = None  # gets new-order alerts and may use /status; send /myid to the bot
    seed_demo_products: bool = False

    # Demo data: seed orders 152/153/154 for this customer id (phone number without '+',
    # or a /chat session_id). Leave SEED_DEMO_ORDERS off in production.
    seed_demo_orders: bool = False
    demo_customer_id: str = 'test1'

    log_level: str = 'INFO'

    @field_validator('chat_api_key', 'admin_api_key', 'dashboard_password', 'owner_telegram_id', mode='before')
    @classmethod
    def _blank_is_unset(cls, v):
        return None if v is None or not str(v).strip() else str(v).strip()

    @field_validator('dashboard_password')
    @classmethod
    def _long_password(cls, v):
        if v is not None and len(v.get_secret_value()) < 10:
            raise ValueError('must be at least 10 characters')
        return v

    @field_validator('gemini_api_key', 'telegram_bot_token', mode='before')
    @classmethod
    def _required_not_placeholder(cls, v):
        if v is None or not str(v).strip() or str(v).strip() == 'replace_me':
            raise ValueError('must be set to a real value in .env')
        return str(v).strip()

    @field_validator('telegram_bot_token')
    @classmethod
    def _token_format(cls, v):
        if not re.fullmatch(r'\d+:[\w-]+', v.get_secret_value(), re.ASCII):
            raise ValueError('must look like 123456789:AAE... (copy it from @BotFather)')
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()
