"""The advertised version is `src.__version__`, the single source (never package metadata)."""

import json
from pathlib import Path
from typing import Any

import httpx

import src
from src.main import create_app
from tests.test_auth import bearer, client_for, make_settings, post_initialize, running


def _rpc_body(response: httpx.Response) -> dict[str, Any]:
    text = response.text
    if "text/event-stream" in response.headers.get("content-type", ""):
        data = [ln[len("data:") :].strip() for ln in text.splitlines() if ln.startswith("data:")]
        text = data[-1]
    body: dict[str, Any] = json.loads(text)
    return body


def test_version_is_release() -> None:
    assert src.__version__ == "0.2.1"


async def test_openapi_info_version(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    async with client_for(app, ("127.0.0.1", 50000)) as client:
        response = await client.get("/api/v1/openapi.json", headers=bearer())
    assert response.status_code == 200, response.text
    assert response.json()["info"]["version"] == src.__version__


async def test_mcp_server_info_version(tmp_path: Path) -> None:
    app = create_app(make_settings(tmp_path))
    async with running(app):
        response = await post_initialize(app, "127.0.0.1:8500")
    assert response.status_code == 200, response.text
    assert _rpc_body(response)["result"]["serverInfo"]["version"] == src.__version__
