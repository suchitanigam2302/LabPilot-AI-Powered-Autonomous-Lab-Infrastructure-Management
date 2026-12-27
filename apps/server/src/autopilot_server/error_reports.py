"""Counts unexpected errors for the platform team, without any personal data.

Only the type of an error and its place in our code are kept. Its message stays in the
log, because it can contain names, addresses or other data.
"""

import asyncio
import re
from collections import Counter
from types import TracebackType
from typing import Literal

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

log = structlog.stdlib.get_logger(__name__)
FLUSH_SECONDS = 10.0
# During a storm of different errors, the first ones are enough.
MOST_KINDS = 100
_REFERENCE = re.compile(r"[A-Za-z0-9-]{1,64}")


def place_of(trace: TracebackType | None) -> str:
    """The innermost line of our own code."""
    place = "unknown"
    while trace is not None:
        module = str(trace.tb_frame.f_globals.get("__name__", ""))
        if module.startswith("autopilot_"):
            place = f"{module}:{trace.tb_lineno}"
        trace = trace.tb_next
    return place[:200]


class ErrorReporter:
    """Collects in memory and writes at intervals, so errors never cost a request time."""

    def __init__(self, component: Literal["api", "worker"]) -> None:
        self._component = component
        self._counts: Counter[tuple[str, str]] = Counter()
        self._references: dict[tuple[str, str], str] = {}

    def add(self, error: BaseException, reference: str) -> None:
        key = (type(error).__name__[:100], place_of(error.__traceback__))
        if key not in self._counts and len(self._counts) >= MOST_KINDS:
            return
        self._counts[key] += 1
        if _REFERENCE.fullmatch(reference):
            self._references[key] = reference

    async def flush(self, engine: AsyncEngine) -> None:
        if not self._counts:
            return
        counts, references = self._counts, self._references
        self._counts, self._references = Counter(), {}
        rows = [
            {
                "component": self._component,
                "kind": kind,
                "place": place,
                "count": count,
                "reference": references.get((kind, place)),
            }
            # Always in the same order, so two processes cannot block each other.
            for (kind, place), count in sorted(counts.items())
        ]
        try:
            async with engine.begin() as conn:
                await conn.execute(
                    text(
                        """
                        INSERT INTO error_reports AS e
                            (component, kind, place, period, count, last_reference)
                        VALUES (:component, :kind, :place,
                            date_bin('5 minutes', now(), '2000-01-01Z'), :count, :reference)
                        ON CONFLICT (period, component, kind, place) DO UPDATE
                            SET count = e.count + excluded.count,
                                last_reference = excluded.last_reference
                        """
                    ),
                    rows,
                )
        except BaseException as error:
            # Kept for the next attempt, for example while the database is down.
            self._counts.update(counts)
            self._references = references | self._references
            if not isinstance(error, Exception):
                raise
            log.warning("error_reports_not_saved", error_type=type(error).__name__)

    async def run(self, engine: AsyncEngine) -> None:
        while True:
            await asyncio.sleep(FLUSH_SECONDS)
            await self.flush(engine)
