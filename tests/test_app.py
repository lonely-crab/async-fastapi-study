from __future__ import annotations

import httpx
from fastapi.testclient import TestClient

from benchmark_app.dependency import app as dependency_app
from benchmark_app.main import create_app


class FakeSyncClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, int]]] = []
        self.closed = False

    def get(self, url: str, *, params: dict[str, int]) -> httpx.Response:
        self.calls.append((url, params))
        request = httpx.Request("GET", url, params=params)
        return httpx.Response(200, request=request, json={"status": "ok", "delay_ms": params["delay_ms"]})

    def close(self) -> None:
        self.closed = True


class FakeAsyncClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, int]]] = []
        self.closed = False

    async def get(self, url: str, *, params: dict[str, int]) -> httpx.Response:
        self.calls.append((url, params))
        request = httpx.Request("GET", url, params=params)
        return httpx.Response(200, request=request, json={"status": "ok", "delay_ms": params["delay_ms"]})

    async def aclose(self) -> None:
        self.closed = True


def test_sync_and_async_routes_share_the_same_contract() -> None:
    sync_client = FakeSyncClient()
    async_client = FakeAsyncClient()
    app = create_app(lambda: sync_client, lambda: async_client)

    with TestClient(app) as client:
        sync_response = client.get("/benchmark/sync", params={"delay_ms": 17})
        async_response = client.get("/benchmark/async", params={"delay_ms": 17})

    assert sync_response.status_code == async_response.status_code == 200
    assert sync_response.json() == async_response.json() == {"status": "ok", "delay_ms": 17}
    assert len(sync_client.calls) == len(async_client.calls) == 1
    assert sync_client.calls[0][1] == async_client.calls[0][1] == {"delay_ms": 17}
    assert sync_client.closed and async_client.closed


def test_route_rejects_invalid_delay() -> None:
    app = create_app(FakeSyncClient, FakeAsyncClient)
    with TestClient(app) as client:
        response = client.get("/benchmark/async", params={"delay_ms": -1})
    assert response.status_code == 422


def test_dependency_returns_configured_delay() -> None:
    with TestClient(dependency_app) as client:
        response = client.get("/work", params={"delay_ms": 0})
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "delay_ms": 0}
