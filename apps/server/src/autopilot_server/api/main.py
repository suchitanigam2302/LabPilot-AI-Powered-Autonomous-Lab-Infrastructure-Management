import asyncio
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from http import HTTPStatus
from uuid import uuid4

import structlog
from autopilot_contracts import MAX_BODY_BYTES
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import AsyncEngine
from starlette.exceptions import HTTPException
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from autopilot_server import __version__
from autopilot_server.api import (
    agent,
    ai,
    alerts,
    auth,
    computers,
    dashboard,
    diagnoses,
    internal,
    labs,
    maintenance,
    mcp_sessions,
    members,
    monitoring,
    orgs,
    support,
)
from autopilot_server.api.deps import SAFE_METHODS, Public
from autopilot_server.api.errors import ApiError, problem
from autopilot_server.config import ApiSettings
from autopilot_server.db.engine import create_engine
from autopilot_server.error_reports import ErrorReporter
from autopilot_server.logging import configure_logging
from autopilot_server.security import BrowserMark, SecretBox
from autopilot_server.throttle import SLOW_SECONDS, TooManyAttempts
from autopilot_server.tokens import TokenSigner

log = structlog.stdlib.get_logger(__name__)
_REQUEST_ID = re.compile(r"[A-Za-z0-9-]{8,64}")
READY_TIMEOUT_SECONDS = 3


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


def create_app(settings: ApiSettings | None = None) -> FastAPI:
    settings = settings or ApiSettings()
    configure_logging(settings.log_level)
    engine = create_engine(settings)
    errors = ErrorReporter("api")

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        reporting = asyncio.create_task(errors.run(engine))
        yield
        reporting.cancel()
        await asyncio.gather(reporting, return_exceptions=True)
        await errors.flush(engine)
        await engine.dispose()

    show_docs = settings.app_env == "development"
    app = FastAPI(
        title="AI Lab Autopilot API",
        version=__version__,
        lifespan=lifespan,
        docs_url="/docs" if show_docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if show_docs else None,
        # Shorter names in the generated web client.
        generate_unique_id_function=lambda route: (
            f"ai_{route.name}" if route.path.startswith("/ai/") else route.name
        ),
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.secret_box = SecretBox(settings.app_secret_key.get_secret_value())
    app.state.browser_mark = BrowserMark(settings.app_secret_key.get_secret_value())
    app.state.token_signer = TokenSigner(settings.token_signing_secret.get_secret_value())
    app.state.agent_limiter = agent.RequestLimiter(agent.REQUESTS_PER_MINUTE)
    app.state.ai_limiter = agent.RequestLimiter(ai.REQUESTS_PER_MINUTE)
    allowed_origins = frozenset(settings.web_origins)

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        supplied = request.headers.get("x-request-id", "")
        request_id = supplied if _REQUEST_ID.fullmatch(supplied) else str(uuid4())
        request.state.request_id = request_id
        started = time.perf_counter()
        with structlog.contextvars.bound_contextvars(request_id=request_id):
            response: Response
            try:
                size = request.headers.get("content-length", "0")
                if "transfer-encoding" in request.headers:
                    response = problem(request, 411, "length_required")
                elif not size.isdecimal() or int(size) > MAX_BODY_BYTES:
                    # Checked before reading, so a large body never fills memory.
                    response = problem(request, 413, "request_too_large")
                elif (
                    request.method not in SAFE_METHODS
                    # Programs, not browsers. These routes never accept cookies.
                    and not request.url.path.startswith(("/agent/", "/ai/", "/internal/"))
                    and request.headers.get("origin") not in allowed_origins
                ):
                    # Applied here so that no route can forget it, including sign-in.
                    response = problem(request, 403, "origin_not_allowed")
                else:
                    response = await call_next(request)
            except Exception as error:
                log.exception("unhandled_error")
                errors.add(error, request_id)
                response = problem(request, 500, "internal_error")
            log.info(
                "request",
                method=request.method,
                path=request.url.path,
                status=response.status_code,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
            )
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        return response

    if settings.trusted_proxies:
        # Added last, so it runs first and everything else sees the real address.
        app.add_middleware(
            ProxyHeadersMiddleware, trusted_hosts=[str(n) for n in settings.trusted_proxies]
        )

    @app.exception_handler(PoolTimeout)
    async def busy(request: Request, error: PoolTimeout) -> JSONResponse:
        log.warning("connection_pool_full")
        errors.add(error, request.state.request_id)
        response = problem(request, 503, "busy", detail="The server is busy. Try again shortly.")
        response.headers["Retry-After"] = "5"
        return response

    @app.exception_handler(TooManyAttempts)
    async def too_many_attempts(request: Request, error: TooManyAttempts) -> JSONResponse:
        wait = "a few seconds" if error.retry_after <= SLOW_SECONDS else "a few minutes"
        detail = f"Too many attempts. Wait {wait} and try again."
        response = problem(request, 429, "rate_limited", detail=detail)
        response.headers["Retry-After"] = str(error.retry_after)
        return response

    @app.exception_handler(ApiError)
    async def api_error(request: Request, error: ApiError) -> JSONResponse:
        response = problem(request, error.status, error.code, detail=error.detail)
        response.headers.update(error.headers or {})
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

    @app.get("/healthz", tags=["health"], dependencies=[Public])
    async def healthz() -> dict[str, str]:
        """The process is running. Does not check dependencies."""
        return {"status": "ok", "version": __version__}

    @app.get("/readyz", tags=["health"], dependencies=[Public])
    async def readyz(response: Response) -> dict[str, str]:
        """The process can serve traffic, including its database."""
        if await database_ready(engine):
            return {"status": "ready", "database": "ok"}
        response.status_code = 503
        return {"status": "not_ready", "database": "unavailable"}

    public = (
        auth,
        orgs,
        members,
        monitoring,
        labs,
        computers,
        dashboard,
        alerts,
        diagnoses,
        maintenance,
        mcp_sessions,
        support,
        agent,
    )
    if settings.api_surface != "internal":
        for module in public:
            app.include_router(module.router)
    if settings.api_surface != "public":
        for router in (internal.router, ai.router, internal.worker_router):
            app.include_router(router)
    return app
