from collections.abc import Callable
from typing import Any

import pytest
from autopilot_server import cli
from sqlalchemy.ext.asyncio import AsyncEngine

pytestmark = pytest.mark.db
EngineFor = Callable[[str], AsyncEngine]


async def test_operator_creates_a_college_and_its_admin_joins(
    world: Any, engine_for: EngineFor
) -> None:
    admin = world.person("Ada Admin")
    async with engine_for("app_migrator").begin() as conn:
        output = await cli.new_organization(conn, "North College", admin.email, "https://web")
    token = output.rsplit("/invite#", 1)[1]
    body = {"token": token, "display_name": "Ada Admin", "password": "correct horse battery"}
    assert admin.post("/invitations/accept", body).status_code == 200
    organization = admin.refresh_csrf()["organizations"][0]
    assert organization["roles"] == [{"role": "org_admin", "lab_id": None}]
    assert organization["mfa_setup_required"] is True


async def test_operator_manages_support_staff_and_resets_mfa(
    world: Any, engine_for: EngineFor
) -> None:
    person = world.person().register().enable_mfa()
    engine = engine_for("app_migrator")
    async with engine.begin() as conn:
        await cli.set_support(conn, person.email, True)
    assert person.get("/me").json()["is_support"] is True
    async with engine.begin() as conn:
        await cli.reset_mfa(conn, person.email)
    assert person.get("/me").status_code == 401
    assert person.login().json() == {"status": "signed_in"}
    async with engine.begin() as conn:
        with pytest.raises(SystemExit, match="No account"):
            await cli.set_support(conn, "nobody@example.com", True)
