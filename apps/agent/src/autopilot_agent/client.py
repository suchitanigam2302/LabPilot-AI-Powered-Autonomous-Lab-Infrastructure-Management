"""HTTPS requests to the server. The agent never accepts connections."""

import json
import urllib.error
import urllib.request
from http.client import HTTPException
from typing import Any
from urllib.parse import urlsplit

from autopilot_contracts import FINGERPRINT_HEADER
from pydantic import BaseModel

from autopilot_agent import __version__

TIMEOUT_SECONDS = 15
MAX_RESPONSE_BYTES = 256 * 1024
LOOPBACK = {"localhost", "127.0.0.1", "::1"}


class Unavailable(Exception):
    """The server could not be reached or is busy. Try again later."""


class Refused(Exception):
    """The server understood the request and said no."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(f"{detail} ({code})")
        self.status = status
        self.code = code


def check_url(url: str) -> str:
    """Accept only HTTPS, so credentials and readings are always encrypted."""
    parts = urlsplit(url)
    local = parts.scheme == "http" and parts.hostname in LOOPBACK
    if not (parts.scheme == "https" or local) or not parts.hostname:
        raise ValueError("The server address must start with https://")
    if "@" in parts.netloc or parts.query or parts.fragment or parts.path.strip("/"):
        raise ValueError("Give only the server's address, for example https://lab.example.com")
    return f"{parts.scheme}://{parts.netloc}"


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        # Following one could send the credential to another server.
        return None


class Client:
    def __init__(self, server_url: str, fingerprint: str, credential: str | None = None) -> None:
        self._base = check_url(server_url)
        self._headers = {
            "Content-Type": "application/json",
            "User-Agent": f"autopilot-agent/{__version__}",
            FINGERPRINT_HEADER: fingerprint,
        }
        if credential:
            self._headers["Authorization"] = f"Bearer {credential}"
        # Certificates are checked against the operating system's trusted list.
        self._opener = urllib.request.build_opener(_NoRedirects)

    def post[Reply: BaseModel](
        self,
        path: str,
        body: BaseModel,
        reply: type[Reply],
        timeout: float = TIMEOUT_SECONDS,
    ) -> Reply:
        request = urllib.request.Request(  # noqa: S310 - check_url allows only http(s)
            f"{self._base}/agent/v1{path}",
            data=body.model_dump_json().encode(),
            headers=self._headers,
            method="POST",
        )
        try:
            with self._opener.open(request, timeout=timeout) as response:
                return reply.model_validate_json(response.read(MAX_RESPONSE_BYTES))
        except urllib.error.HTTPError as error:
            with error:
                raise self._explain(error) from None
        except (OSError, HTTPException, ValueError) as error:
            # Includes replies that are not ours, such as a Wi-Fi sign-in page.
            raise Unavailable(type(error).__name__) from None

    @staticmethod
    def _explain(error: urllib.error.HTTPError) -> Exception:
        try:
            problem = json.loads(error.read(MAX_RESPONSE_BYTES))
            code, detail = str(problem["code"]), str(problem.get("detail", "Refused"))
        except (OSError, HTTPException, ValueError, KeyError, TypeError):
            # A proxy answered instead of our server, so this decides nothing.
            return Unavailable(f"HTTP {error.code}")
        if error.code == 429 or error.code >= 500:
            return Unavailable(code)
        return Refused(error.code, code, detail)
