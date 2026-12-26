"""AI diagnoses: their states, report format and off switch, shared by the API and the worker."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

StopCode = Literal["ai_disabled", "monitoring_disabled", "computer_retired"]
QUEUE = "ai"
JOB = "diagnosis.run"
# A diagnosis nobody picked up by then is about the past.
MAX_WAIT_MINUTES = 15

# The model's own words. Control characters could disguise text on the page.
Line = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=400, pattern=r"^[^\x00-\x1f\x7f]*$"
    ),
]
EvidenceId = Annotated[str, Field(pattern=r"^E[1-9][0-9]?$")]


class Part(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Evidence(Part):
    id: EvidenceId
    finding: Line


class ProbableCause(Part):
    cause: Line
    confidence: Literal["low", "medium", "high"]
    evidence_ids: Annotated[list[EvidenceId], Field(min_length=1, max_length=10)]


class ModelReport(Part):
    """What the model writes. It is an opinion until a person checks it."""

    summary: Annotated[Line, Field(max_length=500)]
    probable_causes: Annotated[list[ProbableCause], Field(max_length=5)]
    evidence: Annotated[list[Evidence], Field(max_length=15)]
    recommendations: Annotated[list[Line], Field(max_length=6)]
    limitations: Annotated[list[Line], Field(max_length=6)]


async def stop_diagnoses(
    conn: AsyncConnection, code: StopCode, *, computer_id: UUID | None = None
) -> int:
    """End diagnoses that wait or run. The worker notices before its next request."""
    rows = await conn.execute(
        text(
            """
            UPDATE diagnoses SET status = 'failed', failure_code = :code, finished_at = now()
            WHERE status IN ('queued', 'running')
                AND (CAST(:computer AS uuid) IS NULL OR computer_id = :computer)
            RETURNING id
            """
        ),
        {"code": code, "computer": computer_id},
    )
    return len(rows.all())
