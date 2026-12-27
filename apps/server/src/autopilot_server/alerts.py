"""Alert rules: when an alert opens and when it ends.

The worker evaluates every rule each minute. All state is in the database, so a
restarted worker neither loses nor repeats an alert. People can acknowledge an
alert but not close it, because its status should always describe the computer.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

from autopilot_process_catalog import CATALOG
from sqlalchemy import RowMapping, text
from sqlalchemy.ext.asyncio import AsyncConnection

from autopilot_server.monitoring import hold_settings

METRICS = ("cpu_percent", "memory_percent", "disk_max_percent")
# Services whose "stopped" state means something is wrong.
SERVICES = tuple(key for key, entry in CATALOG.items() if entry.should_run_on)
Resolution = Literal["recovered", "rule_changed", "monitoring_off", "computer_retired"]
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
# Agents need a moment to notice that monitoring is back on.
RESUME_GRACE = timedelta(minutes=2)
SNAPSHOT_FIELDS = (
    "name",
    "metric",
    "threshold",
    "recovery_threshold",
    "service_key",
    "duration_minutes",
    "severity",
)


@dataclass(frozen=True)
class Window:
    """Readings from the rule's duration, plus two minutes for late arrivals."""

    count: int
    lowest: float | None
    latest: float | None


NOTHING = Window(0, None, None)


def over_limit(rule: Mapping[str, Any], window: Window, active: bool) -> bool:
    """Whether a metric alert should be open now."""
    if window.latest is None or window.lowest is None:
        # Silence is not recovery.
        return active
    enough = window.count >= rule["duration_minutes"] - 1
    if enough and window.lowest >= rule["threshold"]:
        return True
    return active and window.latest >= float(rule["recovery_threshold"])


def opened_at(hours: Mapping[str, Mapping[str, str]], zone: str, now: datetime) -> datetime | None:
    """When the lab opened today, or None while it is closed."""
    if not hours:
        return datetime.min.replace(tzinfo=UTC)
    local = now.astimezone(ZoneInfo(zone))
    today = hours.get(DAYS[local.weekday()])
    if today is None or not today["opens"] <= f"{local:%H:%M}" < today["closes"]:
        return None
    hour, minute = map(int, today["opens"].split(":"))
    return local.replace(hour=hour, minute=minute, second=0, microsecond=0)


def is_offline(
    computer: Mapping[str, Any],
    minutes: int,
    active: bool,
    now: datetime,
    resumed: datetime | None,
) -> bool:
    """Whether an offline alert should be open now."""
    limit = now - timedelta(minutes=minutes)
    silent_since: datetime = computer["last_seen_at"]
    if active or silent_since >= limit:
        return silent_since < limit
    opened = opened_at(computer["operating_hours"], computer["timezone"], now)
    if opened is None:
        return False
    # Silence from before the lab opened or during a pause does not count.
    since = max(silent_since, opened, resumed + RESUME_GRACE if resumed else silent_since)
    return since < limit


async def _windows(conn: AsyncConnection, metric: str, minutes: int) -> dict[UUID, Window]:
    if metric not in METRICS:
        raise ValueError("unknown metric")
    rows = await conn.execute(
        text(
            f"""
            SELECT computer_id, count({metric}) AS readings, min({metric}) AS lowest,
                (array_agg({metric} ORDER BY ts DESC) FILTER (WHERE {metric} IS NOT NULL))[1]
                    AS latest
            FROM metric_samples
            WHERE ts > now() - make_interval(mins => :minutes) AND ts <= now()
            GROUP BY computer_id
            """  # noqa: S608 - checked against the fixed list above
        ),
        {"minutes": minutes + 2},
    )
    return {r.computer_id: Window(r.readings, r.lowest, r.latest) for r in rows}


async def resolve(
    conn: AsyncConnection,
    resolution: Resolution,
    *,
    computer_id: UUID | None = None,
    rule_id: UUID | None = None,
) -> None:
    """End the active alerts of a computer, a rule or the whole organization."""
    await conn.execute(
        text(
            """
            UPDATE alerts SET status = 'resolved', resolved_at = now(), resolution = :resolution
            WHERE status <> 'resolved'
                AND (CAST(:computer AS uuid) IS NULL OR computer_id = :computer)
                AND (CAST(:rule AS uuid) IS NULL OR rule_id = :rule)
            """
        ),
        {"resolution": resolution, "computer": computer_id, "rule": rule_id},
    )


async def evaluate_alerts(conn: AsyncConnection, org_id: UUID) -> None:
    """Open, update and resolve alerts. The caller has set the organization."""
    settings = await hold_settings(conn, org_id)
    if settings is None or not settings.monitoring_enabled:
        return
    await conn.execute(
        text("UPDATE organizations SET alerts_checked_at = now() WHERE id = :org"), {"org": org_id}
    )
    now: datetime = (await conn.execute(text("SELECT now()"))).scalar_one()
    resumed: datetime | None = await conn.scalar(
        text("SELECT max(ended_at) FROM monitoring_pauses")
    )
    rules = {
        row["id"]: row
        for row in (
            await conn.execute(
                text("SELECT * FROM alert_rules WHERE enabled AND archived_at IS NULL")
            )
        ).mappings()
    }
    computers = {
        row["id"]: row
        for row in (
            await conn.execute(
                text(
                    """
                    SELECT c.id, c.lab_id, c.last_seen_at, l.timezone, l.operating_hours
                    FROM computers c JOIN labs l ON l.id = c.lab_id WHERE c.status = 'active'
                    """
                )
            )
        ).mappings()
    }
    stopped = {
        (row.computer_id, row.kind.removesuffix("_stopped")): row.opened_at
        for row in await conn.execute(
            text(
                "SELECT computer_id, kind, opened_at FROM health_findings "
                "WHERE resolved_at IS NULL AND kind LIKE '%\\_stopped'"
            )
        )
    }
    active = {
        (row.computer_id, row.rule_id): row.id
        for row in await conn.execute(
            text("SELECT id, computer_id, rule_id FROM alerts WHERE status <> 'resolved'")
        )
    }
    cache: dict[tuple[str, int], dict[UUID, Window]] = {}
    opened, updated, ended = [], [], []

    async def check(rule: RowMapping, computer: RowMapping) -> tuple[bool, float | None]:
        is_active = (computer["id"], rule["id"]) in active
        minutes = rule["duration_minutes"]
        if rule["metric"] == "offline":
            return is_offline(dict(computer), minutes, is_active, now, resumed), None
        if rule["metric"] == "service_down":
            since = stopped.get((computer["id"], rule["service_key"]))
            limit = now - timedelta(minutes=minutes)
            return since is not None and (is_active or since <= limit), None
        key = (rule["metric"], minutes)
        if key not in cache:
            cache[key] = await _windows(conn, *key)
        window = cache[key].get(computer["id"], NOTHING)
        return over_limit(dict(rule), window, is_active), window.latest

    kept = set()
    for rule in rules.values():
        snapshot = json.dumps({name: rule[name] for name in SNAPSHOT_FIELDS})
        for computer in computers.values():
            if rule["lab_id"] not in (None, computer["lab_id"]):
                continue
            pair = (computer["id"], rule["id"])
            wrong, value = await check(rule, computer)
            if wrong and pair not in active:
                opened.append(
                    {
                        "org": org_id,
                        "computer": computer["id"],
                        "rule": rule["id"],
                        "severity": rule["severity"],
                        "snapshot": snapshot,
                        "value": value,
                    }
                )
            elif wrong:
                updated.append({"id": active[pair], "value": value})
            elif pair in active:
                ended.append({"id": active[pair], "resolution": "recovered"})
            kept.add(pair)
    ended += [
        {
            "id": alert_id,
            "resolution": "rule_changed" if pair[0] in computers else "computer_retired",
        }
        for pair, alert_id in active.items()
        if pair not in kept
    ]
    if opened:
        await conn.execute(
            text(
                """
                INSERT INTO alerts (org_id, computer_id, rule_id, severity, rule_snapshot,
                    trigger_value, last_value)
                VALUES (:org, :computer, :rule, :severity, CAST(:snapshot AS jsonb), :value, :value)
                ON CONFLICT (computer_id, rule_id) WHERE status <> 'resolved' DO NOTHING
                """
            ),
            opened,
        )
    if updated:
        await conn.execute(
            text("UPDATE alerts SET last_value = COALESCE(:value, last_value) WHERE id = :id"),
            updated,
        )
    if ended:
        await conn.execute(
            text(
                "UPDATE alerts SET status = 'resolved', resolved_at = now(), "
                "resolution = :resolution WHERE id = :id AND status <> 'resolved'"
            ),
            ended,
        )
