from __future__ import annotations

from typing import Any

import httpx

from . import __version__
from .errors import KaizenAuthError, KaizenError, KaizenRateLimitError

SDK_VERSION = __version__


class HttpClient:
    """HTTP client for Kaizen API requests."""

    def __init__(
        self,
        base_url: str = "https://api.kaizenaisystems.com",
        api_key: str = "",
        timeout: float = 30.0,
    ):
        self.base_url = base_url
        self.api_key = api_key
        self.timeout = timeout
        self._client = httpx.Client(timeout=self.timeout)

    def set_api_key(self, key: str) -> None:
        self.api_key = key

    def set_base_url(self, url: str) -> None:
        self.base_url = url

    def close(self) -> None:
        self._client.close()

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
