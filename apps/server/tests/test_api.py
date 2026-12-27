from collections.abc import Iterator

import pytest
from autopilot_server.api.main import create_app
from autopilot_server.config import ApiSettings
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import PostgresDsn


def make_app(env: str = "test") -> FastAPI:
    # Port 1 refuses connections, so these tests need no database.
    return create_app(
        ApiSettings.model_validate(
            {
                "app_env": env,
                "database_url": PostgresDsn("postgresql://u:secret@127.0.0.1:1/x"),
                "app_secret_key": "x" * 32,
                "token_signing_secret": "x" * 32,
                "mcp_service_secret": "x" * 32,
                "worker_service_secret": "x" * 32,
                "trusted_proxies": [],
                "api_surface": "public",
            }
        )
    )


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(make_app()) as test_client:
        yield test_client


def test_healthz_does_not_need_the_database(client: TestClient) -> None:
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_readyz_reports_database_outage_without_details(client: TestClient) -> None:
    response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"status": "not_ready", "database": "unavailable"}


def test_request_id_is_kept_when_valid_and_replaced_when_not(client: TestClient) -> None:
    kept = client.get("/healthz", headers={"X-Request-ID": "abcd-1234"})
    replaced = client.get("/healthz", headers={"X-Request-ID": "bad id!"})
    assert kept.headers["X-Request-ID"] == "abcd-1234"
    assert replaced.headers["X-Request-ID"] != "bad id!"


def test_errors_use_problem_json(client: TestClient) -> None:
    response = client.get("/missing")
    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "not_found"
    assert response.json()["request_id"] == response.headers["X-Request-ID"]


def test_unhandled_errors_do_not_leak_details() -> None:
    app = make_app()

    @app.get("/boom")
    async def boom() -> None:
        raise RuntimeError("secret detail")

    with TestClient(app) as client:
        response = client.get("/boom")
    assert response.status_code == 500
    assert response.json()["code"] == "internal_error"
    assert "secret" not in response.text


def test_validation_errors_do_not_echo_input() -> None:
    app = make_app()

    @app.get("/items/{number}")
    async def item(number: int) -> int:
        return number

    with TestClient(app) as client:
        response = client.get("/items/hunter2")
    assert response.status_code == 422
    assert response.json()["code"] == "validation_failed"
    assert "hunter2" not in response.text


@pytest.mark.parametrize(("env", "status"), [("development", 200), ("production", 404)])
def test_api_docs_are_development_only(env: str, status: int) -> None:
    with TestClient(make_app(env)) as client:
        assert client.get("/docs").status_code == status
        assert client.get("/openapi.json").status_code == status
