"""Per-transaction settings that row-level security policies read.

They are local to the transaction, so pooled connections never carry one
tenant's context into another request.
"""

from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


async def set_user(conn: AsyncConnection, user_id: UUID) -> None:
    await conn.execute(
        text("SELECT set_config('app.user_id', :value, true)"), {"value": str(user_id)}
    )


async def set_organization(conn: AsyncConnection, org_id: UUID) -> None:
    """Call only after confirming that the caller may act in this organization."""
    await conn.execute(
        text("SELECT set_config('app.org_id', :value, true)"), {"value": str(org_id)}
    )
