from http import HTTPStatus

from fastapi import Request
from fastapi.responses import JSONResponse


class ApiError(Exception):
    def __init__(
        self, status: int, code: str, detail: str, headers: dict[str, str] | None = None
    ) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.detail = detail
        self.headers = headers


def not_found() -> ApiError:
    # Also used for resources outside the caller's scope, to avoid confirming they exist.
    return ApiError(404, "not_found", "This item does not exist, or you cannot access it.")


def permission_denied() -> ApiError:
    return ApiError(403, "permission_denied", "Your role does not allow this.")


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
