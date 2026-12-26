from collections.abc import Sequence
from typing import Annotated, Any
from uuid import UUID

from fastapi import Query

Limit = Annotated[int, Query(ge=1, le=200)]
# IDs are time-ordered, so the last ID of a page is a stable cursor.
Cursor = Annotated[UUID | None, Query()]


def cut(rows: Sequence[Any], limit: int, key: str) -> tuple[Sequence[Any], str | None]:
    """Split off the extra row fetched to detect a next page."""
    if len(rows) <= limit:
        return rows, None
    return rows[:limit], str(getattr(rows[limit - 1], key))
