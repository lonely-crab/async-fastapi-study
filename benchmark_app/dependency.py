"""Deterministic I/O-bound dependency used by the benchmark."""

import asyncio

from fastapi import FastAPI, Query

app = FastAPI(title="Synthetic downstream service")


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/work")
async def work(delay_ms: int = Query(default=50, ge=0, le=1000)) -> dict[str, int | str]:
    """Simulate a stable, I/O-bound downstream response without external data."""
    await asyncio.sleep(delay_ms / 1000)
    return {"status": "ok", "delay_ms": delay_ms}
