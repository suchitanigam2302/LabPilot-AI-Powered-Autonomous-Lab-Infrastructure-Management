from typing import Literal, Self

from pydantic import (
    Field,
    IPvAnyNetwork,
    PostgresDsn,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings common to every server process, read from the environment."""

    model_config = SettingsConfigDict(extra="ignore")

    app_env: Literal["development", "test", "staging", "production"] = "production"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    # Each process gets its own database role, so there is no default.
    database_url: PostgresDsn
    # The most connections that one process opens.
    database_connections: int = Field(default=15, ge=1)


class AiSettings(Settings):
    """Which AI provider diagnoses use. Only the worker also holds its key."""

    # "fake" follows fixed rules, sends nothing and is labelled as a test in the web app.
    ai_provider: Literal["none", "gemini", "fake"] = "none"
    gemini_model: str = Field(default="gemini-3.8-flash", pattern=r"^gemini-[a-z0-9.-]{1,60}$")

    @field_validator("ai_provider", mode="before")
    @classmethod
    def empty_means_none(cls, value: object) -> object:
        return value or "none"

    @model_validator(mode="after")
    def no_fake_answers_for_real_users(self) -> Self:
        if self.ai_provider == "fake" and self.app_env not in ("development", "test"):
            raise ValueError("the fake AI provider is for development only")
        return self


class ApiSettings(AiSettings):
    """Adds what only the internet-facing API needs."""

    # Encrypts MFA secrets. Losing it locks out everyone who uses MFA.
    app_secret_key: SecretStr = Field(min_length=32)
    # Signs the short-lived tokens of AI clients. Held by the API alone.
    token_signing_secret: SecretStr = Field(min_length=32)
    # Proves that a caller of /internal is our own MCP server.
    mcp_service_secret: SecretStr = Field(min_length=32)
    # Proves that a caller is our own worker, which may ask for diagnosis tokens.
    worker_service_secret: SecretStr = Field(min_length=32)
    # Shown to people who connect an AI client.
    mcp_public_url: str = "http://localhost:8100/mcp"
    web_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    # Addresses or networks of our own reverse proxies. Only their X-Forwarded-For is
    # believed. Must be set in staging and production, to [] without a proxy.
    trusted_proxies: list[IPvAnyNetwork] | None = None
    # Off until email addresses can be verified. Invitations always work.
    open_registration: bool = False
    registrations_per_hour_per_ip: int = 10

    @model_validator(mode="after")
    def know_the_proxies(self) -> Self:
        # A forgotten proxy would give everyone the same address, in limits and in the log.
        if self.trusted_proxies is None and self.app_env in ("staging", "production"):
            raise ValueError("set TRUSTED_PROXIES, or [] when there is no proxy")
        if any(network.prefixlen == 0 for network in self.trusted_proxies or []):
            raise ValueError("TRUSTED_PROXIES must not include every address")
        return self

    @property
    def secure_cookies(self) -> bool:
        return self.app_env != "development"

    @property
    def browser_cookie(self) -> str:
        return "__Host-browser" if self.secure_cookies else "browser"

    @property
    def session_cookie(self) -> str:
        # The __Host- prefix makes browsers reject cookies set by subdomains.
        return "__Host-session" if self.secure_cookies else "session"


class WorkerSettings(AiSettings):
    """Adds what AI diagnosis needs. Monitoring works without any of it."""

    api_url: str = ""
    mcp_url: str = ""
    worker_service_secret: SecretStr = SecretStr("")
    gemini_api_key: SecretStr = SecretStr("")

    @property
    def diagnosis_ready(self) -> bool:
        """Whether every part is set. If not, diagnoses fail with a clear reason."""
        has_key = self.ai_provider != "gemini" or bool(self.gemini_api_key.get_secret_value())
        return (
            self.ai_provider != "none"
            and has_key
            and bool(self.api_url and self.mcp_url)
            and len(self.worker_service_secret.get_secret_value()) >= 32
        )


class DispatcherSettings(Settings):
    """Adds the command-signing key, which no other process may hold."""

    command_signing_secret: SecretStr = Field(min_length=32)
