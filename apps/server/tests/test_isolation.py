"""One organization must never reach another's data. These tests block a release."""

import asyncio
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from autopilot_server import audit
from autopilot_server.api.agent import current_agent
from autopilot_server.api.ai import AiClient
from autopilot_server.api.deps import (
    RequireOrg,
    brief_session,
    current_session,
    pending_session,
    public_route,
)
from autopilot_server.api.internal import our_service, our_worker
from autopilot_server.db.context import set_organization, set_user
from fastapi import FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine

pytestmark = pytest.mark.db
EngineFor = Callable[[str], AsyncEngine]


def org_routes(app: FastAPI) -> list[tuple[str, str]]:
    return [
        (method, context.path)
        for context in iter_route_contexts(app.routes)
        if context.path and context.path.startswith("/api/v1/orgs/{org_id}")
        for method in context.methods or ()
    ]


def test_every_route_declares_how_it_is_protected(world: Any) -> None:
    def calls(dependant: Any) -> list[Any]:
        return [dependant.call, *(c for d in dependant.dependencies for c in calls(d))]

    checked = 0
    for context in iter_route_contexts(world.app.routes):
        route = context.original_route
        if not isinstance(route, APIRoute):
            continue
        checked += 1
        found = calls(route.dependant)
        in_org = "{org_id}" in (context.path or "")
        if in_org:
            assert any(isinstance(call, RequireOrg) for call in found), context.path
        else:
            path = context.path or ""
            if path.startswith("/ai/"):
                assert any(isinstance(call, AiClient) for call in found), path
                continue
            if path.startswith("/internal/"):
                # Exactly one of them: the MCP server must not reach the worker's route.
                assert (our_service in found) != (our_worker in found), path
                assert (our_worker in found) == path.endswith("/mcp-token"), path
                continue
            guards = {public_route, current_session, brief_session, pending_session}
            if (context.path or "").startswith("/agent/"):
                guards = {public_route, current_agent}
                assert (context.path == "/agent/v1/enroll") == (public_route in found)
            assert guards & {c for c in found if not isinstance(c, RequireOrg)}, context.path
    assert checked > 25


def test_no_organization_route_is_reachable_from_another_organization(world: Any) -> None:
    mine, theirs = world.college("Mine"), world.college("Theirs")
    lab = theirs.add_lab("Secret lab")
    device = world.device(theirs, lab, "Secret PC")
    theirs.maintain("sync_time")
    device.heartbeat(executor=True)
    computer = device.id
    request = theirs.ask(computer, "sync_time").json()["id"]
    session = theirs.ai_session()["id"]
    device.send(*range(12), cpu_percent=99)
    world.evaluate(theirs)
    alert = theirs.admin.get(f"{theirs.path}/alerts").json()["items"][0]["id"]
    rule = theirs.admin.get(f"{theirs.path}/alert-rules").json()[0]["id"]
    theirs.enable_ai()
    diagnosis = theirs.diagnose(computer).json()["id"]
    routes = org_routes(world.app)
    assert len(routes) > 15
    for method, path in routes:
        target = path.removeprefix("/api/v1").replace("{org_id}", theirs.id)
        target = target.replace("{lab_id}", lab).replace("{user_id}", theirs.admin.id)
        target = target.replace("{computer_id}", computer).replace("{token_id}", str(uuid4()))
        target = target.replace("{request_id}", request).replace("{session_id}", session)
        target = target.replace("{action_key}", "sync_time").replace("{alert_id}", alert)
        target = target.replace("{rule_id}", rule).replace("{diagnosis_id}", diagnosis)
        target = target.replace("{invitation_id}", str(uuid4())).replace("{grant_id}", str(uuid4()))
        assert "{" not in target, path
        response = mine.admin.call(method, target, {} if method != "GET" else None)
        # A missing organization gives the same answer, so nothing is revealed.
        assert response.status_code == 404, (method, path, response.text)
        assert "Secret" not in response.text


def test_ids_from_another_organization_do_not_work_in_your_own(world: Any) -> None:
    mine, theirs = world.college("Mine"), world.college("Theirs")
    lab = theirs.add_lab("Secret lab")
    admin = mine.admin
    assert admin.get(f"{mine.path}/labs/{lab}").status_code == 404
    assert admin.call("PATCH", f"{mine.path}/labs/{lab}", {"name": "X"}).status_code == 404
    assert admin.call("DELETE", f"{mine.path}/labs/{lab}").status_code == 404
    invitation = {"email": "x@example.com", "role": "viewer", "lab_id": lab}
    assert admin.post(f"{mine.path}/invitations", invitation).status_code == 422
    outsider = f"{mine.path}/members/{theirs.admin.id}/roles"
    assert admin.call("PUT", outsider, {"roles": [{"role": "viewer"}]}).status_code == 404


async def tenant_tables(
    engine: AsyncEngine, partitions: bool = False
) -> dict[str, tuple[bool, bool]]:
    async with engine.connect() as conn:
        rows = await conn.execute(
            text(
                """
                SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
                FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'org_id'
                WHERE c.relkind IN ('r', 'p') AND (:partitions OR NOT c.relispartition)
                    AND c.relnamespace = 'public'::regnamespace
                """
            ),
            {"partitions": partitions},
        )
        return {name: (enabled, forced) for name, enabled, forced in rows}


async def test_every_tenant_table_forces_row_level_security(engine_for: EngineFor) -> None:
    tables = await tenant_tables(engine_for("app_api"), partitions=True)
    # The queue holds only IDs and is read before the organization is known.
    tables.pop("jobs")
    assert len(tables) >= 5
    assert all(flags == (True, True) for flags in tables.values()), tables


async def test_queries_without_any_filter_stay_inside_the_organization(
    world: Any, engine_for: EngineFor
) -> None:
    mine, theirs = world.college("Mine"), world.college("Theirs")
    for college, lab in ((mine, "A"), (theirs, "B")):
        assert world.device(college, college.add_lab(lab)).send(1, 2).status_code == 202
    engine = engine_for("app_api")
    tables = set(await tenant_tables(engine)) - {"jobs"}
    checked: set[str] = set()
    # Some tables are closed to the API. The worker reads those.
    for role in ("app_api", "app_worker"):
        async with engine_for(role).begin() as conn:
            readable = [
                table
                for table in sorted(tables)
                if await conn.scalar(text("SELECT has_table_privilege(:t, 'SELECT')"), {"t": table})
            ]
            for table in readable:
                count = await conn.scalar(text(f"SELECT count(*) FROM {table}"))
                assert count == 0, f"{role} can read {table} without an organization"
            await set_organization(conn, UUID(mine.id))
            for table in readable:
                seen = await conn.scalars(text(f"SELECT DISTINCT org_id FROM {table}"))
                assert set(seen.all()) <= {UUID(mine.id)}, (role, table)
        checked.update(readable)
    assert checked == tables
    async with engine.begin() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM organizations")) == 0
        await set_organization(conn, UUID(mine.id))
        names = await conn.scalars(text("SELECT name FROM labs"))
        assert names.all() == ["A"]
        changed = await conn.execute(text("UPDATE labs SET location = 'x'"))
        assert changed.rowcount == 1


async def test_context_ends_with_the_transaction(world: Any, engine_for: EngineFor) -> None:
    college = world.college()
    async with engine_for("app_api").connect() as conn:
        await set_organization(conn, UUID(college.id))
        assert await conn.scalar(text("SELECT count(*) FROM organizations")) == 1
        await conn.commit()
        assert await conn.scalar(text("SELECT count(*) FROM organizations")) == 0


async def test_the_database_refuses_writes_into_another_organization(
    world: Any, engine_for: EngineFor
) -> None:
    mine, theirs = world.college("Mine"), world.college("Theirs")
    lab = UUID(theirs.add_lab("B"))
    user = UUID(mine.admin.id)
    engine = engine_for("app_api")
    with pytest.raises(ProgrammingError, match="row-level security"):
        async with engine.begin() as conn:
            await set_organization(conn, UUID(mine.id))
            await conn.execute(
                text("INSERT INTO labs (org_id, name, timezone) VALUES (:o, 'x', 'UTC')"),
                {"o": UUID(theirs.id)},
            )
    # A role in your own organization cannot point at someone else's lab either.
    with pytest.raises(IntegrityError, match="foreign key"):
        async with engine.begin() as conn:
            await set_organization(conn, UUID(mine.id))
            await conn.execute(
                text(
                    "INSERT INTO role_assignments (org_id, user_id, role, lab_id) "
                    "VALUES (:o, :u, 'viewer', :lab)"
                ),
                {"o": UUID(mine.id), "u": user, "lab": lab},
            )
    # Knowing your user ID does not let you grant yourself a role.
    with pytest.raises(ProgrammingError, match="row-level security"):
        async with engine.begin() as conn:
            await set_user(conn, user)
            await conn.execute(
                text(
                    "INSERT INTO role_assignments (org_id, user_id, role) "
                    "VALUES (:o, :u, 'org_admin')"
                ),
                {"o": UUID(theirs.id), "u": user},
            )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE audit_events SET data = '{}'",
        "DELETE FROM audit_events",
        "INSERT INTO audit_events SELECT * FROM audit_events",
        "UPDATE users SET platform_role = 'support'",
        "UPDATE users SET status = 'active'",
        "UPDATE organizations SET status = 'active'",
        "DELETE FROM organizations",
        "UPDATE metric_samples SET cpu_percent = 0",
        "DELETE FROM metric_samples",
        "INSERT INTO health_findings DEFAULT VALUES",
        "UPDATE computers SET org_id = org_id",
        "UPDATE computers SET fingerprint_hash = 'x'",
        "SELECT maintain_metric_partitions()",
        "INSERT INTO action_commands DEFAULT VALUES",
        "UPDATE action_commands SET envelope = 'x'",
        "UPDATE action_requests SET params = '{}'",
        "UPDATE action_approvals SET decision = 'approved'",
        "DELETE FROM action_requests",
        "UPDATE mcp_sessions SET expires_at = now()",
        "SELECT open_action_organizations()",
        "INSERT INTO alerts DEFAULT VALUES",
        "UPDATE alerts SET severity = 'info'",
        "UPDATE alert_rules SET metric = 'offline'",
        "DELETE FROM alert_rules",
        "UPDATE diagnoses SET report = '{}'",
        "DELETE FROM diagnoses",
        "INSERT INTO diagnosis_steps DEFAULT VALUES",
        "INSERT INTO ai_egress_records DEFAULT VALUES",
        "UPDATE ai_egress_records SET payload = NULL",
        "UPDATE mcp_sessions SET computer_id = NULL",
        "SELECT clear_old_ai_data()",
    ],
)
async def test_the_api_login_cannot(world: Any, engine_for: EngineFor, statement: str) -> None:
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with engine_for("app_api").begin() as conn:
            await conn.execute(text(statement))


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE ai_egress_records SET payload = '{}'",
        "DELETE FROM ai_egress_records",
        "UPDATE diagnosis_steps SET result = '{}'",
        "UPDATE diagnoses SET description = 'x'",
        "INSERT INTO diagnoses DEFAULT VALUES",
        "UPDATE organizations SET ai_diagnosis_enabled = true",
        "SELECT 1 FROM mcp_sessions",
        "SELECT 1 FROM action_requests",
        "UPDATE action_requests SET status = 'approved'",
    ],
)
async def test_the_worker_login_cannot(world: Any, engine_for: EngineFor, statement: str) -> None:
    """The process that talks to the AI cannot approve, hide or widen anything."""
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with engine_for("app_worker").begin() as conn:
            await conn.execute(text(statement))


@pytest.mark.parametrize("role", ["app_worker", "app_dispatcher"])
@pytest.mark.parametrize(
    "table",
    [
        "users",
        "sessions",
        "account_tokens",
        "invitations",
        "agent_credentials",
        "enrollment_tokens",
    ],
)
async def test_background_processes_cannot_read_accounts(
    engine_for: EngineFor, role: str, table: str
) -> None:
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with engine_for(role).connect() as conn:
            await conn.execute(text(f"SELECT 1 FROM {table}"))


async def test_audit_events_need_an_organization(world: Any, engine_for: EngineFor) -> None:
    with pytest.raises(DBAPIError, match="without an organization"):
        async with engine_for("app_api").begin() as conn:
            await audit.record(conn, audit.Actor("system"), "test.event")


@pytest.mark.parametrize(
    "tampering",
    [
        "UPDATE audit_events SET data = '{\"forged\": true}' WHERE org_id = $1::uuid AND seq = 2",
        "DELETE FROM audit_events WHERE org_id = $1::uuid AND seq = 2",
    ],
)
async def test_audit_tampering_is_detected(
    world: Any, engine_for: EngineFor, tampering: str
) -> None:
    college = world.college()
    for name in ("A", "B", "C"):
        college.add_lab(name)

    async def first_broken() -> int | None:
        async with engine_for("app_api").begin() as conn:
            await set_organization(conn, UUID(college.id))
            broken: int | None = await conn.scalar(text("SELECT verify_audit_chain()"))
            return broken

    assert await first_broken() is None
    await asyncio.to_thread(world.sql, tampering, college.id)
    assert await first_broken() in (2, 3)
