import json
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import RowMapping, text
from sqlalchemy.exc import IntegrityError

from autopilot_server.api.computers import lab_has_computers
from autopilot_server.api.deps import OrgAccess, RequireOrg
from autopilot_server.api.errors import ApiError
from autopilot_server.api.paging import Cursor, Limit, cut
from autopilot_server.api.schemas import CreateLabRequest, Lab, Page, UpdateLabRequest
from autopilot_server.authz import Permission, allows

router = APIRouter(prefix="/api/v1/orgs/{org_id}/labs", tags=["labs"])
# Routes narrow this to individual labs through access.lab() or visible_labs.
Reader = Annotated[
    OrgAccess, Depends(RequireOrg(Permission.LABS_READ, any_lab=True), scope="function")
]
Creator = Annotated[OrgAccess, Depends(RequireOrg(Permission.LABS_CREATE), scope="function")]

FIELDS = ("name", "location", "timezone", "operating_hours")


def _view(row: RowMapping, access: OrgAccess) -> Lab:
    return Lab(
        id=row["id"],
        **{name: row[name] for name in FIELDS},
        can_update=allows(access.role_in(row["id"]), Permission.LABS_UPDATE),
    )


def _json(hours: dict[str, Any] | None) -> str | None:
    """Null stays null in the database: the opening hours are not known."""
    return None if hours is None else json.dumps(hours)


def _name_taken() -> ApiError:
    return ApiError(409, "name_taken", "Another lab already has this name.")


@router.get("")
async def list_labs(access: Reader, limit: Limit = 50, cursor: Cursor = None) -> Page[Lab]:
    rows = (
        await access.conn.execute(
            text(
                """
                SELECT id, name, location, timezone, operating_hours FROM labs
                WHERE archived_at IS NULL AND (:all_labs OR id = ANY(:lab_ids))
                    AND (CAST(:cursor AS uuid) IS NULL OR id > :cursor)
                ORDER BY id LIMIT :limit
                """
            ),
            {
                "all_labs": access.org_role is not None,
                "lab_ids": list(access.lab_roles),
                "cursor": cursor,
                "limit": limit + 1,
            },
        )
    ).all()
    page, next_cursor = cut(rows, limit, "id")
    return Page(items=[_view(r._mapping, access) for r in page], next_cursor=next_cursor)


@router.post("", status_code=201)
async def create_lab(body: CreateLabRequest, access: Creator) -> Lab:
    values = body.model_dump(mode="json")
    try:
        row = (
            (
                await access.conn.execute(
                    text(
                        """
                    INSERT INTO labs (org_id, name, location, timezone, operating_hours)
                    VALUES (:org, :name, :location, :timezone, CAST(:operating_hours AS jsonb))
                    RETURNING id, name, location, timezone, operating_hours
                    """
                    ),
                    {
                        **values,
                        "org": access.org_id,
                        "operating_hours": _json(values["operating_hours"]),
                    },
                )
            )
            .mappings()
            .one()
        )
    except IntegrityError:
        raise _name_taken() from None
    await access.record("lab.created", "lab", row["id"], **values)
    return _view(row, access)


@router.get("/{lab_id}")
async def get_lab(lab_id: UUID, access: Reader) -> Lab:
    return _view(await access.lab(lab_id, Permission.LABS_READ), access)


@router.patch("/{lab_id}")
async def update_lab(lab_id: UUID, body: UpdateLabRequest, access: Reader) -> Lab:
    current = await access.lab(lab_id, Permission.LABS_UPDATE)
    # A null field means "leave unchanged", the same as omitting it.
    given: dict[str, Any] = body.model_dump(mode="json", exclude_none=True)
    changes = {name: value for name, value in given.items() if current[name] != value}
    if not changes:
        return _view(current, access)
    merged = {name: changes.get(name, current[name]) for name in FIELDS}
    try:
        row = (
            (
                await access.conn.execute(
                    text(
                        """
                    UPDATE labs SET name = :name, location = :location, timezone = :timezone,
                        operating_hours = CAST(:operating_hours AS jsonb), updated_at = now()
                    WHERE id = :id RETURNING id, name, location, timezone, operating_hours
                    """
                    ),
                    {
                        **merged,
                        "id": lab_id,
                        "operating_hours": _json(merged["operating_hours"]),
                    },
                )
            )
            .mappings()
            .one()
        )
    except IntegrityError:
        raise _name_taken() from None
    await access.record(
        "lab.updated", "lab", lab_id, before={n: current[n] for n in changes}, after=changes
    )
    return _view(row, access)


@router.delete("/{lab_id}", status_code=204)
async def archive_lab(lab_id: UUID, access: Reader) -> None:
    """Archive a lab. Its history is kept, and roles for it stop working."""
    lab = await access.lab(lab_id, Permission.LABS_ARCHIVE)
    if await access.conn.scalar(
        text("SELECT EXISTS (SELECT FROM computers WHERE lab_id = :id AND status = 'active')"),
        {"id": lab_id},
    ):
        raise lab_has_computers()
    await access.conn.execute(
        text("UPDATE labs SET archived_at = now(), updated_at = now() WHERE id = :id"),
        {"id": lab_id},
    )
    await access.record("lab.archived", "lab", lab_id, name=lab["name"])
