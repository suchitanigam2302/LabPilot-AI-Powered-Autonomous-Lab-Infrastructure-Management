import sys

import uvicorn
from mcp.server.transport_security import TransportSecuritySettings

from autopilot_mcp.server import Settings, create_server


def main() -> None:
    settings = Settings()
    if settings.app_env not in ("development", "test"):
        # Fail closed until token verification exists (Phase 4).
        sys.exit("The MCP server has no authentication yet and runs in development only.")
    app = create_server().streamable_http_app(
        transport_security=TransportSecuritySettings(allowed_hosts=settings.mcp_allowed_hosts),
    )
    uvicorn.run(app, host=settings.mcp_host, port=settings.mcp_port)
