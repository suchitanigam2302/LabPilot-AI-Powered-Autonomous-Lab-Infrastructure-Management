"""AI diagnosis: the organization's switch, requests and results.

These routes only create work and show results. The worker is the only process
that talks to the AI provider.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy import RowMapping, text

from autopilot_server.api.computers import load_computer, visible
from autopilot_server.api.deps import Access, OrgAccess, RequireOrg, SettingsDep
from autopilot_server.api.errors import ApiError, not_found, permission_denied
from autopilot_server.api.maintenance import REQUESTS, request_view
from autopilot_server.api.paging import Cursor, Limit, cut
from autopilot_server.api.schemas import (
    ActionRequest,
    AiSettingsRequest,
    AiSettingsState,
    CreateDiagnosisRequest,
    DescriptionPreview,
    DescriptionRequest,
    Diagnosis,
    DiagnosisDetail,
    DiagnosisStep,
    Page,
    SentRecord,
)
from autopilot_server.authz import Permission, allows
from autopilot_server.config import ApiSettings
from autopilot_server.db import jobs
from autopilot_server.diagnoses import JOB, QUEUE, stop_diagnoses
from autopilot_server.sanitizer import sanitize

router = APIRouter(prefix="/api/v1/orgs/{org_id}", tags=["diagnoses"])
Manager = Annotated[OrgAccess, Depends(RequireOrg(Permission.ORG_MANAGE), scope="function")]
# Routes narrow these to the caller's labs through visible(), load_computer() or _load().
Reader = Annotated[
    OrgAccess, Depends(RequireOrg(Permission.DIAGNOSES_READ, any_lab=True), scope="function")
]
Requester = Annotated[
    OrgAccess, Depends(RequireOrg(Permission.DIAGNOSES_CREATE, any_lab=True), scope="function")
]


# --- Switch ---


async def _settings(access: Access, settings: ApiSettings) -> AiSettingsState:
    row = (
        await access.conn.execute(
            text(
                """
                SELECT ai_diagnosis_enabled, daily_diagnosis_limit, (SELECT count(*)
                    FROM diagnoses WHERE created_at > now() - interval '24 hours') AS used
                FROM organizations WHERE id = :org
                """
            ),
            {"org": access.org_id},
        )
    ).one()
    return AiSettingsState(
        enabled=row.ai_diagnosis_enabled,
        daily_limit=row.daily_diagnosis_limit,
        used_today=row.used,
        provider=settings.ai_provider,
        model=settings.gemini_model if settings.ai_provider == "gemini" else None,
    )


@router.get("/ai-settings")
async def get_ai_settings(access: Reader, settings: SettingsDep) -> AiSettingsState:
    return await _settings(access, settings)


@router.put("/ai-settings")
async def set_ai_settings(
    body: AiSettingsRequest, access: Manager, settings: SettingsDep
) -> AiSettingsState:
    """Turn AI diagnosis on or off. Off also stops diagnoses that are running."""
    await access.conn.execute(
        text("SELECT 1 FROM organizations WHERE id = :org FOR UPDATE"), {"org": access.org_id}
    )
    before = await _settings(access, settings)
    limit = before.daily_limit if body.daily_limit is None else body.daily_limit
    if body.enabled and (not before.enabled or limit > before.daily_limit):
        # Sharing more needs the password. Sharing less never does.
        access.session.require_recent_authentication()
    if (body.enabled, limit) == (before.enabled, before.daily_limit):
        return before
    await access.conn.execute(
        text(
            "UPDATE organizations SET ai_diagnosis_enabled = :on, "
            "daily_diagnosis_limit = :limit, updated_at = now() WHERE id = :org"
        ),
        {"on": body.enabled, "limit": limit, "org": access.org_id},
    )
    stopped = 0 if body.enabled else await stop_diagnoses(access.conn, "ai_disabled")
    await access.record(
        "ai_settings.changed",
        "organization",
        access.org_id,
        reason=body.reason,
        before={"enabled": before.enabled, "daily_limit": before.daily_limit},
        after={"enabled": body.enabled, "daily_limit": limit},
        stopped=stopped,
    )
    return await _settings(access, settings)


# --- Requests ---

DIAGNOSES = """
    SELECT d.*, COALESCE(c.display_name, c.hostname) AS computer_name, c.lab_id,
        l.name AS lab_name, u.display_name AS requested_by_name
    FROM diagnoses d
    JOIN computers c ON c.id = d.computer_id
    JOIN labs l ON l.id = c.lab_id
    JOIN users u ON u.id = d.requested_by
    WHERE (:all_labs OR c.lab_id = ANY(:lab_ids))
        AND (CAST(:only_computer AS uuid) IS NULL OR c.id = :only_computer)
"""


async def _names(access: Access) -> list[str]:
    """Everything in this organization that could identify a person, place or computer."""
    rows = await access.conn.execute(
        text(
            """
            SELECT name FROM organizations WHERE id = :org
            UNION SELECT name FROM labs UNION SELECT location FROM labs
            UNION SELECT hostname FROM computers
            UNION SELECT display_name FROM computers WHERE display_name IS NOT NULL
            UNION SELECT u.display_name FROM users u JOIN role_assignments r ON r.user_id = u.id
                WHERE r.org_id = :org
            UNION SELECT part FROM users u JOIN role_assignments r ON r.user_id = u.id,
                regexp_split_to_table(u.display_name || ' ' || split_part(u.email, '@', 1),
                    '[^[:alnum:]]+') AS part
                WHERE r.org_id = :org AND length(part) > 2
            """
        ),
        {"org": access.org_id},
    )
    return [name for (name,) in rows if name]


@router.post("/diagnoses/description-preview")
async def preview_description(body: DescriptionRequest, access: Requester) -> DescriptionPreview:
    """Show what would be sent. Stores and logs nothing."""
    return DescriptionPreview(description=sanitize(body.description, await _names(access)))


@router.post("/diagnoses", status_code=202)
async def create_diagnosis(
    body: CreateDiagnosisRequest, access: Requester, settings: SettingsDep
) -> Diagnosis:
    """Queue a diagnosis. The worker checks every condition again before it sends anything."""
    computer = await load_computer(access, body.computer_id)
    if not allows(access.role_in(computer["lab_id"]), Permission.DIAGNOSES_CREATE):
        raise permission_denied()
    if settings.ai_provider == "none":
        raise ApiError(503, "ai_not_configured", "This platform has no AI provider set up yet.")
    # Also makes the daily limit exact, because requests of one organization take turns.
    organization = (
        await access.conn.execute(
            text(
                "SELECT ai_diagnosis_enabled, monitoring_enabled, daily_diagnosis_limit "
                "FROM organizations WHERE id = :org FOR UPDATE"
            ),
            {"org": access.org_id},
        )
    ).one()
    if not organization.monitoring_enabled:
        raise ApiError(403, "monitoring_disabled", "Monitoring is off for this organization.")
    if not organization.ai_diagnosis_enabled:
        raise ApiError(403, "ai_disabled", "AI diagnosis is off for this organization.")
    if body.alert_id is not None and not await access.conn.scalar(
        text("SELECT EXISTS (SELECT FROM alerts WHERE id = :id AND computer_id = :computer)"),
        {"id": body.alert_id, "computer": body.computer_id},
    ):
        raise not_found()
    if body.description is not None and body.description != sanitize(
        body.description, await _names(access)
    ):
        raise ApiError(
            409, "description_changed", "Check the text that will be sent and confirm it again."
        )
    used = await access.conn.scalar(
        text("SELECT count(*) FROM diagnoses WHERE created_at > now() - interval '24 hours'")
    )
    if used is not None and used >= organization.daily_diagnosis_limit:
        raise ApiError(
            429,
            "diagnosis_quota_exceeded",
            "Your organization reached its daily limit.",
            headers={"Retry-After": "3600"},
        )
    created: UUID | None = await access.conn.scalar(
        text(
            """
            INSERT INTO diagnoses (org_id, computer_id, alert_id, requested_by, symptom,
                description)
            VALUES (:org, :computer, :alert, :user, :symptom, :description)
            ON CONFLICT (computer_id) WHERE status IN ('queued', 'running') DO NOTHING
            RETURNING id
            """
        ),
        {
            "org": access.org_id,
            "computer": body.computer_id,
            "alert": body.alert_id,
            "user": access.user_id,
            "symptom": body.symptom,
            "description": body.description,
        },
    )
    if created is None:
        raise ApiError(409, "diagnosis_running", "A diagnosis of this computer already runs.")
    await jobs.enqueue(
        access.conn,
        kind=JOB,
        queue=QUEUE,
        org_id=access.org_id,
        payload={"diagnosis_id": str(created)},
        max_attempts=3,
    )
    await access.record(
        "diagnosis.requested",
        "computer",
        body.computer_id,
        diagnosis_id=created,
        symptom=body.symptom,
        with_description=body.description is not None,
    )
    return _view(await _load(access, created))


def _view(row: RowMapping) -> Diagnosis:
    report = row["report"]
    return Diagnosis(
        **{name: row[name] for name in Diagnosis.model_fields if name != "summary"},
        summary=report["summary"] if report else None,
    )


async def _load(access: Access, diagnosis_id: UUID) -> RowMapping:
    row = (
        (
            await access.conn.execute(
                text(f"{DIAGNOSES} AND d.id = :id"), {**visible(access), "id": diagnosis_id}
            )
        )
        .mappings()
        .one_or_none()
    )
    if row is None:
        raise not_found()
    return row


@router.get("/diagnoses")
async def list_diagnoses(
    access: Reader,
    limit: Limit = 50,
    cursor: Cursor = None,
    computer_id: UUID | None = None,
    alert_id: UUID | None = None,
) -> Page[Diagnosis]:
    """Newest first."""
    rows = (
        await access.conn.execute(
            text(
                f"""
                {DIAGNOSES}
                    AND (CAST(:computer AS uuid) IS NULL OR d.computer_id = :computer)
                    AND (CAST(:alert AS uuid) IS NULL OR d.alert_id = :alert)
                    AND (CAST(:cursor AS uuid) IS NULL OR d.id < :cursor)
                ORDER BY d.id DESC LIMIT :limit
                """
            ),
            {
                **visible(access),
                "computer": computer_id,
                "alert": alert_id,
                "cursor": cursor,
                "limit": limit + 1,
            },
        )
    ).all()
    page, next_cursor = cut(rows, limit, "id")
    return Page(items=[_view(r._mapping) for r in page], next_cursor=next_cursor)


@router.get("/diagnoses/{diagnosis_id}")
async def get_diagnosis(diagnosis_id: UUID, access: Reader) -> DiagnosisDetail:
    row = await _load(access, diagnosis_id)
    steps = await access.conn.execute(
        text(
            "SELECT seq, tool_name, arguments, result, outcome, duration_ms "
            "FROM diagnosis_steps WHERE diagnosis_id = :id ORDER BY seq"
        ),
        {"id": diagnosis_id},
    )
    proposals = await access.conn.execute(
        text(
            f"{REQUESTS} AND r.mcp_session_id = "  # noqa: S608 - fixed text
            "(SELECT id FROM mcp_sessions WHERE diagnosis_id = :id) ORDER BY r.id"
        ),
        {**visible(access), "id": diagnosis_id},
    )
    return DiagnosisDetail(
        **_view(row).model_dump(),
        report=row["report"],
        steps=[DiagnosisStep(**step, evidence_id=f"E{step['seq']}") for step in steps.mappings()],
        proposals=[ActionRequest(**request_view(p, access)) for p in proposals.mappings()],
        input_tokens=row["input_tokens"],
        output_tokens=row["output_tokens"],
        prompt_version=row["prompt_version"],
    )


@router.get("/diagnoses/{diagnosis_id}/sent-data")
async def get_sent_data(diagnosis_id: UUID, access: Manager) -> list[SentRecord]:
    """Exactly what left the platform for this diagnosis."""
    await _load(access, diagnosis_id)
    rows = await access.conn.execute(
        text(
            """
            SELECT seq, created_at, provider, configured_model, reported_model, outcome,
                blocked_rule, payload
            FROM ai_egress_records WHERE diagnosis_id = :id ORDER BY seq
            """
        ),
        {"id": diagnosis_id},
    )
    return [SentRecord(**row) for row in rows.mappings()]
