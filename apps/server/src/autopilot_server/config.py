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
    # Signs the short-lived tokens of AI clients. Held by the API alone.
    token_signing_secret: SecretStr = Field(min_length=32)
    # Proves that a caller of /internal is our own MCP server.
    mcp_service_secret: SecretStr = Field(min_length=32)
    # Shown to people who connect an AI client.
    mcp_public_url: str = "http://localhost:8100/mcp"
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


class DispatcherSettings(Settings):
    """Adds the command-signing key, which no other process may hold."""

    command_signing_secret: SecretStr = Field(min_length=32)
