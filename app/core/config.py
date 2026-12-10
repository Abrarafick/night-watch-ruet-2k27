from functools import lru_cache
from urllib.parse import parse_qsl, quote_plus, urlencode, urlsplit, urlunsplit

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded strictly from environment variables / .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = Field(default="Night Watch")
    app_env: str = Field(default="development")
    log_level: str = Field(default="INFO")
    port: int = Field(default=8000, ge=1, le=65535)

    postgres_host: str = Field(default="localhost")
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_user: str = Field(default="nightwatch")
    postgres_password: str = Field(default="")
    postgres_db: str = Field(default="nightwatch")

    database_url: str | None = Field(default=None)

    db_pool_size: int = Field(default=10, ge=1)
    db_max_overflow: int = Field(default=20, ge=0)
    db_echo: bool = Field(default=False)

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    @property
    def async_database_url(self) -> str:
        """Return asyncpg SQLAlchemy URL, normalizing PaaS postgres:// and sslmode params."""
        if self.database_url:
            raw = self.database_url.strip()
            if raw.startswith("postgres://"):
                raw = raw.replace("postgres://", "postgresql+asyncpg://", 1)
            elif raw.startswith("postgresql://"):
                raw = raw.replace("postgresql://", "postgresql+asyncpg://", 1)

            # asyncpg uses 'ssl=require' instead of libpq's 'sslmode=require'
            parsed = urlsplit(raw)
            if parsed.query:
                params = parse_qsl(parsed.query, keep_blank_values=True)
                normalized: list[tuple[str, str]] = []
                for k, v in params:
                    if k == "sslmode":
                        if v in ("require", "verify-ca", "verify-full"):
                            normalized.append(("ssl", "require"))
                        elif v == "disable":
                            normalized.append(("ssl", "disable"))
                    elif k == "channel_binding":
                        # Unsupported by asyncpg query string
                        continue
                    else:
                        normalized.append((k, v))
                return urlunsplit(parsed._replace(query=urlencode(normalized)))
            return raw

        user = quote_plus(self.postgres_user)
        password = quote_plus(self.postgres_password)
        return (
            f"postgresql+asyncpg://{user}:{password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
