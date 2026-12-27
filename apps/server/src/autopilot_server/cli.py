"""Operator commands. They run with the database owner's login, never the API's."""

import argparse
import asyncio
import json
import os

from pydantic import EmailStr, SecretStr, TypeAdapter
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from autopilot_server import audit
from autopilot_server.config import ApiSettings, Settings
from autopilot_server.db.engine import create_engine
from autopilot_server.organizations import create_invitation, create_organization
from autopilot_server.security import digest, new_token
from autopilot_server.watch.checks import GB, TITLES, ago, database_problems, read_status

SYSTEM = audit.Actor("system", role="operator")


def parse_email(value: str) -> str:
    return TypeAdapter(EmailStr).validate_python(value).lower()


async def new_organization(conn: AsyncConnection, name: str, email: str, web_url: str) -> str:
    org_id, slug = await create_organization(conn, name)
    row, token = await create_invitation(conn, org_id, email=email, role="org_admin")
    await audit.record(
        conn,
        SYSTEM,
        "organization.created",
        target_type="organization",
        target_id=org_id,
        data={"name": name, "invited": email},
    )
    return (
        f"Created {slug}.\nSend this link to {email}. It expires {row['expires_at']:%Y-%m-%d}:\n"
        f"{web_url}/invite#{token}"
    )


async def set_support(conn: AsyncConnection, email: str, enabled: bool) -> str:
    changed = await conn.scalar(
        text(
            "UPDATE users SET platform_role = :role, updated_at = now() "
            "WHERE email = :email RETURNING id"
        ),
        {"role": "support" if enabled else None, "email": email},
    )
    if changed is None:
        raise SystemExit(f"No account uses {email}. The person must register first.")
    return f"{email} {'is now' if enabled else 'is no longer'} support staff."


async def reset_mfa(conn: AsyncConnection, email: str) -> str:
    user_id = await conn.scalar(text("SELECT id FROM users WHERE email = :e"), {"e": email})
    if user_id is None:
        raise SystemExit(f"No account uses {email}.")
    for statement in (
        "DELETE FROM user_recovery_codes WHERE user_id = :u",
        "DELETE FROM user_mfa WHERE user_id = :u",
        "UPDATE sessions SET revoked_at = now() WHERE user_id = :u AND revoked_at IS NULL",
    ):
        await conn.execute(text(statement), {"u": user_id})
    return f"Two-step verification is off for {email}, and every session was signed out."


async def reset_password(conn: AsyncConnection, email: str, web_url: str) -> str:
    token = new_token()
    changed = await conn.scalar(
        text("SELECT create_account_link(id, 'password_reset', :hash) FROM users WHERE email = :e"),
        {"e": email, "hash": digest(token)},
    )
    if changed is None:
        raise SystemExit(f"No active account uses {email}.")
    return (
        f"Give this link to {email} yourself. It works once, for one hour:\n"
        f"{web_url}/reset-password#{token}"
    )


async def platform_status(conn: AsyncConnection) -> str:
    """For the platform team. Backups are listed, because only the watch knows who makes them."""
    status = await read_status(conn)
    problems = database_problems(status)
    lines = [f"PROBLEM: {TITLES[key]}. {detail}" for key, detail in problems.items()]
    lines += [
        f"Worker last alive: {ago(status.worker_seconds)}",
        f"Last backup by our own service: {ago(status.backup_seconds)}",
        f"Computers seen within an hour: {status.computers}, now silent: {status.silent}",
        f"Database: {status.database_bytes / GB:.2f} GB",
        "Unexpected errors of the last 7 days, newest first:",
    ]
    rows = await conn.execute(
        text(
            """
            SELECT component, kind, place, sum(count) AS count, max(period) AS period,
                (array_agg(last_reference ORDER BY period DESC))[1] AS reference
            FROM error_reports WHERE period > now() - interval '7 days'
            GROUP BY component, kind, place ORDER BY max(period) DESC LIMIT 20
            """
        )
    )
    lines += [
        f"  {r.period:%Y-%m-%d %H:%M} UTC  {r.count}x {r.component} {r.kind} at {r.place}, "
        f"log reference {r.reference}"
        for r in rows
    ]
    return "\n".join(lines)


async def run(args: argparse.Namespace) -> str:
    engine = create_engine(Settings())
    try:
        async with engine.begin() as conn:
            if args.command == "create-organization":
                return await new_organization(conn, args.name, args.admin_email, args.web_url)
            if args.command == "status":
                return await platform_status(conn)
            if args.command == "reset-mfa":
                return await reset_mfa(conn, args.email)
            if args.command == "reset-password":
                return await reset_password(conn, args.email, args.web_url)
            return await set_support(conn, args.email, args.command == "add-support")
    finally:
        await engine.dispose()


def print_openapi() -> None:
    from autopilot_server.api.main import create_app

    # Placeholder settings: the schema does not depend on them, and nothing connects.
    settings = ApiSettings(
        app_env="development",
        database_url="postgresql://unused@127.0.0.1/unused",
        app_secret_key=SecretStr("x" * 32),
        token_signing_secret=SecretStr("x" * 32),
        mcp_service_secret=SecretStr("x" * 32),
        worker_service_secret=SecretStr("x" * 32),
    )
    print(json.dumps(create_app(settings).openapi(), indent=2, sort_keys=True))


def main() -> None:
    parser = argparse.ArgumentParser(description="AI Lab Autopilot operator commands")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("openapi", help="print the API description")
    commands.add_parser("status", help="show whether the platform is well, and recent errors")
    create = commands.add_parser("create-organization", help="create and invite an administrator")
    create.add_argument("--name", required=True)
    create.add_argument("--admin-email", required=True, type=parse_email)
    create.add_argument("--web-url", default=os.environ.get("WEB_URL", "http://localhost:5173"))
    for name, text_ in (
        ("add-support", "mark an account as support staff"),
        ("remove-support", "remove support staff status"),
        ("reset-mfa", "turn off two-step verification after verifying who is asking"),
    ):
        commands.add_parser(name, help=text_).add_argument("email", type=parse_email)
    reset = commands.add_parser(
        "reset-password", help="print a reset link after verifying who is asking"
    )
    reset.add_argument("email", type=parse_email)
    reset.add_argument("--web-url", default=os.environ.get("WEB_URL", "http://localhost:5173"))
    args = parser.parse_args()
    if args.command == "openapi":
        print_openapi()
    else:
        print(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
