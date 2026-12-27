"""Detects abnormal conditions from stored metrics, using fixed rules and no AI.

`judge` decides and `evaluate_organization` applies the decision. Late uploads
fill in charts but never raise a finding, because only the last minutes count.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID

from autopilot_contracts.ai import Health
from autopilot_process_catalog import CATALOG
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from autopilot_server.monitoring import hold_settings

Severity = Literal["warning", "critical"]
# Readings arrive up to two minutes late, so 12 minutes hold about 10 of them.
WINDOW_MINUTES = 12
MIN_SAMPLES = 9
SNAPSHOT_FRESH_MINUTES = 15
CONFLICT_HOURS = 24


@dataclass(frozen=True)
class Rule:
    metric: Literal["cpu", "memory", "disk"]
    warning: float
    critical: float | None
    # Lower than the warning, so a value near the limit does not flicker.
    recovery: float


@dataclass(frozen=True)
class Condition:
    title: str
    explanation: str
    steps: tuple[str, ...]
    rule: Rule | None = None


CONDITIONS: Mapping[str, Condition] = {
    "cpu_high": Condition(
        "Processor busy",
        "The processor was at least 90% busy for about 10 minutes.",
        (
            "Check whether an antivirus scan or a system update is running, and let it finish.",
            "Restart the computer when nobody is using it.",
            "If it happens every day, check what starts automatically and test for malware.",
        ),
        Rule("cpu", 90, None, 80),
    ),
    "memory_high": Condition(
        "Memory nearly full",
        "At least 90% of memory was in use for about 10 minutes.",
        (
            "Close unused programs, or restart the computer when nobody is using it.",
            "If it happens often, compare the installed memory with what the lab's software needs.",
        ),
        Rule("memory", 90, 97, 85),
    ),
    "disk_full": Condition(
        "Drive nearly full",
        "A drive is at least 90% full. Updates and programs can fail when space runs out.",
        (
            "Empty the recycle bin and use the operating system's own disk cleanup tool.",
            "Move large course files to shared storage.",
            "Check whether old user profiles can be removed under your college's policy.",
        ),
        Rule("disk", 90, 95, 85),
    ),
    "antimalware_engine_stopped": Condition(
        "Antivirus engine stopped",
        "The operating system's antivirus engine is installed but not running.",
        (
            "Check whether another antivirus product is installed. Then this is normal.",
            "Otherwise open the security settings and turn protection back on.",
        ),
    ),
    "print_spooler_stopped": Condition(
        "Print service stopped",
        "The print service is not running, so nobody can print from this computer.",
        (
            "Restart the computer, or start the Print Spooler service.",
            "If it stops again, remove stuck print jobs and check the printer driver.",
        ),
    ),
    "identity_conflict": Condition(
        "Identity used by another computer",
        "A different computer used this computer's monitoring identity in the last 24 hours. "
        "Its data was refused.",
        (
            "Check whether this computer's disk was copied to others after enrollment.",
            "Enroll each copy again with its own enrollment token.",
            "If you replaced the mainboard, retire this record and enroll the computer again.",
            "If neither applies, retire this record, because its credential may be stolen.",
        ),
    ),
}


# Wording of the rule-based report. The egress gate knows these sentences by heart.
SUMMARIES: Mapping[Health, str] = {
    "healthy": "No problems were found.",
    "warning": "Something needs attention.",
    "critical": "This computer needs attention soon.",
    "offline": "The computer is offline, so its current condition is unknown.",
    "switched_off": "The computer was switched off normally, so there are no current readings.",
    "unchecked": "The automatic checks are delayed, so new problems may be missing.",
    "waiting": "There is not enough recent data to judge this computer.",
    "monitoring_off": "Monitoring is off for this organization.",
}
LIMITS: Mapping[str, str] = {
    "rules": "Only fixed rules were used. They cannot see faults inside programs.",
    "monitoring_off": "Monitoring is off, so the readings are not current.",
    "offline": "The computer is not reporting. It may be off or disconnected.",
    "switched_off": "The computer or its agent was shut down normally. Its readings are older.",
    "coverage": "Readings cover about {}% of the period. The computer may have been off.",
    "processes": "System process data is not available for this computer.",
}


@dataclass(frozen=True)
class Window:
    """Readings from the last WINDOW_MINUTES."""

    count: int
    lowest: float | None
    latest: float | None


def judge(rule: Rule, window: Window, current: Severity | None) -> Severity | None:
    """Return the severity that should be open now, or None for no finding."""
    if window.latest is None:
        # Silence is not recovery.
        return current
    sustained = window.lowest if window.count >= MIN_SAMPLES and window.lowest is not None else 0.0
    is_critical = rule.critical is not None and window.latest >= rule.critical
    if rule.critical is not None and sustained >= rule.critical:
        return "critical"
    if sustained >= rule.warning or (current and window.latest >= rule.recovery):
        return "critical" if current == "critical" and is_critical else "warning"
    return None


def stopped_process(os_family: str, reading: Mapping[str, Any]) -> str | None:
    entry = CATALOG.get(reading["process_key"])
    if entry and reading["state"] == "stopped" and os_family in entry.should_run_on:
        return f"{entry.key}_stopped"
    return None


@dataclass(frozen=True)
class Finding:
    severity: Severity
    value: float | None = None


def assess(row: Mapping[str, Any], current: Mapping[str, Severity]) -> dict[str, Finding]:
    """Everything that is wrong with one computer now."""
    found: dict[str, Finding] = {}
    for kind, condition in CONDITIONS.items():
        if (rule := condition.rule) is None:
            continue
        window = Window(*(row[f"{rule.metric}_{part}"] for part in ("count", "lowest", "latest")))
        if severity := judge(rule, window, current.get(kind)):
            found[kind] = Finding(severity, window.latest)
    if row["conflict"]:
        found["identity_conflict"] = Finding("critical")
    if row["processes"] is not None:
        if row["processes_fresh"]:
            for reading in row["processes"]:
                if kind_ := stopped_process(row["os_family"], reading):
                    found[kind_] = Finding("warning")
        else:
            found |= {k: Finding(s) for k, s in current.items() if k.endswith("_stopped")}
    return found


def _window_columns(metric: str, column: str) -> str:
    return (
        f"count({column}) AS {metric}_count, min({column}) AS {metric}_lowest, "
        f"(array_agg({column} ORDER BY ts DESC) FILTER (WHERE {column} IS NOT NULL))[1] "
        f"AS {metric}_latest"
    )


_STATE = f"""
    SELECT c.id, c.os_family,
        COALESCE(c.identity_conflict_at > now() - make_interval(hours => {CONFLICT_HOURS}), false)
            AS conflict,
        s.data AS processes,
        s.received_at > now() - make_interval(mins => {SNAPSHOT_FRESH_MINUTES}) AS processes_fresh,
        COALESCE(m.cpu_count, 0) AS cpu_count, m.cpu_lowest, m.cpu_latest,
        COALESCE(m.memory_count, 0) AS memory_count, m.memory_lowest, m.memory_latest,
        COALESCE(m.disk_count, 0) AS disk_count, m.disk_lowest, m.disk_latest
    FROM computers c
    LEFT JOIN computer_snapshots s ON s.computer_id = c.id AND s.kind = 'system_processes'
    LEFT JOIN (
        SELECT computer_id, {_window_columns("cpu", "cpu_percent")},
            {_window_columns("memory", "memory_percent")},
            {_window_columns("disk", "disk_max_percent")}
        FROM metric_samples
        WHERE ts > now() - make_interval(mins => {WINDOW_MINUTES}) AND ts <= now()
        GROUP BY computer_id
    ) m ON m.computer_id = c.id
    WHERE c.status = 'active'
"""  # noqa: S608 - built from the constants above


async def evaluate_organization(conn: AsyncConnection, org_id: UUID) -> None:
    """Open, update and resolve findings. The caller has set the organization."""
    settings = await hold_settings(conn, org_id)
    if settings is None or not settings.monitoring_enabled:
        return
    await conn.execute(
        text("UPDATE organizations SET health_checked_at = now() WHERE id = :org"), {"org": org_id}
    )
    findings: dict[UUID, dict[str, Any]] = {}
    for row in await conn.execute(
        text(
            "SELECT id, computer_id, kind, severity FROM health_findings WHERE resolved_at IS NULL"
        )
    ):
        findings.setdefault(row.computer_id, {})[row.kind] = row
    opened, updated, resolved = [], [], []
    for computer in (await conn.execute(text(_STATE))).mappings():
        current = findings.get(computer["id"], {})
        wanted = assess(dict(computer), {kind: row.severity for kind, row in current.items()})
        for kind, finding in wanted.items():
            values = {"severity": finding.severity, "value": finding.value}
            if kind in current:
                updated.append({"id": current[kind].id, **values})
            else:
                opened.append({"org": org_id, "computer": computer["id"], "kind": kind, **values})
        resolved += [{"id": row.id} for kind, row in current.items() if kind not in wanted]
    if opened:
        await conn.execute(
            text(
                """
                INSERT INTO health_findings (org_id, computer_id, kind, severity, value)
                VALUES (:org, :computer, :kind, :severity, :value)
                ON CONFLICT (computer_id, kind) WHERE resolved_at IS NULL DO NOTHING
                """
            ),
            opened,
        )
    if updated:
        await conn.execute(
            text(
                "UPDATE health_findings SET severity = :severity, value = COALESCE(:value, value) "
                "WHERE id = :id"
            ),
            updated,
        )
    if resolved:
        await conn.execute(
            text("UPDATE health_findings SET resolved_at = now() WHERE id = :id"), resolved
        )
