"""The egress gate: the only code that may talk to the AI provider.

Nothing reaches the provider unless this module built it from typed values, and
unless every text in it is one that we wrote ourselves. A value it does not
recognize stops the diagnosis. What is sent is saved first.
"""

import asyncio
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, get_args
from uuid import UUID

import structlog
from autopilot_action_catalog import CATALOG as ACTIONS
from autopilot_action_catalog import REFUSAL_CODES, RESULT_CODES
from autopilot_contracts import ai
from autopilot_contracts.ai import AiAction, AiAlert, Out, Symptom
from autopilot_process_catalog import CATALOG as PROCESSES
from google import genai
from google.genai import errors, types
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from autopilot_server.authz import Role
from autopilot_server.config import WorkerSettings
from autopilot_server.db.context import set_organization
from autopilot_server.health import CONDITIONS, LIMITS, SUMMARIES
from autopilot_server.sanitizer import sanitize
from autopilot_server.worker import prompt

log = structlog.stdlib.get_logger(__name__)
SCHEMA_VERSION = 1
MAX_RESULT_BYTES = 16 * 1024
MAX_OUTPUT_TOKENS = 8192
REQUEST_SECONDS = 45
RETRY_SECONDS = (1.0, 3.0, 8.0)
MODEL_STEPS = frozenset({"thought", "function_call", "model_output"})


class Blocked(Exception):
    """Something unexpected was about to be sent. Holds where, never what."""

    def __init__(self, rule: str) -> None:
        super().__init__("egress_blocked")
        self.rule = rule[:200]


class Stopped(Exception):
    """The diagnosis may no longer send anything."""


class ModelError(Exception):
    """The provider failed. The code is safe to show."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


# --- What may be said ---


def _known_texts() -> frozenset[str]:
    known: set[str] = set()
    for choices in (
        ai.OsFamily,
        ai.Metric,
        ai.Window,
        ai.Risk,
        ai.Health,
        ai.RequestStatus,
        ai.BlockedBy,
        ai.AlertMetric,
        ai.AlertStatus,
        ai.AlertSeverity,
        ai.Symptom,
    ):
        known |= set(get_args(choices))
    known |= {"person", "ai", "stopped", "disabled", "not_installed", *Role}
    known |= {*RESULT_CODES, *REFUSAL_CODES, "maintenance_off", "action_off"}
    known |= {"computer_retired", "computer_reinstalled"}
    for kind, condition in CONDITIONS.items():
        known |= {kind, condition.title, condition.explanation, *condition.steps}
    for entry in PROCESSES.values():
        known |= {entry.key, entry.title}
    for action in ACTIONS.values():
        known |= {action.key, action.title, action.effect, *action.result_metrics}
    known |= {*SUMMARIES.values(), *LIMITS.values(), ai.AiProposal.model_fields["note"].default}
    return frozenset(known)


KNOWN_TEXTS = _known_texts()
KNOWN_SHAPES = tuple(
    re.compile(pattern)
    for pattern in (
        # Product and major version, as the AI API shortens them.
        r"Windows (10|11|Server \d{4})",
        r"(Ubuntu|Debian GNU/Linux|Fedora Linux|Linux Mint|openSUSE Leap|Rocky Linux|AlmaLinux)"
        r" \d{1,2}",
        r"system|data_\d{1,2}",
        re.escape(LIMITS["coverage"]).replace(r"\{\}", r"\d{1,3}"),
    )
)
# A second, independent check of everything we wrote.
FORBIDDEN = {
    "email address": re.compile(r"[\w.+-]+@[\w-]+\.\w"),
    "IPv4 address": re.compile(r"\b\d{1,3}(\.\d{1,3}){3}\b"),
    "IPv6 address": re.compile(r"\b[0-9a-f]{1,4}(:[0-9a-f]{0,4}){3,7}\b", re.I),
    "MAC address": re.compile(r"\b[0-9a-f]{2}([:-][0-9a-f]{2}){5}\b", re.I),
    "ID": re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-", re.I),
    "web address": re.compile(r"https?:|www\.", re.I),
    "file path": re.compile(r"[a-z]:\\|\\\\\w|/(home|users|etc|var|usr)/", re.I),
}


def _known_text(value: str) -> bool:
    return value in KNOWN_TEXTS or any(shape.fullmatch(value) for shape in KNOWN_SHAPES)


def reduce(value: Any, path: str) -> Any:
    """Copy a tool result without IDs, refusing any text that is not one of ours."""
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        if not _known_text(value):
            raise Blocked(f"unknown text in {path}")
        return value
    if isinstance(value, AiAction):
        # Taken from our own catalog instead of from the reply.
        action = ACTIONS.get(value.action_key)
        if action is None:
            raise Blocked(f"unknown action in {path}")
        fields = {n: getattr(value, n) for n in ("action_key", "title", "effect", "risk")}
        return {
            **{name: reduce(v, f"{path}.{name}") for name, v in fields.items()},
            "approved_by": reduce(value.approved_by, f"{path}.approved_by"),
            "params_schema": action.params.model_json_schema(),
        }
    if isinstance(value, BaseModel):
        return {
            name: reduce(getattr(value, name), f"{path}.{name}")
            for name in type(value).model_fields
            if not isinstance(getattr(value, name), UUID)
        }
    if isinstance(value, list):
        return [reduce(item, f"{path}[]") for item in value]
    if isinstance(value, dict):
        return {reduce(k, f"{path} key"): reduce(v, f"{path} value") for k, v in value.items()}
    raise Blocked(f"unexpected type in {path}")


def _scan(content: str, path: str) -> None:
    for name, pattern in FORBIDDEN.items():
        if pattern.search(content):
            raise Blocked(f"{name} in {path}")


class Conversation:
    """Everything said so far. Our side can be added only through the checks above."""

    def __init__(self) -> None:
        self._steps: list[dict[str, Any]] = []

    def _say(self, content: str) -> None:
        self._steps.append({"type": "user_input", "content": [{"type": "text", "text": content}]})

    def open(
        self,
        symptom: Symptom,
        description: str | None,
        alert: AiAlert | None,
        names: Iterable[str],
    ) -> None:
        if symptom not in get_args(Symptom):
            raise Blocked("unknown symptom")
        opening: dict[str, Any] = {"reported_symptom": symptom}
        if description is not None:
            # What a person confirmed must still be clean by today's names and word list.
            if sanitize(description, names) != description:
                raise Blocked("the description is not clean")
            opening["technician_description"] = description
        if alert is not None:
            opening["alert"] = reduce(alert, "alert")
        content = json.dumps(opening)
        _scan(content, "opening")
        self._say(content)

    def ask(self, fixed_text: str) -> None:
        if fixed_text not in prompt.FIXED_TEXTS:
            raise Blocked("unknown instruction")
        self._say(fixed_text)

    def add_reply(self, steps: list[dict[str, Any]]) -> None:
        """The model's own steps go back unchanged. The provider wrote them."""
        self._steps += steps

    def add_result(self, call_id: str, tool: str, seq: int, result: Out) -> dict[str, Any]:
        """Add a tool result. Returns what was added."""
        content = {"evidence_id": f"E{seq}", "data": reduce(result, tool)}
        encoded = json.dumps(content)
        if len(encoded) > MAX_RESULT_BYTES:
            return self.add_error(call_id, tool, "result_too_large")
        _scan(encoded, tool)
        self._result(call_id, tool, encoded)
        return content

    def add_error(self, call_id: str, tool: str, code: str) -> dict[str, Any]:
        if not re.fullmatch(r"[a-z_]{1,50}", code):
            raise Blocked("unknown error code")
        self._result(call_id, tool, json.dumps({"error": code}), is_error=True)
        return {"error": code}

    def _result(self, call_id: str, tool: str, encoded: str, is_error: bool = False) -> None:
        self._steps.append(
            {
                "type": "function_result",
                "call_id": call_id,
                "name": tool,
                "result": [{"type": "text", "text": encoded}],
                "is_error": is_error,
            }
        )

    def payload(self, model: str, *, report: bool) -> dict[str, Any]:
        """The complete request. The provider keeps nothing between requests."""
        request: dict[str, Any] = {
            "model": model,
            "store": False,
            "system_instruction": prompt.SYSTEM,
            "input": list(self._steps),
            "generation_config": {
                "thinking_level": "medium",
                "max_output_tokens": MAX_OUTPUT_TOKENS,
            },
        }
        if report:
            request["response_format"] = {
                "type": "text",
                "mime_type": "application/json",
                "schema": prompt.REPORT_SCHEMA,
            }
        else:
            request["tools"] = prompt.declarations()
        return request


# --- Providers ---


@dataclass(frozen=True)
class Call:
    id: str
    name: str
    arguments: Mapping[str, Any]


@dataclass(frozen=True)
class Reply:
    steps: list[dict[str, Any]]
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    model: str | None = None
    calls: list[Call] = field(init=False)

    def __post_init__(self) -> None:
        if any(step.get("type") not in MODEL_STEPS for step in self.steps):
            raise ModelError("provider_unexpected_reply")
        if "\\u0000" in json.dumps(self.steps):
            # PostgreSQL cannot store it, so the record of the next request would fail.
            raise ModelError("provider_unexpected_reply")
        calls = [
            Call(step["id"], step["name"], step.get("arguments") or {})
            for step in self.steps
            if step["type"] == "function_call"
        ]
        object.__setattr__(self, "calls", calls)


class Provider(Protocol):
    name: Literal["gemini", "fake"]
    model: str

    async def create(self, payload: dict[str, Any]) -> Reply: ...


class Gemini:
    name: Literal["gemini", "fake"] = "gemini"

    def __init__(self, settings: WorkerSettings, base_url: str | None = None) -> None:
        self.model = settings.gemini_model
        self._client = genai.Client(
            api_key=settings.gemini_api_key.get_secret_value(),
            vertexai=False,
            http_options=types.HttpOptions(
                base_url=base_url,
                timeout=REQUEST_SECONDS * 1000,
                # Retried below, where the diagnosis's own time limit applies.
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )

    async def create(self, payload: dict[str, Any]) -> Reply:
        for wait in (*RETRY_SECONDS, None):
            try:
                found = await self._client.aio.interactions.create(
                    **payload, automatic_continuation=False
                )
                break
            except Exception as error:
                code = _error_code(error)
                # The message may quote the request, so only its type is logged.
                log.warning("provider_error", error_type=type(error).__name__, code=code)
                if code != "provider_unavailable" or wait is None:
                    raise ModelError(code) from None
                await asyncio.sleep(wait)
        if found.status not in ("completed", "requires_action"):
            raise ModelError("provider_unexpected_reply")
        usage = found.usage
        return Reply(
            steps=[
                step.model_dump(mode="json", by_alias=True, exclude_unset=True)
                for step in found.steps or []
            ],
            text=found.output_text or "",
            input_tokens=(usage.total_input_tokens or 0) if usage else 0,
            output_tokens=(usage.total_output_tokens or 0) if usage else 0,
            model=str(found.model)[:100] if found.model else None,
        )


def _error_code(error: Exception) -> str:
    status = getattr(error, "status_code", None) or getattr(error, "code", None)
    if status == 429:
        return "provider_unavailable"
    if isinstance(status, int) and 400 <= status < 500:
        return "provider_refused"
    if isinstance(status, int) or isinstance(error, errors.APIError | TimeoutError | OSError):
        return "provider_unavailable"
    module = type(error).__module__
    if module.startswith(("httpx", "httpcore")) or "Connection" in type(error).__name__:
        return "provider_unavailable"
    return "provider_unexpected_reply"


# --- Sending ---


class Gate:
    """Checks the switches, saves the request, then sends it."""

    def __init__(
        self, engine: AsyncEngine, provider: Provider, org_id: UUID, diagnosis_id: UUID
    ) -> None:
        self._engine = engine
        self._provider = provider
        self._org_id = org_id
        self._diagnosis_id = diagnosis_id
        self._seq = 0

    async def _record(self, payload: dict[str, Any] | None, blocked_rule: str | None) -> UUID:
        self._seq += 1
        async with self._engine.begin() as conn:
            await set_organization(conn, self._org_id)
            # Both off switches also end the diagnosis itself. This lock makes them wait for
            # the record, and makes the record wait for them, so nothing follows an "off".
            allowed = await conn.scalar(
                text(
                    """
                    SELECT 1 FROM diagnoses d JOIN organizations o ON o.id = d.org_id
                    WHERE d.id = :id AND d.status = 'running' AND o.status = 'active'
                        AND o.ai_diagnosis_enabled AND o.monitoring_enabled FOR SHARE OF d
                    """
                ),
                {"id": self._diagnosis_id},
            )
            if not allowed and blocked_rule is None:
                raise Stopped
            record: UUID = (
                await conn.execute(
                    text(
                        """
                        INSERT INTO ai_egress_records (org_id, diagnosis_id, seq, payload,
                            schema_version, provider, configured_model, outcome, blocked_rule)
                        VALUES (:org, :id, :seq, CAST(:payload AS jsonb), :schema, :provider,
                            :model, :outcome, :rule)
                        RETURNING id
                        """
                    ),
                    {
                        "org": self._org_id,
                        "id": self._diagnosis_id,
                        "seq": self._seq,
                        "payload": json.dumps(payload) if payload else None,
                        "schema": SCHEMA_VERSION,
                        "provider": self._provider.name,
                        "model": self._provider.model,
                        "outcome": "blocked" if blocked_rule else "sent",
                        "rule": blocked_rule,
                    },
                )
            ).scalar_one()
        return record

    async def record_blocked(self, blocked: Blocked) -> None:
        await self._record(None, blocked.rule)

    async def send(self, conversation: Conversation, *, report: bool = False) -> Reply:
        payload = conversation.payload(self._provider.model, report=report)
        record = await self._record(payload, None)
        reply = await self._provider.create(payload)
        if reply.model:
            async with self._engine.begin() as conn:
                await set_organization(conn, self._org_id)
                await conn.execute(
                    text("UPDATE ai_egress_records SET reported_model = :m WHERE id = :id"),
                    {"m": reply.model, "id": record},
                )
        return reply
