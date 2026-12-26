from typing import Literal

from mcp.server import MCPServer
from pydantic_settings import BaseSettings, SettingsConfigDict
from starlette.requests import Request
from starlette.responses import JSONResponse

from autopilot_mcp import __version__

SERVER_NAME = "ai-lab-autopilot"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    app_env: Literal["development", "test", "staging", "production"] = "production"
    mcp_host: str = "127.0.0.1"
    mcp_port: int = 8100
    # Host headers to accept, which protects against DNS rebinding.
    mcp_allowed_hosts: list[str] = ["127.0.0.1:8100", "localhost:8100"]


def create_server() -> MCPServer:
    """Build the server. Tools, resources and prompts are added in Phase 4."""
    server = MCPServer(
        SERVER_NAME,
        version=__version__,
        instructions="Read-only monitoring data for lab computers. No tools are available yet.",
    )

    @server.custom_route("/healthz", methods=["GET"])  # type: ignore[untyped-decorator]
    async def healthz(_: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "version": __version__})

    return server
