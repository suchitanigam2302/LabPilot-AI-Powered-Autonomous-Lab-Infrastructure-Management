"""Organization operations shared by the API and the command-line tool."""

import re
import secrets
import unicodedata
from uuid import UUID, uuid4

from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncConnection

from autopilot_server.db.context import set_organization
from autopilot_server.security import digest, new_token

INVITATION_DAYS = 7


async def create_organization(conn: AsyncConnection, name: str) -> tuple[UUID, str]:
    """Create an organization and make it the current one for this transaction."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    base = re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")[:60].strip("-") or "organization"
    # The suffix avoids clashes without revealing that a similar name exists.
    slug = f"{base}-{secrets.token_hex(3)}"
    org_id = uuid4()
    await set_organization(conn, org_id)
    await conn.execute(
        text("INSERT INTO organizations (id, name, slug) VALUES (:id, :name, :slug)"),
        {"id": org_id, "name": name, "slug": slug},
    )
    await conn.execute(text("SELECT create_default_alert_rules()"))
    return org_id, slug


async def create_invitation(
    conn: AsyncConnection,
    org_id: UUID,
    *,
    email: str,
    role: str,
    lab_id: UUID | None = None,
    invited_by: UUID | None = None,
) -> tuple[RowMapping, str]:
    token = new_token()
    row = (
        (
            await conn.execute(
                text(
                    """
                INSERT INTO invitations
                    (org_id, email, role, lab_id, token_hash, invited_by, expires_at)
                VALUES (:org, :email, :role, :lab, :hash, :by,
                    now() + make_interval(days => :days))
                RETURNING id, email, role, lab_id, expires_at
                """
                ),
                {
                    "org": org_id,
                    "email": email,
                    "role": role,
                    "lab": lab_id,
                    "hash": digest(token),
                    "by": invited_by,
                    "days": INVITATION_DAYS,
                },
            )
        )
        .mappings()
        .one()
    )
    return row, token
