"""Real-transport tests for kaizen.http.HttpClient.

Drives the underlying httpx.Client through MockTransport so err.data
preservation is exercised end-to-end instead of being faked at the test
boundary.
"""

from __future__ import annotations

import json

import httpx
import pytest

from kaizen.errors import KaizenAuthError, KaizenError, KaizenRateLimitError
from kaizen.http import HttpClient
from kaizen.services.akuma import AkumaClient


def _make_client_with_transport(transport: httpx.MockTransport) -> HttpClient:
    client = HttpClient(base_url="https://example.test", api_key="k")
    client._client = httpx.Client(transport=transport, timeout=5.0)
    return client


def test_http_client_preserves_structured_error_data():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            422,
            headers={"X-Request-ID": "req-query-1"},
            json={"error": "bad sql", "sql": "select *", "warnings": ["blocked"]},
        )

    client = _make_client_with_transport(httpx.MockTransport(handler))
    with pytest.raises(KaizenError) as exc_info:
        client.post("/v1/akuma/queries/interactive", {})

    error = exc_info.value
    assert error.status == 422
    assert error.request_id == "req-query-1"
    assert error.data == {
        "error": "bad sql",
        "sql": "select *",
        "warnings": ["blocked"],
    }


def test_akuma_query_interactive_surfaces_non_2xx_error():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/akuma/queries/interactive"
        return httpx.Response(
            422,
            headers={"X-Request-ID": "req-query-1"},
            json={"error": "bad sql", "sql": "select *"},
        )

    http_client = _make_client_with_transport(httpx.MockTransport(handler))
    client = AkumaClient(http_client)

    with pytest.raises(KaizenError) as exc_info:
        client.query_interactive(dialect="postgres", prompt="show one row")

    error = exc_info.value
    assert error.status == 422
    assert error.request_id == "req-query-1"
    assert error.data == {
        "error": "bad sql",
        "sql": "select *",
    }


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b"null", None),
        (b"[]", []),
        (b'"bad response"', "bad response"),
    ],
)
def test_akuma_query_interactive_preserves_malformed_top_level_body(body, expected):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/akuma/queries/interactive"
        return httpx.Response(
            200,
            content=body,
            headers={"Content-Type": "application/json"},
        )

    http_client = _make_client_with_transport(httpx.MockTransport(handler))
    client = AkumaClient(http_client)

    with pytest.raises(KaizenError) as exc_info:
        client.query_interactive(dialect="postgres", prompt="show one row")

    error = exc_info.value
    assert error.code == "INVALID_RESPONSE"
    assert error.data == {"response": expected}


def test_http_client_preserves_typed_429_body_on_err_data():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/enzan/pricing/refresh"
        return httpx.Response(
            429,
            json={
                "status": "dropped",
                "triggeredBy": "33333333-3333-3333-3333-333333333333",
            },
        )

    client = _make_client_with_transport(httpx.MockTransport(handler))
    with pytest.raises(KaizenRateLimitError) as exc_info:
        client.post("/v1/enzan/pricing/refresh", {})
    assert exc_info.value.status == 429
    assert exc_info.value.data == {
        "status": "dropped",
        "triggeredBy": "33333333-3333-3333-3333-333333333333",
    }


def test_http_client_preserves_typed_409_body_on_err_data():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"status": "stale"})

    client = _make_client_with_transport(httpx.MockTransport(handler))
    with pytest.raises(KaizenError) as exc_info:
        client.post("/v1/enzan/pricing/offers", {"gpu": {}})
    assert exc_info.value.status == 409
    assert exc_info.value.data == {"status": "stale"}


def test_http_client_throws_auth_error_on_401():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "bad key"})

    client = _make_client_with_transport(httpx.MockTransport(handler))
    with pytest.raises(KaizenAuthError) as exc_info:
        client.get("/x")
    assert exc_info.value.data == {"error": "bad key"}


def test_http_client_returns_decoded_body_on_2xx():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"hello": "world"})

    client = _make_client_with_transport(httpx.MockTransport(handler))
    assert client.get("/x") == {"hello": "world"}


@pytest.mark.parametrize(("status", "body"), [
    (204, b""), (200, b'{"error":"not deleted"}'), (200, b""), (204, b" "),
])
def test_akuma_delete_tenant_policy_requires_empty_204(status, body):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "DELETE"
        assert request.url.raw_path == b"/v1/akuma/sources/s%25/tenant-policy"
        return httpx.Response(status, content=body)

    http = _make_client_with_transport(httpx.MockTransport(handler))
    try:
        client = AkumaClient(http)
        if status == 204 and not body:
            assert client.delete_tenant_policy("s%") is None
        else:
            with pytest.raises(KaizenError) as exc:
                client.delete_tenant_policy("s%")
            assert exc.value.code == "INVALID_RESPONSE"
    finally:
        http.close()


def test_http_client_handles_non_json_4xx_body_without_clobbering_data():
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            content=b"plain text error",
            headers={"Content-Type": "text/plain"},
        )

    client = _make_client_with_transport(httpx.MockTransport(handler))
    with pytest.raises(KaizenError) as exc_info:
        client.get("/x")
    assert exc_info.value.status == 400
    assert exc_info.value.data == {"error": "plain text error"}
    assert json.dumps(exc_info.value.data)


@pytest.mark.parametrize("code", [
    "token_not_found", "token_not_eligible", "source_mismatch", "target_unverified",
    "binding_changed", "recipe_invalid", "definition_changed", "idempotency_key_reused",
    "already_saved", "active_limit_reached", "history_limit_reached", "version_not_found",
    "definition_superseded", "definition_not_found", None,
])
def test_akuma_metric_codes_stay_in_error_data(code):
    not_found = {"token_not_found", "version_not_found", "definition_not_found"}
    status = 503 if code is None else (404 if code in not_found else 409)
    body = {"error": "fixed text", "request_id": "req"}
    if code is not None:
        body["code"] = code

    def handler(_request):
        return httpx.Response(status, json=body)

    http = _make_client_with_transport(httpx.MockTransport(handler))
    try:
        with pytest.raises(KaizenError) as caught:
            AkumaClient(http).list_metric_definitions("source")
        assert caught.value.status == status
        assert caught.value.code is None
        assert caught.value.data == body
        assert ("code" in caught.value.data) is (code is not None)
    finally:
        http.close()
