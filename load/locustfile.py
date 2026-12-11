"""Closed-loop request workload for either equivalent SUT endpoint."""

import os

from locust import HttpUser, constant, task

VARIANT = os.getenv("BENCHMARK_VARIANT", "async")
DELAY_MS = int(os.getenv("BENCHMARK_DELAY_MS", "50"))


class BenchmarkUser(HttpUser):
    wait_time = constant(0)

    @task
    def call_endpoint(self) -> None:
        self.client.get(
            f"/benchmark/{VARIANT}",
            params={"delay_ms": DELAY_MS},
            name=f"/benchmark/{VARIANT}",
        )
