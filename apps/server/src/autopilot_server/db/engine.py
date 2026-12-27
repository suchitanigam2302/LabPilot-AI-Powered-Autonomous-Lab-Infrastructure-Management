from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from autopilot_server.config import Settings


def create_engine(settings: Settings) -> AsyncEngine:
    url = str(settings.database_url).replace("postgresql://", "postgresql+asyncpg://", 1)
    return create_async_engine(
        url,
        pool_pre_ping=True,
        pool_size=min(5, settings.database_connections),
        max_overflow=max(0, settings.database_connections - 5),
        pool_timeout=5,
        # Never echo parameter values, which may hold personal data, in errors.
        hide_parameters=True,
        connect_args={"timeout": 5},
    )
