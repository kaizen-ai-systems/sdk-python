from __future__ import annotations

import json
from typing import Any

import httpx

from . import __version__
from ._tenant_session import HandleSession
from .errors import KaizenAuthError, KaizenError, KaizenRateLimitError

SDK_VERSION = __version__


def refuse_redirect(response: httpx.Response) -> None:
    """A response hook. httpx runs it before it reads the Location header, which it
    does even when it follows no redirect. The error holds the status and nothing else
    of the response."""
    if 300 <= response.status_code <= 399:
        raise KaizenError(
            "The API answered with a redirect, and this SDK follows none.", response.status_code
        )


def _members(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    members = dict(pairs)
    if len(members) != len(pairs):
        raise KaizenError(
            "invalid request: two keys of one object have the same name in JSON",
            code="INVALID_REQUEST",
        )
    return members


def as_sent(payload: dict[str, Any]) -> dict[str, Any]:
    """The request as its JSON says it. It is what is sent and what the reply is judged by:
    the caller can change the objects that the payload came from at any time, and not this.

    The keys 1 and "1" are one name in JSON. The API refuses a name that comes twice, and
    a dict would drop one of the two values, so they are refused here.
    """
    sent: dict[str, Any] = json.loads(json.dumps(payload), object_pairs_hook=_members)
    return sent


class HttpClient:
    """HTTP client for Kaizen API requests."""

    def __init__(
        self,
        base_url: str = "https://api.kaizenaisystems.com",
        api_key: str = "",
        timeout: float = 30.0,
    ):
        # The session has the key and the base URL. The requests of the tenant handles
        # go through it, and have a connection pool of their own.
        self.session = HandleSession(base_url, api_key, timeout)
        self.timeout = timeout
        self._client = httpx.Client(
            timeout=self.timeout, follow_redirects=False,
            event_hooks={"response": [refuse_redirect]},
        )

    @property
    def api_key(self) -> str:
        return self.session.api_key

    @property
    def base_url(self) -> str:
        return self.session.base_url

    def set_api_key(self, key: str) -> None:
        self.session.reset(api_key=key)

    def set_base_url(self, url: str) -> None:
        self.session.reset(base_url=url)

    def close(self) -> None:
        self._client.close()
        self.session.close()

    def get(self, path: str) -> Any:
        return self._request("GET", path)

    def post(self, path: str, data: dict[str, Any]) -> Any:
        return self._request("POST", path, data)

    def delete_no_content(self, path: str) -> None:
        self._request("DELETE", path, expect_no_content=True)

    def request(
        self,
        method: str,
        path: str,
        data: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
    ) -> Any:
        return self._request(method, path, data, extra_headers)

    def _request(
        self,
        method: str,
        path: str,
        json_data: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        *,
        expect_no_content: bool = False,
    ) -> Any:
        url = f"{self.base_url}{path}"
        headers = {"User-Agent": f"kaizen-python/{SDK_VERSION}"}
        if method != "GET":
            headers["Content-Type"] = "application/json"
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if extra_headers:
            for key, value in extra_headers.items():
                if isinstance(value, str) and value.strip():
                    headers[key] = value

        try:
            response = self._client.request(method, url, headers=headers, json=json_data)
            request_id = response.headers.get("X-Request-ID")
            if expect_no_content and response.status_code < 400:
                if response.status_code != 204 or response.content:
                    raise KaizenError(
                        "Expected HTTP 204 with an empty body",
                        response.status_code,
                        code="INVALID_RESPONSE",
                        request_id=request_id,
                    )
                return None
            data = self._parse_json(response)
            error_data = data if isinstance(data, dict) else {"response": data}
            message = str(error_data.get("error") or "Request failed")

            if response.status_code == 401:
                raise KaizenAuthError(message, request_id=request_id, data=error_data)
            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After")
                raise KaizenRateLimitError(
                    message,
                    int(retry_after) if retry_after else None,
                    request_id=request_id,
                    data=error_data,
                )
            if response.status_code >= 400:
                raise KaizenError(
                    message, response.status_code, request_id=request_id, data=error_data
                )

            return data
        except httpx.RequestError as error:
            raise KaizenError(f"Request failed: {error}") from error

    def _parse_json(self, response: httpx.Response) -> Any:
        try:
            return response.json()
        except ValueError:
            text = response.text.strip()
            return {"error": text} if text else {}
