"""Equivalent synchronous and asynchronous FastAPI routes."""

from __future__ import annotations

import os
from collections.abc import Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Query, Request

DOWNSTREAM_URL = os.getenv("DOWNSTREAM_URL", "http://127.0.0.1:8001/work")
DEFAULT_DELAY_MS = int(os.getenv("DEFAULT_DELAY_MS", "50"))
CLIENT_LIMITS = httpx.Limits(max_connections=100, max_keepalive_connections=100)
CLIENT_TIMEOUT = httpx.Timeout(5.0)


def _sync_client() -> httpx.Client:
    return httpx.Client(limits=CLIENT_LIMITS, timeout=CLIENT_TIMEOUT)


def _async_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(limits=CLIENT_LIMITS, timeout=CLIENT_TIMEOUT)


def create_app(
    sync_client_factory: Callable[[], Any] = _sync_client,
    async_client_factory: Callable[[], Any] = _async_client,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(application: FastAPI):
        application.state.sync_client = sync_client_factory()
        application.state.async_client = async_client_factory()
        try:
            yield
        finally:
            application.state.sync_client.close()
            await application.state.async_client.aclose()

    application = FastAPI(title="Sync versus async FastAPI I/O", lifespan=lifespan)

    @application.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @application.get("/benchmark/sync")
    def sync_io(
        request: Request,
        delay_ms: int = Query(default=DEFAULT_DELAY_MS, ge=0, le=1000),
    ) -> dict[str, int | str]:
        response = request.app.state.sync_client.get(
            DOWNSTREAM_URL,
            params={"delay_ms": delay_ms},
        )
        response.raise_for_status()
        return response.json()

    @application.get("/benchmark/async")
    async def async_io(
        request: Request,
        delay_ms: int = Query(default=DEFAULT_DELAY_MS, ge=0, le=1000),
    ) -> dict[str, int | str]:
        response = await request.app.state.async_client.get(
            DOWNSTREAM_URL,
            params={"delay_ms": delay_ms},
        )
        response.raise_for_status()
        return response.json()

    return application


app = create_app()
