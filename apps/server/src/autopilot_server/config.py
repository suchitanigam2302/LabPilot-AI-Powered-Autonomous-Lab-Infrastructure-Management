from typing import Literal

from pydantic import Field, PostgresDsn, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings common to every server process, read from the environment."""

    model_config = SettingsConfigDict(extra="ignore")

    app_env: Literal["development", "test", "staging", "production"] = "production"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    # Each process gets its own database role, so there is no default.
    database_url: PostgresDsn


class ApiSettings(Settings):
    """Adds what only the internet-facing API needs."""

    # Encrypts MFA secrets. Losing it locks out everyone who uses MFA.
    app_secret_key: SecretStr = Field(min_length=32)
    web_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    # Off until email addresses can be verified. Invitations always work.
    open_registration: bool = False
    registrations_per_hour_per_ip: int = 10

    @property
    def secure_cookies(self) -> bool:
        return self.app_env != "development"

    @property
    def session_cookie(self) -> str:
        # The __Host- prefix makes browsers reject cookies set by subdomains.
        return "__Host-session" if self.secure_cookies else "session"
