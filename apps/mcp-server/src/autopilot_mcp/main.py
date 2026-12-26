import uvicorn
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette

from autopilot_mcp.config import Settings
from autopilot_mcp.server import create_server


def create_app(settings: Settings) -> Starlette:
    return create_server(settings).streamable_http_app(
        # Every request stands alone, so one client's token can never serve another.
        stateless_http=True,
        json_response=True,
        max_request_body_size=64 * 1024,
        transport_security=TransportSecuritySettings(allowed_hosts=settings.mcp_allowed_hosts),
    )


def main() -> None:
    settings = Settings()
    uvicorn.run(create_app(settings), host=settings.mcp_host, port=settings.mcp_port)
