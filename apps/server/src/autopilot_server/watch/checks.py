"""Decides from a few totals whether the platform is well."""

from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

WORKER_SECONDS = 5 * 60
JOB_SECONDS = 10 * 60
EVALUATION_SECONDS = 5 * 60
BACKUP_SECONDS = 26 * 3600
ERRORS = 5
FAILED_JOBS = 3
SILENT_COMPUTERS = 10
SILENT_SHARE = 0.5
SPACE_SHARE = 0.8
DISK_FREE_SHARE = 0.1
GB = 1024**3


@dataclass(frozen=True)
class Status:
    """The answer of platform_status(). None: it never happened, or there is nothing."""

    worker_seconds: float | None
    backup_seconds: float | None
    api_errors: int
    worker_errors: int
    job_seconds: float | None
    failed_jobs: int
    evaluation_seconds: float | None
    computers: int
    silent: int
    silent_organizations: int
    database_bytes: int


DATABASE_CHECKS = frozenset(
    {"worker", "backup", "errors", "jobs", "failed_jobs", "evaluation", "agents", "space"}
)
TITLES: Mapping[str, str] = {
    "api": "The API does not answer",
    "database": "The database does not answer",
    "worker": "The worker has stopped",
    "backup": "There is no recent backup",
    "errors": "Unexpected errors",
    "jobs": "Work is waiting too long",
    "failed_jobs": "Background jobs fail",
    "evaluation": "Computers are not being checked",
    "agents": "Many computers went silent together",
    "space": "The database is almost full",
    "disk": "The server's disk is almost full",
}


async def read_status(conn: AsyncConnection) -> Status:
    row = (await conn.execute(text("SELECT * FROM platform_status()"))).mappings().one()
    return Status(**{f.name: row[f.name] for f in fields(Status)})


def ago(seconds: float | None) -> str:
    if seconds is None:
        return "never"
    minutes = int(seconds // 60)
    return f"{minutes} minutes ago" if minutes < 120 else f"{minutes // 60} hours ago"


def database_problems(
    status: Status, *, expect_backups: bool = False, size_limit_gb: float | None = None
) -> dict[str, str]:
    """What is wrong, with one line of detail. Contains totals only, never a name."""
    found: dict[str, str] = {}
    if status.worker_seconds is None or status.worker_seconds > WORKER_SECONDS:
        found["worker"] = (
            f"Last sign of life: {ago(status.worker_seconds)}. No alerts or emails until it runs."
        )
    if expect_backups and (status.backup_seconds is None or status.backup_seconds > BACKUP_SECONDS):
        found["backup"] = f"Last one: {ago(status.backup_seconds)}."
    if status.api_errors + status.worker_errors >= ERRORS:
        found["errors"] = (
            f"{status.api_errors} in the API and {status.worker_errors} in the worker "
            "within 15 minutes."
        )
    if status.job_seconds is not None and status.job_seconds > JOB_SECONDS:
        found["jobs"] = f"The oldest job was due {ago(status.job_seconds)}."
    if status.failed_jobs >= FAILED_JOBS:
        found["failed_jobs"] = f"{status.failed_jobs} were given up within an hour."
    if status.evaluation_seconds is not None and status.evaluation_seconds > EVALUATION_SECONDS:
        found["evaluation"] = (
            f"At least one organization was last checked {ago(status.evaluation_seconds)}."
        )
    if (
        status.silent >= SILENT_COMPUTERS
        and status.silent >= SILENT_SHARE * status.computers
    ):  # fmt: skip
        found["agents"] = (
            f"{status.silent} of {status.computers}, in {status.silent_organizations} "
            "organization(s). If it is only one, its own network or power is the likely cause."
        )
    if size_limit_gb and status.database_bytes >= SPACE_SHARE * size_limit_gb * GB:
        found["space"] = f"{status.database_bytes / GB:.1f} of {size_limit_gb:g} GB are used."
    return found


def disk_problems(free: int, total: int) -> dict[str, str]:
    if free >= DISK_FREE_SHARE * total:
        return {}
    return {"disk": f"{free / GB:.1f} of {total / GB:.0f} GB are free."}


@dataclass
class _Problem:
    detail: str
    bad: int = 0
    good: int = 0
    told_at: datetime | None = None


@dataclass(frozen=True)
class News:
    started: dict[str, str] = field(default_factory=dict)
    continuing: dict[str, str] = field(default_factory=dict)
    ended: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return bool(self.started or self.continuing or self.ended)


class Tracker:
    """Turns repeated checks into few messages."""

    # One bad moment, such as a restart, is not worth an email.
    ROUNDS_TO_START = 2
    ROUNDS_TO_END = 5
    REMIND = timedelta(hours=24)

    def __init__(self) -> None:
        self._problems: dict[str, _Problem] = {}

    def update(self, found: Mapping[str, str], unknown: frozenset[str] = frozenset()) -> None:
        """`unknown` could not be checked, so it neither starts nor ends."""
        for key, detail in found.items():
            problem = self._problems.setdefault(key, _Problem(detail))
            problem.detail = detail
            problem.bad += 1
            problem.good = 0
        for key in self._problems.keys() - found.keys() - unknown:
            if self._problems[key].told_at is None:
                del self._problems[key]
            else:
                self._problems[key].good += 1

    @property
    def open(self) -> bool:
        return bool(self._problems)

    def news(self, now: datetime) -> News:
        news = News()
        for key, problem in self._problems.items():
            if problem.told_at is None:
                if problem.bad >= self.ROUNDS_TO_START:
                    news.started[key] = problem.detail
            elif problem.good >= self.ROUNDS_TO_END:
                news.ended.append(key)
            elif not problem.good and now - problem.told_at >= self.REMIND:
                news.continuing[key] = problem.detail
        return news

    def told(self, news: News, now: datetime) -> None:
        """Call only after the message was delivered. Otherwise it is tried again."""
        for key in (*news.started, *news.continuing):
            self._problems[key].told_at = now
        for key in news.ended:
            del self._problems[key]
