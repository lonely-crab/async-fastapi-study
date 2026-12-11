"""Execute randomized benchmark runs and save raw Locust data/manifests."""

from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import random
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

if sys.version_info < (3, 11):
    raise SystemExit("The experiment runner requires Python 3.11+ (tomllib).")

import tomllib

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "configs" / "experiment.toml"
RAW = ROOT / "results" / "raw"
DESIGN_VERSION = "blocked-paired-v3"


def command_output(args: list[str], default: str = "not available") -> str:
    try:
        completed = subprocess.run(args, check=True, capture_output=True, text=True)
    except (OSError, subprocess.CalledProcessError):
        return default
    return completed.stdout.strip()


def host_manifest() -> dict[str, Any]:
    sysctl = command_output(
        ["sysctl", "-n", "machdep.cpu.brand_string", "hw.physicalcpu", "hw.memsize"],
        "",
    ).splitlines()
    docker_info = command_output(
        ["docker", "info", "--format", "{{.NCPU}}|{{.MemTotal}}|{{.ServerVersion}}"],
        "",
    ).split("|")
    return {
        "platform": platform.platform(),
        "processor": sysctl[0] if len(sysctl) > 0 else platform.processor(),
        "physical_cpu_count": int(sysctl[1]) if len(sysctl) > 1 and sysctl[1].isdigit() else None,
        "host_memory_bytes": int(sysctl[2]) if len(sysctl) > 2 and sysctl[2].isdigit() else None,
        "python": platform.python_version(),
        "docker_cpus": int(docker_info[0]) if len(docker_info) > 0 and docker_info[0].isdigit() else None,
        "docker_memory_bytes": int(docker_info[1]) if len(docker_info) > 1 and docker_info[1].isdigit() else None,
        "docker_version": docker_info[2] if len(docker_info) > 2 else None,
    }


def git_manifest() -> dict[str, Any]:
    return {
        "commit": command_output(["git", "-C", str(ROOT), "rev-parse", "HEAD"], "uncommitted"),
        "dirty": bool(command_output(["git", "-C", str(ROOT), "status", "--porcelain"], "")),
    }


def wait_for_sut(timeout: float = 45.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen("http://127.0.0.1:8000/healthz", timeout=2) as response:
                if response.status == 200:
                    return
        except (OSError, urllib.error.URLError):
            time.sleep(0.5)
    raise RuntimeError("SUT did not become healthy at http://127.0.0.1:8000/healthz")


def docker_images() -> Any:
    output = command_output(["docker", "compose", "images", "--format", "json"], "[]")
    try:
        return json.loads(output)
    except json.JSONDecodeError:
        return output


def parse_percent(value: str) -> float | None:
    match = re.search(r"([0-9]+(?:\.[0-9]+)?)%", value)
    return float(match.group(1)) if match else None


def sample_container_cpu(container_name: str) -> float | None:
    value = command_output(
        ["docker", "stats", "--no-stream", "--format", "{{.CPUPerc}}", container_name],
        "",
    )
    return parse_percent(value)


def compose_container_id(service: str) -> str | None:
    output = command_output(["docker", "compose", "ps", "-q", service], "")
    return output.splitlines()[0] if output else None


def locust_command(
    *,
    container_name: str,
    variant: str,
    delay_ms: int,
    users: int,
    duration_seconds: int,
    result_prefix: str,
) -> list[str]:
    # Ramp to the configured concurrency in approximately two seconds.
    spawn_rate = max(1, min(users, (users + 1) // 2))
    return [
        "docker", "compose", "run", "--rm", "--no-deps",
        "--name", container_name,
        "-e", f"BENCHMARK_VARIANT={variant}",
        "-e", f"BENCHMARK_DELAY_MS={delay_ms}",
        "load",
        "--users", str(users),
        "--spawn-rate", str(spawn_rate),
        "--run-time", f"{duration_seconds}s",
        "--host", "http://sut:8000",
        "--csv", f"/results/{result_prefix}",
        "--csv-full-history",
        "--exit-code-on-error", "0",
    ]


def ramp_rate(users: int) -> int:
    return max(1, min(users, (users + 1) // 2))


def execute_locust(
    *,
    run_id: str,
    variant: str,
    delay_ms: int,
    users: int,
    duration_seconds: int,
    result_prefix: str,
    monitored_containers: dict[str, str] | None = None,
) -> dict[str, float | None]:
    container_name = f"locust-{run_id}"
    args = locust_command(
        container_name=container_name,
        variant=variant,
        delay_ms=delay_ms,
        users=users,
        duration_seconds=duration_seconds,
        result_prefix=result_prefix,
    )
    print(f"  Locust: variant={variant}, users={users}, duration={duration_seconds}s", flush=True)
    log_path = RAW / f"{run_id}.locust.log"
    cpu_samples: dict[str, list[float]] = {name: [] for name in (monitored_containers or {})}
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(args, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
        started = time.monotonic()
        while process.poll() is None:
            # Ignore container start-up work; sample only after Locust has begun its run.
            if time.monotonic() - started >= 2:
                for name, container in (monitored_containers or {}).items():
                    cpu = sample_container_cpu(container)
                    if cpu is not None:
                        cpu_samples[name].append(cpu)
            time.sleep(1)
    if process.returncode != 0:
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
        print(log_text, file=sys.stderr)
        raise subprocess.CalledProcessError(process.returncode, args)
    return {name: max(samples) if samples else None for name, samples in cpu_samples.items()}


def aggregate_stats(prefix: str) -> dict[str, Any]:
    stats_file = RAW / f"{prefix}_stats.csv"
    if not stats_file.exists():
        raise FileNotFoundError(f"Locust did not produce {stats_file}")
    with stats_file.open(newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))
    aggregate = next((row for row in rows if row.get("Name") == "Aggregated"), None)
    if aggregate is None:
        aggregate = rows[-1] if rows else None
    if aggregate is None:
        raise ValueError(f"No statistics rows found in {stats_file}")

    def number(*keys: str) -> float | None:
        for key in keys:
            value = aggregate.get(key, "")
            if value:
                try:
                    return float(value)
                except ValueError:
                    pass
        return None

    return {
        "stats_file": stats_file.name,
        "requests": number("Request Count"),
        "failures": number("Failure Count"),
        "p50_ms": number("50%", "Median Response Time"),
        "p95_ms": number("95%"),
        "mean_ms": number("Average Response Time"),
        "max_ms": number("Max Response Time"),
        "rps": number("Requests/s"),
    }


def one_run(
    *,
    batch_id: str,
    profile: str,
    variant: str,
    users: int,
    repetition: int,
    delay_ms: int,
    warmup_seconds: int,
    duration_seconds: int,
    seed: int,
    aa_group: str | None,
    block_id: str | None,
    sequence_index: int,
    images: Any,
    host: dict[str, Any],
    git: dict[str, Any],
) -> dict[str, Any]:
    run_id = f"{profile}-{variant}-u{users}-r{repetition:02d}-{uuid.uuid4().hex[:6]}"
    prefix = run_id
    warmup_prefix = f"warmup-{run_id}"
    started_at = datetime.now(timezone.utc).isoformat()

    subprocess.run(["docker", "compose", "restart", "sut"], cwd=ROOT, check=True, capture_output=True)
    wait_for_sut()
    service_containers = {
        "load_generator": f"locust-warmup-{run_id}",
        "sut": compose_container_id("sut") or "",
        "dependency": compose_container_id("dependency") or "",
    }
    execute_locust(
        run_id=f"warmup-{run_id}",
        variant=variant,
        delay_ms=delay_ms,
        users=users,
        duration_seconds=warmup_seconds,
        result_prefix=warmup_prefix,
        monitored_containers=None,
    )
    service_containers["load_generator"] = f"locust-{run_id}"
    max_resource_cpu = execute_locust(
        run_id=run_id,
        variant=variant,
        delay_ms=delay_ms,
        users=users,
        duration_seconds=duration_seconds,
        result_prefix=prefix,
        monitored_containers=service_containers,
    )

    record = {
        "batch_id": batch_id,
        "run_id": run_id,
        "profile": profile,
        "variant": variant,
        "users": users,
        "spawn_rate_per_second": ramp_rate(users),
        "repetition": repetition,
        "design_version": DESIGN_VERSION,
        "block_id": block_id,
        "sequence_index": sequence_index,
        "delay_ms": delay_ms,
        "warmup_seconds": warmup_seconds,
        "duration_seconds": duration_seconds,
        "random_seed": seed,
        "aa_group": aa_group,
        "started_at_utc": started_at,
        "host": host,
        "git": git,
        "images": images,
        "resource_cpu_max_percent": max_resource_cpu,
        "load_generator_cpu_max_percent": max_resource_cpu.get("load_generator"),
        "metrics": aggregate_stats(prefix),
    }
    manifest_path = RAW / f"{run_id}.json"
    manifest_path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return record


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", choices=("full", "demo", "aa"), default="full")
    args = parser.parse_args()

    RAW.mkdir(parents=True, exist_ok=True)
    with CONFIG.open("rb") as handle:
        config = tomllib.load(handle)
    experiment = config["experiment"]
    profile = config[args.profile]
    host = host_manifest()
    git = git_manifest()
    batch_id = f"{args.profile}-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"

    # The Makefile builds required images once before invoking the runner.
    # Avoid resolving remote base-image metadata again for every profile.
    subprocess.run(["docker", "compose", "up", "-d", "--no-build", "dependency", "sut"], cwd=ROOT, check=True)
    wait_for_sut()
    images = docker_images()

    plan: list[tuple[str, int, int, str | None, str | None]] = []
    if args.profile == "aa":
        group_labels = ["A"] * (profile["repetitions"] // 2) + ["B"] * (profile["repetitions"] - profile["repetitions"] // 2)
        random.Random(experiment["seed"] + 2).shuffle(group_labels)
        plan = [
            (profile["variant"], profile["users"], repetition, group_labels[repetition - 1], None)
            for repetition in range(1, profile["repetitions"] + 1)
        ]
    else:
        rng = random.Random(experiment["seed"] + (1 if args.profile == "demo" else 0))
        blocks = [
            (users, repetition)
            for users in profile["users"]
            for repetition in range(1, profile["repetitions"] + 1)
        ]
        rng.shuffle(blocks)
        for users, repetition in blocks:
            block_id = f"u{users}-r{repetition:02d}"
            variants = list(profile["variants"])
            rng.shuffle(variants)
            plan.extend((variant, users, repetition, None, block_id) for variant in variants)

    print(
        f"Profile {args.profile} ({batch_id}): {len(plan)} runs; host={host['processor']}; "
        f"Docker CPUs={host['docker_cpus']}, memory={host['docker_memory_bytes']}",
        flush=True,
    )
    for index, (variant, users, repetition, aa_group, block_id) in enumerate(plan, start=1):
        print(f"[{index}/{len(plan)}] {variant=} {users=} {repetition=}", flush=True)
        record = one_run(
            batch_id=batch_id,
            profile=args.profile,
            variant=variant,
            users=users,
            repetition=repetition,
            delay_ms=experiment["delay_ms"],
            warmup_seconds=profile["warmup_seconds"],
            duration_seconds=profile["duration_seconds"],
            seed=experiment["seed"],
            aa_group=aa_group,
            block_id=block_id,
            sequence_index=index,
            images=images,
            host=host,
            git=git,
        )
        if record["load_generator_cpu_max_percent"] is not None and record["load_generator_cpu_max_percent"] >= 80:
            print("  WARNING: load-generator CPU reached >=80%; investigate before interpreting this run.", flush=True)
        print(f"  p95={record['metrics']['p95_ms']} ms, RPS={record['metrics']['rps']}", flush=True)

    print(f"Saved manifests and Locust raw data under {RAW}", flush=True)


if __name__ == "__main__":
    main()
