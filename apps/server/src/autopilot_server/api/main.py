import asyncio
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from http import HTTPStatus
from uuid import uuid4

import structlog
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.exceptions import HTTPException

from autopilot_server import __version__
from autopilot_server.config import Settings
from autopilot_server.db.engine import create_engine
from autopilot_server.logging import configure_logging

log = structlog.stdlib.get_logger(__name__)
_REQUEST_ID = re.compile(r"[A-Za-z0-9-]{8,64}")
READY_TIMEOUT_SECONDS = 3


def problem(request: Request, status: int, code: str, **extra: object) -> JSONResponse:
    """Build an RFC 9457 error, as defined in docs/API_CONTRACTS.md."""
    return JSONResponse(
        {
            "type": "about:blank",
            "title": HTTPStatus(status).phrase,
            "status": status,
            "code": code,
            "request_id": getattr(request.state, "request_id", None),
            **extra,
        },
        status_code=status,
        media_type="application/problem+json",
    )


async def database_ready(engine: AsyncEngine) -> bool:
    try:
        async with asyncio.timeout(READY_TIMEOUT_SECONDS):
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
    except Exception as error:
        # Only the type: connection errors can include host and user names.
        log.warning("database_not_ready", error_type=type(error).__name__)
        return False
    return True


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    configure_logging(settings.log_level)
    engine = create_engine(settings)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await engine.dispose()

    show_docs = settings.app_env == "development"
    app = FastAPI(
        title="AI Lab Autopilot API",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs" if show_docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if show_docs else None,
    )

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        supplied = request.headers.get("x-request-id", "")
        request_id = supplied if _REQUEST_ID.fullmatch(supplied) else str(uuid4())
        request.state.request_id = request_id
        started = time.perf_counter()
        with structlog.contextvars.bound_contextvars(request_id=request_id):
            try:
                response = await call_next(request)
            except Exception:
                log.exception("unhandled_error")
                response = problem(request, 500, "internal_error")
            log.info(
                "request",
                method=request.method,
                path=request.url.path,
                status=response.status_code,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
            )
        response.headers["X-Request-ID"] = request_id
        return response

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, error: HTTPException) -> JSONResponse:
        code = HTTPStatus(error.status_code).name.lower()
        response = problem(request, error.status_code, code)
        response.headers.update(error.headers or {})
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
        # Leave out submitted values, which may be secret.
        fields = [{"loc": e["loc"], "message": e["msg"]} for e in error.errors()]
        return problem(request, 422, "validation_failed", errors=fields)

    @app.get("/healthz", tags=["health"])
    async def healthz() -> dict[str, str]:
        """The process is running. Does not check dependencies."""
        return {"status": "ok", "version": __version__}

    @app.get("/readyz", tags=["health"])
    async def readyz(response: Response) -> dict[str, str]:
        """The process can serve traffic, including its database."""
        if await database_ready(engine):
            return {"status": "ready", "database": "ok"}
        response.status_code = 503
        return {"status": "not_ready", "database": "unavailable"}

    return app
