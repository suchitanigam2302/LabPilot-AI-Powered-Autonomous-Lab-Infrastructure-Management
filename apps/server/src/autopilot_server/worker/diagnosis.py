"""Runs one AI diagnosis: the model asks, this process decides and calls the MCP server.

The model has no connection to anything. It can only name one of the tools in
`prompt.TOOLS`, and every request to it passes the egress gate.
"""

import asyncio
import json
import time
from contextlib import AsyncExitStack
from typing import Any, Protocol
from uuid import UUID

import httpx2
import structlog
from autopilot_contracts.ai import AiAlert, AiAlerts, Out
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from pydantic import ValidationError
from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncEngine

from autopilot_server import audit
from autopilot_server.config import WorkerSettings
from autopilot_server.db.context import set_organization
from autopilot_server.db.jobs import Job
from autopilot_server.diagnoses import MAX_WAIT_MINUTES, ModelReport
from autopilot_server.worker import prompt
from autopilot_server.worker.egress import (
    Blocked,
    Call,
    Conversation,
    Gate,
    Gemini,
    ModelError,
    Provider,
    Stopped,
)
from autopilot_server.worker.fake_model import FakeModel

log = structlog.stdlib.get_logger(__name__)
MAX_ROUNDS = 8
MAX_CALLS = 20
TIME_LIMIT_SECONDS = 120
TOOL_SECONDS = 15
# These end a diagnosis. Any other failed call is only reported to the model.
FATAL = frozenset({"ai_disabled", "monitoring_disabled", "invalid_token", "mfa_setup_required"})
# Codes the MCP server uses. Anything else becomes "tool_failed".
TOOL_CODES = FATAL | {
    "not_found",
    "maintenance_disabled",
    "executor_not_installed",
    "action_not_supported",
    "invalid_params",
    "validation_failed",
    "proposal_limit_reached",
    "permission_denied",
    "insufficient_scope",
    "rate_limited",
    "temporarily_unavailable",
}
SYSTEM = audit.Actor("system", role="worker")


class Failed(Exception):
    """The diagnosis ends without a report. The code is shown to people."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ToolError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Tools(Protocol):
    """A connection to the MCP server for one diagnosis."""

    async def names(self) -> set[str]: ...

    async def call(self, name: str, arguments: dict[str, Any]) -> Any: ...


class McpTools:
    def __init__(self, client: Client) -> None:
        self._client = client

    async def names(self) -> set[str]:
        return {tool.name for tool in (await self._client.list_tools()).tools}

    async def call(self, name: str, arguments: dict[str, Any]) -> Any:
        result = await self._client.call_tool(name, arguments)
        if result.is_error:
            first = result.content[0] if result.content else None
            code = str(getattr(first, "text", "")).partition(":")[0]
            raise ToolError(code if code in TOOL_CODES else "tool_failed")
        return result.structured_content


class Runner:
    def __init__(
        self,
        settings: WorkerSettings,
        provider: Provider | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self.settings = settings
        self._transport = transport
        self._provider = provider
        if provider is None and settings.diagnosis_ready:
            self._provider = FakeModel() if settings.ai_provider == "fake" else Gemini(settings)

    async def handle(self, engine: AsyncEngine, job: Job) -> None:
        if job.org_id is None:
            raise ValueError("job without an organization")
        diagnosis_id = UUID(job.payload["diagnosis_id"])
        diagnosis = await self._start(engine, job.org_id, diagnosis_id)
        if diagnosis is None:
            return
        report: ModelReport | None = None
        code: str | None = None
        run = _Diagnosis(self, engine, diagnosis)
        try:
            if self._provider is None:
                raise Failed("ai_not_configured")
            async with asyncio.timeout(TIME_LIMIT_SECONDS):
                report = await run.work(self._provider)
        except Stopped:
            return  # Whoever stopped it already recorded why.
        except Blocked as blocked:
            code = "egress_blocked"
            log.error("egress_blocked", diagnosis_id=str(diagnosis_id), rule=blocked.rule)
            await run.record_blocked(blocked)
        except (Failed, ModelError) as error:
            code = error.code
        except TimeoutError:
            code = "timed_out"
        except Exception as error:
            # Only the type: a message could hold data.
            log.error(
                "diagnosis_failed",
                diagnosis_id=str(diagnosis_id),
                error_type=type(error).__name__,
            )
            code = "internal_error"
        await run.finish(report, code)

    async def _start(
        self, engine: AsyncEngine, org_id: UUID, diagnosis_id: UUID
    ) -> RowMapping | None:
        """Take a waiting diagnosis. One that a stopped worker left behind has failed."""
        async with engine.begin() as conn:
            await set_organization(conn, org_id)
            row = (
                (
                    await conn.execute(
                        text(
                            """
                            SELECT d.*, d.created_at < now() - make_interval(mins => :wait) AS late,
                                o.ai_diagnosis_enabled AND o.monitoring_enabled
                                    AND o.status = 'active' AS allowed
                            FROM diagnoses d JOIN organizations o ON o.id = d.org_id
                            WHERE d.id = :id FOR UPDATE OF d
                            """
                        ),
                        {"id": diagnosis_id, "wait": MAX_WAIT_MINUTES},
                    )
                )
                .mappings()
                .one_or_none()
            )
            if row is None or row["status"] in ("completed", "failed"):
                return None
            code = None
            if row["status"] == "running":
                code = "interrupted"
            elif row["late"]:
                code = "waited_too_long"
            elif not row["allowed"]:
                code = "ai_disabled"
            if code:
                await conn.execute(
                    text(
                        "UPDATE diagnoses SET status = 'failed', failure_code = :code, "
                        "finished_at = now() WHERE id = :id"
                    ),
                    {"id": diagnosis_id, "code": code},
                )
                return None
            await conn.execute(
                text(
                    "UPDATE diagnoses SET status = 'running', started_at = now(), "
                    "provider = :provider, model = :model, prompt_version = :prompt WHERE id = :id"
                ),
                {
                    "id": diagnosis_id,
                    "provider": self._provider.name if self._provider else None,
                    "model": self._provider.model if self._provider else None,
                    "prompt": prompt.PROMPT_VERSION,
                },
            )
            return row

    async def connect(self, stack: AsyncExitStack[Any], diagnosis: RowMapping) -> Tools:
        """Get a token for this diagnosis and open the MCP connection."""
        try:
            async with httpx2.AsyncClient(
                transport=self._transport, timeout=TOOL_SECONDS, trust_env=False
            ) as http:
                response = await http.post(
                    f"{self.settings.api_url.rstrip('/')}/internal/v1/diagnoses/"
                    f"{diagnosis['id']}/mcp-token",
                    json={"org_id": str(diagnosis["org_id"])},
                    headers={
                        "Authorization": "Bearer "
                        + self.settings.worker_service_secret.get_secret_value()
                    },
                )
                response.raise_for_status()
                token = response.json()["access_token"]
            client = await stack.enter_async_context(
                httpx2.AsyncClient(
                    transport=self._transport,
                    timeout=TOOL_SECONDS,
                    trust_env=False,
                    headers={"Authorization": f"Bearer {token}"},
                )
            )
            tools = McpTools(
                await stack.enter_async_context(
                    Client(streamable_http_client(self.settings.mcp_url, http_client=client))
                )
            )
            if not prompt.TOOLS.keys() <= await tools.names():
                raise Failed("mcp_unavailable")
        except (Failed, asyncio.CancelledError):
            raise
        except Exception as error:
            log.warning("mcp_connection_failed", error_type=type(error).__name__)
            raise Failed("mcp_unavailable") from None
        return tools


class _Diagnosis:
    def __init__(self, runner: Runner, engine: AsyncEngine, row: RowMapping) -> None:
        self._runner = runner
        self._engine = engine
        self._row = row
        self._gate: Gate | None = None
        self._seq = 0
        self._evidence: set[str] = set()
        self._input_tokens = 0
        self._output_tokens = 0

    async def work(self, provider: Provider) -> ModelReport:
        row = self._row
        self._gate = Gate(self._engine, provider, row["org_id"], row["id"])
        conversation = Conversation()
        problem: Blocked | Stopped | Failed | ModelError | None = None
        async with AsyncExitStack() as stack:
            try:
                tools = await self._runner.connect(stack, row)
                conversation.open(
                    row["symptom"], row["description"], await self._alert(), await self._names()
                )
                await self._collect(conversation, tools)
            except (Blocked, Stopped, Failed, ModelError) as error:
                # Raised after closing, because the MCP client wraps what passes through it.
                problem = error
        if problem:
            raise problem
        return await self._report(conversation)

    async def _collect(self, conversation: Conversation, tools: Tools) -> None:
        for _ in range(MAX_ROUNDS):
            calls = await self._ask(conversation)
            if not calls:
                return
            for call in calls:
                await self._answer(conversation, tools, call)

    async def _ask(self, conversation: Conversation) -> list[Call]:
        assert self._gate is not None  # noqa: S101 - set in work()
        reply = await self._gate.send(conversation)
        self._count(reply.input_tokens, reply.output_tokens)
        conversation.add_reply(reply.steps)
        return reply.calls

    def _count(self, input_tokens: int, output_tokens: int) -> None:
        self._input_tokens += input_tokens
        self._output_tokens += output_tokens

    async def _answer(self, conversation: Conversation, tools: Tools, call: Call) -> None:
        """Run one tool call within the limits and record it."""
        started = time.monotonic()
        self._seq += 1
        tool = prompt.TOOLS.get(call.name)
        outcome = "ok"
        arguments: dict[str, Any] | None = None
        # Names the model invented never go into our records or back to it.
        name = call.name if tool else "unknown_tool"
        try:
            if tool is None or self._seq > MAX_CALLS:
                raise PermissionError
            given = tool.arguments.model_validate(dict(call.arguments))
            arguments = given.model_dump(mode="json")
            async with asyncio.timeout(TOOL_SECONDS):
                raw = await tools.call(
                    call.name, {"computer_id": str(self._row["computer_id"]), **arguments}
                )
            result: Out = tool.result.model_validate(raw)
        except PermissionError:
            outcome = "blocked"
            answer = conversation.add_error(call.id, name, "not_allowed")
        except ValidationError:
            outcome = "blocked" if arguments is None else "error"
            code = "invalid_params" if arguments is None else "tool_failed"
            answer = conversation.add_error(call.id, name, code)
        except ToolError as error:
            if error.code in FATAL:
                raise Failed(error.code) from None
            outcome = "error"
            answer = conversation.add_error(call.id, name, error.code)
        except TimeoutError:
            outcome = "error"
            answer = conversation.add_error(call.id, name, "timed_out")
        else:
            answer = conversation.add_result(call.id, name, self._seq, result)
            if "error" in answer:
                outcome = "error"
            elif tool.is_evidence:
                self._evidence.add(f"E{self._seq}")
        await self._record_step(name, arguments, answer, outcome, time.monotonic() - started)

    async def _record_step(
        self,
        name: str,
        arguments: dict[str, Any] | None,
        result: dict[str, Any],
        outcome: str,
        seconds: float,
    ) -> None:
        async with self._engine.begin() as conn:
            await set_organization(conn, self._row["org_id"])
            await conn.execute(
                text(
                    """
                    INSERT INTO diagnosis_steps (org_id, diagnosis_id, seq, tool_name, arguments,
                        result, outcome, duration_ms)
                    VALUES (:org, :id, :seq, :name, CAST(:arguments AS jsonb),
                        CAST(:result AS jsonb), :outcome, :ms)
                    """
                ),
                {
                    "org": self._row["org_id"],
                    "id": self._row["id"],
                    "seq": self._seq,
                    "name": name,
                    "arguments": json.dumps(arguments) if arguments is not None else None,
                    "result": json.dumps(result.get("data", result)),
                    "outcome": outcome,
                    "ms": round(seconds * 1000),
                },
            )

    async def _report(self, conversation: Conversation) -> ModelReport:
        """Ask for the report in a separate request without tools, and check it."""
        assert self._gate is not None  # noqa: S101 - set in work()
        for request in (prompt.REPORT_REQUEST, prompt.REPAIR_REQUEST):
            conversation.ask(request)
            reply = await self._gate.send(conversation, report=True)
            self._count(reply.input_tokens, reply.output_tokens)
            if not reply.calls and (report := check_report(reply.text, self._evidence)):
                return report
            conversation.add_reply(
                [step for step in reply.steps if step["type"] != "function_call"]
            )
        raise Failed("invalid_report")

    async def _names(self) -> list[str]:
        """Names this process may read. The API also removed the names of staff."""
        async with self._engine.begin() as conn:
            await set_organization(conn, self._row["org_id"])
            rows = await conn.execute(
                text(
                    """
                    SELECT name FROM organizations WHERE id = :org
                    UNION SELECT name FROM labs UNION SELECT location FROM labs
                    UNION SELECT hostname FROM computers
                    UNION SELECT display_name FROM computers WHERE display_name IS NOT NULL
                    """
                ),
                {"org": self._row["org_id"]},
            )
            return [name for (name,) in rows if name]

    async def _alert(self) -> AiAlert | None:
        if self._row["alert_id"] is None:
            return None
        async with self._engine.begin() as conn:
            await set_organization(conn, self._row["org_id"])
            row = (
                await conn.execute(
                    text(
                        "SELECT id, status, severity, rule_snapshot AS rule, trigger_value, "
                        "last_value, extract(epoch FROM now() - opened_at)::int AS opened, "
                        "extract(epoch FROM now() - resolved_at)::int AS resolved "
                        "FROM alerts WHERE id = :id"
                    ),
                    {"id": self._row["alert_id"]},
                )
            ).one()
        return AiAlerts.model_validate(
            {
                "alerts": [
                    {
                        "alert_id": row.id,
                        "status": row.status,
                        "severity": row.severity,
                        **{
                            name: row.rule[name]
                            for name in ("metric", "threshold", "service_key", "duration_minutes")
                        },
                        "trigger_value": row.trigger_value,
                        "last_value": row.last_value,
                        "opened_seconds_ago": row.opened,
                        "resolved_seconds_ago": row.resolved,
                    }
                ]
            }
        ).alerts[0]

    async def record_blocked(self, blocked: Blocked) -> None:
        if self._gate is not None:
            await self._gate.record_blocked(blocked)
        async with self._engine.begin() as conn:
            await set_organization(conn, self._row["org_id"])
            await audit.record(
                conn,
                SYSTEM,
                "diagnosis.egress_blocked",
                target_type="computer",
                target_id=self._row["computer_id"],
                data={"diagnosis_id": self._row["id"], "rule": blocked.rule},
            )

    async def finish(self, report: ModelReport | None, code: str | None) -> None:
        async with self._engine.begin() as conn:
            await set_organization(conn, self._row["org_id"])
            changed = await conn.scalar(
                text(
                    """
                    UPDATE diagnoses SET status = :status, report = CAST(:report AS jsonb),
                        failure_code = :code, input_tokens = :input, output_tokens = :output,
                        finished_at = now()
                    WHERE id = :id AND status = 'running' RETURNING id
                    """
                ),
                {
                    "id": self._row["id"],
                    "status": "completed" if report else "failed",
                    "report": report.model_dump_json() if report else None,
                    "code": code,
                    "input": self._input_tokens,
                    "output": self._output_tokens,
                },
            )
            if changed is None:
                return  # Someone stopped it in the meantime.
            await audit.record(
                conn,
                SYSTEM,
                "diagnosis.completed" if report else "diagnosis.failed",
                target_type="computer",
                target_id=self._row["computer_id"],
                data={"diagnosis_id": self._row["id"], "code": code, "tool_calls": self._seq},
            )


def check_report(raw: str, evidence: set[str]) -> ModelReport | None:
    """Accept a report only if all its evidence exists."""
    try:
        report = ModelReport.model_validate_json(raw)
    except ValidationError:
        return None
    cited = {item.id for item in report.evidence}
    if not cited <= evidence:
        return None
    if any(not set(cause.evidence_ids) <= cited for cause in report.probable_causes):
        return None
    return report
