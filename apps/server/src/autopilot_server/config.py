import re
from pathlib import Path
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

SECRETS = Path("/run/secrets")


class Settings(BaseSettings):
    """Settings common to every server process, read from the environment."""

    # Production passes secrets as files, which "docker inspect" does not show.
    model_config = SettingsConfigDict(
        extra="ignore", secrets_dir=SECRETS if SECRETS.is_dir() else None
    )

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
    # Whether only people with a confirmed address may create organizations.
    require_verified_email: bool = True
    # The sender's address. Set it for the worker too. Empty: no email, only links to copy.
    mail_from: str = ""
    # Which routes this process serves. "internal" is for our own services alone.
    api_surface: Literal["all", "public", "internal"] = "all"

    @model_validator(mode="after")
    def safe_on_the_internet(self) -> Self:
        # A forgotten proxy would give everyone the same address, in limits and in the log.
        if self.trusted_proxies is None and self.app_env in ("staging", "production"):
            raise ValueError("set TRUSTED_PROXIES, or [] when there is no proxy")
        if any(network.prefixlen == 0 for network in self.trusted_proxies or []):
            raise ValueError("TRUSTED_PROXIES must not include every address")
        if self.api_surface == "all" and self.app_env in ("staging", "production"):
            # Otherwise one wrong proxy rule would expose the routes that issue tokens.
            raise ValueError("set API_SURFACE to public or internal")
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


class MailSettings(Settings):
    """How to send email."""

    # Email. The sender's name is fixed, so this is only the address.
    mail_from: str = Field(default="", pattern=r"^([^\s<>@]+@[^\s<>@]+)?$")
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_security: Literal["starttls", "tls", "none"] = "starttls"
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    # Where links in emails lead.
    web_url: str = "http://localhost:5173"

    @model_validator(mode="after")
    def mail_is_complete_and_encrypted(self) -> Self:
        self.web_url = self.web_url.rstrip("/")
        if not self.smtp_host:
            return self
        if not self.mail_from:
            raise ValueError("set MAIL_FROM together with SMTP_HOST")
        if self.app_env in ("staging", "production"):
            if self.smtp_security == "none":
                raise ValueError("SMTP_SECURITY must be starttls or tls")
            if not self.web_url.startswith("https://"):
                raise ValueError("WEB_URL must start with https://")
        return self


class WorkerSettings(AiSettings, MailSettings):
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


class WatchSettings(MailSettings):
    """Adds what the process needs that watches the platform itself."""

    # Who is told about problems, separated by commas. Empty: only the log.
    alert_emails: str = ""
    # Called after every round, so that an outside service notices when they stop.
    heartbeat_url: SecretStr = SecretStr("")
    api_url: str = ""
    watch_seconds: int = Field(default=60, ge=1, le=120)
    # Only where our own service makes the backups.
    expect_backups: bool = False
    # The size of a managed database. Without it, only the server's disk is watched.
    database_size_limit_gb: float | None = Field(default=None, gt=0)

    @field_validator("database_size_limit_gb", mode="before")
    @classmethod
    def empty_means_unknown(cls, value: object) -> object:
        return None if value == "" else value

    @model_validator(mode="after")
    def can_reach_someone(self) -> Self:
        for address in self.recipients:
            if not re.fullmatch(r"[^\s<>@]+@[^\s<>@]+", address):
                raise ValueError("ALERT_EMAILS must be addresses, separated by commas")
        if self.recipients and not self.smtp_host:
            raise ValueError("set SMTP_HOST together with ALERT_EMAILS")
        return self

    @property
    def recipients(self) -> list[str]:
        return [address.strip() for address in self.alert_emails.split(",") if address.strip()]


class DispatcherSettings(Settings):
    """Adds the command-signing key, which no other process may hold."""

    command_signing_secret: SecretStr = Field(min_length=32)
