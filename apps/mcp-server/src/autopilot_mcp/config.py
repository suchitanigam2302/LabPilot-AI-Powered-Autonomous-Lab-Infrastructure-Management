from typing import Literal

from pydantic import Field, HttpUrl, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    app_env: Literal["development", "test", "staging", "production"] = "production"
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8100
    # Host headers to accept, which protects against DNS rebinding.
    mcp_allowed_hosts: list[str] = ["127.0.0.1:8100", "localhost:8100"]
    api_url: HttpUrl
    # Shared with the API only. It lets this server exchange tokens, and nothing else.
    mcp_service_secret: SecretStr = Field(min_length=32)
