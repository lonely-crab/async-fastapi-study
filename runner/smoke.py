"""Check both benchmark variants and the deterministic dependency."""

from __future__ import annotations

import json
import time
import urllib.request


def get_json(url: str) -> tuple[int, dict[str, object]]:
    deadline = time.monotonic() + 45
    last_error: OSError | None = None
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                return response.status, json.loads(response.read())
        except OSError as exc:
            last_error = exc
            time.sleep(0.5)
    raise RuntimeError(f"Timed out requesting {url}: {last_error}")


def main() -> None:
    endpoints = (
        "http://127.0.0.1:8000/healthz",
        "http://127.0.0.1:8000/benchmark/sync?delay_ms=0",
        "http://127.0.0.1:8000/benchmark/async?delay_ms=0",
    )
    started = time.monotonic()
    for endpoint in endpoints:
        status, payload = get_json(endpoint)
        if status != 200:
            raise SystemExit(f"Smoke failed: {endpoint} returned {status}")
        print(f"OK {endpoint}: {payload}")
    print(f"Smoke checks passed in {time.monotonic() - started:.2f}s")


if __name__ == "__main__":
    main()
