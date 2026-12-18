from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.9 and 3.10 use pytest's TOML reader.
    import tomli as tomllib

import httpx
import pytest

from kaizen import KaizenClient, __version__
from kaizen.errors import KaizenError
from kaizen.http import SDK_VERSION


def test_version_matches_project_metadata():
    with (Path(__file__).parents[1] / "pyproject.toml").open("rb") as project:
        assert SDK_VERSION == __version__ == tomllib.load(project)["project"]["version"]


def test_health_requires_object_response():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["User-Agent"] == "kaizen-python/0.25.1"
        return httpx.Response(
            200,
            content=b"null",
            headers={"Content-Type": "application/json"},
        )

    client = KaizenClient(api_key="k", base_url="https://example.test")
    client._http._client = httpx.Client(transport=httpx.MockTransport(handler), timeout=5.0)

    with pytest.raises(KaizenError) as exc_info:
        client.health()

    assert exc_info.value.code == "INVALID_RESPONSE"
    assert exc_info.value.data == {"response": None}
