"""An AI client for the browser test: finds the first computer and proposes a restart.

Reads the server address and the token from standard input, one per line.
"""

import asyncio
import sys

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


async def propose(url: str, token: str) -> None:
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http,
        Client(streamable_http_client(url, http_client=http)) as mcp,
    ):
        labs = (await mcp.call_tool("list_labs", {})).structured_content
        lab = labs["labs"][0]["lab_id"]
        computers = (await mcp.call_tool("list_computers", {"lab_id": lab})).structured_content
        result = await mcp.call_tool(
            "propose_maintenance_action",
            {
                "computer_id": computers["computers"][0]["computer_id"],
                "action_key": "sync_time",
                "params": {},
                "reason": "The clock looks wrong.",
            },
        )
        print(result.structured_content)
        if result.is_error:
            raise SystemExit(str(result.content))


asyncio.run(propose(sys.stdin.readline().strip(), sys.stdin.readline().strip()))
