"""Analyze run-level Locust statistics and create report tables/figures."""

from __future__ import annotations

import csv
import json
import random
from collections import defaultdict
from pathlib import Path
from statistics import median
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from scipy.stats import mannwhitneyu, rankdata, spearmanr, wilcoxon

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "results" / "raw"
PROCESSED = ROOT / "results" / "processed"
FINAL_DESIGN_VERSION = "blocked-paired-v3"


def read_records() -> list[dict[str, Any]]:
    records = []
    for path in sorted(RAW.glob("*.json")):
        try:
            records.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"Skipping unreadable manifest {path.name}: {exc}")
    return records


def batch_key(record: dict[str, Any]) -> str:
    return str(record.get("batch_id") or f"legacy-{record.get('profile')}-{record.get('design_version')}")


def select_latest_complete_batch(
    records: list[dict[str, Any]], profile: str, expected_runs: int
) -> tuple[str | None, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        if record.get("profile") == profile and record.get("design_version") == FINAL_DESIGN_VERSION:
            grouped[batch_key(record)].append(record)
    if not grouped:
        return None, []

    complete = [items for items in grouped.values() if len({item.get("run_id") for item in items}) >= expected_runs]
    candidates = complete or list(grouped.values())
    selected = max(
        candidates,
        key=lambda items: max(str(item.get("started_at_utc", "")) for item in items),
    )
    return batch_key(selected[0]), selected


def bootstrap_median_ci(values: list[float], seed: int, samples: int = 10000) -> tuple[float, float]:
    rng = np.random.default_rng(seed)
    array = np.asarray(values, dtype=float)
    draws = rng.choice(array, size=(samples, len(array)), replace=True)
    medians = np.median(draws, axis=1)
    low, high = np.quantile(medians, [0.025, 0.975])
    return float(low), float(high)


def cliffs_delta(left: list[float], right: list[float]) -> float:
    comparisons = np.sign(np.subtract.outer(left, right))
    return float(comparisons.mean())


def holm_adjust(p_values: list[float]) -> list[float]:
    order = sorted(range(len(p_values)), key=p_values.__getitem__)
    adjusted = [0.0] * len(p_values)
    running = 0.0
    count = len(p_values)
    for rank, index in enumerate(order):
        value = min(1.0, (count - rank) * p_values[index])
        running = max(running, value)
        adjusted[index] = running
    return adjusted


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    PROCESSED.mkdir(parents=True, exist_ok=True)
    records = read_records()
    rows: list[dict[str, Any]] = []
    for record in records:
        metrics = record.get("metrics", {})
        if metrics.get("p95_ms") is None or metrics.get("rps") is None:
            continue
        rows.append({
            "run_id": record["run_id"],
            "profile": record["profile"],
            "batch_id": batch_key(record),
            "design_version": record.get("design_version"),
            "variant": record["variant"],
            "users": record["users"],
            "aa_group": record.get("aa_group"),
            "block_id": record.get("block_id"),
            "sequence_index": record.get("sequence_index"),
            "spawn_rate_per_second": record.get("spawn_rate_per_second"),
            "started_at_utc": record["started_at_utc"],
            "repetition": record["repetition"],
            "delay_ms": record["delay_ms"],
            "requests": metrics.get("requests"),
            "failures": metrics.get("failures"),
            "p50_ms": metrics.get("p50_ms"),
            "p95_ms": metrics["p95_ms"],
            "mean_ms": metrics.get("mean_ms"),
            "max_ms": metrics.get("max_ms"),
            "rps": metrics["rps"],
            "load_cpu_max_percent": record.get("load_generator_cpu_max_percent"),
            "sut_cpu_max_percent": record.get("resource_cpu_max_percent", {}).get("sut"),
            "dependency_cpu_max_percent": record.get("resource_cpu_max_percent", {}).get("dependency"),
        })
    write_csv(PROCESSED / "runs.csv", rows)

    full_batch_id, selected_full_records = select_latest_complete_batch(records, "full", expected_runs=60)
    aa_batch_id, selected_aa_records = select_latest_complete_batch(records, "aa", expected_runs=10)
    selected_full_run_ids = {record["run_id"] for record in selected_full_records}
    pilot_rows = [
        row for row in rows
        if row["profile"] == "full" and row["run_id"] not in selected_full_run_ids
    ]
    write_csv(PROCESSED / "pilot-runs-excluded.csv", pilot_rows)
    full_rows = [
        row for row in rows
        if row["run_id"] in selected_full_run_ids
    ]
    grouped: dict[tuple[int, str], list[dict[str, Any]]] = defaultdict(list)
    for row in full_rows:
        grouped[(int(row["users"]), str(row["variant"]))].append(row)

    summary: list[dict[str, Any]] = []
    for (users, variant), items in sorted(grouped.items()):
        p95s = [float(item["p95_ms"]) for item in items]
        rps_values = [float(item["rps"]) for item in items]
        ci_low, ci_high = bootstrap_median_ci(p95s, seed=20261207 + users + (0 if variant == "sync" else 1000))
        summary.append({
            "users": users,
            "variant": variant,
            "n_runs": len(items),
            "p95_median_ms": median(p95s),
            "p95_iqr_ms": float(np.quantile(p95s, 0.75) - np.quantile(p95s, 0.25)),
            "p95_ci95_low_ms": ci_low,
            "p95_ci95_high_ms": ci_high,
            "rps_median": median(rps_values),
            "failure_rate": sum(float(item["failures"] or 0) for item in items) / max(1, sum(float(item["requests"] or 0) for item in items)),
            "load_cpu_max_percent": max((float(item["load_cpu_max_percent"]) for item in items if item["load_cpu_max_percent"] is not None), default=None),
            "sut_cpu_max_percent": max((float(item["sut_cpu_max_percent"]) for item in items if item["sut_cpu_max_percent"] is not None), default=None),
            "dependency_cpu_max_percent": max((float(item["dependency_cpu_max_percent"]) for item in items if item["dependency_cpu_max_percent"] is not None), default=None),
        })
    write_csv(PROCESSED / "summary.csv", summary)

    stability: list[dict[str, Any]] = []
    for (users, variant), items in sorted(grouped.items()):
        ordered = sorted(items, key=lambda item: str(item["started_at_utc"]))
        p95s = [float(item["p95_ms"]) for item in ordered]
        if len(p95s) >= 3:
            trend = spearmanr(range(1, len(p95s) + 1), p95s)
            stability.append({
                "users": users,
                "variant": variant,
                "n_runs": len(p95s),
                "spearman_rho_order_vs_p95": float(trend.statistic),
                "p_value": float(trend.pvalue),
                "first_run_p95_ms": p95s[0],
                "last_run_p95_ms": p95s[-1],
                "significant_trend_at_0_05": bool(trend.pvalue < 0.05),
            })
    write_csv(PROCESSED / "stability.csv", stability)

    comparisons: list[dict[str, Any]] = []
    raw_p: list[float] = []
    for users in sorted({int(row["users"]) for row in full_rows}):
        sync_by_block = {
            str(row["block_id"]): float(row["p95_ms"])
            for row in full_rows
            if int(row["users"]) == users and row["variant"] == "sync" and row["block_id"]
        }
        async_by_block = {
            str(row["block_id"]): float(row["p95_ms"])
            for row in full_rows
            if int(row["users"]) == users and row["variant"] == "async" and row["block_id"]
        }
        blocks = sorted(set(sync_by_block) & set(async_by_block))
        if not blocks:
            continue
        sync = [sync_by_block[block] for block in blocks]
        async_values = [async_by_block[block] for block in blocks]
        paired_differences = [sync_value - async_value for sync_value, async_value in zip(sync, async_values, strict=True)]
        paired_improvements = [difference / sync_value * 100 if sync_value else 0.0 for difference, sync_value in zip(paired_differences, sync, strict=True)]
        paired_test = wilcoxon(sync, async_values, alternative="two-sided", method="auto")
        test = mannwhitneyu(sync, async_values, alternative="two-sided", method="auto")
        delta = cliffs_delta(sync, async_values)
        sync_median = median(sync)
        async_median = median(async_values)
        change = (sync_median - async_median) / sync_median * 100 if sync_median else 0.0
        ci_low, ci_high = bootstrap_median_ci(paired_improvements, seed=20261207 + users + 4000)
        nonzero = [value for value in paired_differences if value != 0]
        ranks = rankdata(np.abs(nonzero)) if nonzero else np.asarray([])
        rank_biserial = (
            (sum(rank for rank, value in zip(ranks, nonzero, strict=True) if value > 0)
             - sum(rank for rank, value in zip(ranks, nonzero, strict=True) if value < 0))
            / ranks.sum()
            if len(ranks) and ranks.sum()
            else 0.0
        )
        raw_p.append(float(paired_test.pvalue))
        comparisons.append({
            "users": users,
            "n_paired_blocks": len(blocks),
            "sync_p95_median_ms": sync_median,
            "async_p95_median_ms": async_median,
            "async_p95_improvement_percent": change,
            "paired_improvement_median_percent": median(paired_improvements),
            "paired_improvement_ci95_low_percent": ci_low,
            "paired_improvement_ci95_high_percent": ci_high,
            "wilcoxon_signed_rank": float(paired_test.statistic),
            "p_value": float(paired_test.pvalue),
            "paired_rank_biserial_sync_minus_async": rank_biserial,
            "mann_whitney_p_secondary": float(test.pvalue),
            "cliffs_delta_sync_vs_async_secondary": delta,
        })
    adjusted = holm_adjust(raw_p)
    for row, p_adj in zip(comparisons, adjusted, strict=True):
        row["holm_adjusted_p"] = p_adj
        row["significant_at_0_05"] = p_adj < 0.05
    write_csv(PROCESSED / "comparisons.csv", comparisons)

    selected_aa_run_ids = {record["run_id"] for record in selected_aa_records}
    aa_rows = [row for row in rows if row["run_id"] in selected_aa_run_ids]
    aa_groups = {
        group: [float(row["p95_ms"]) for row in aa_rows if row.get("aa_group") == group]
        for group in ("A", "B")
    }
    aa_values = [float(row["p95_ms"]) for row in aa_rows]
    aa_result: dict[str, Any] = {
        "n_runs": len(aa_values),
        "group_a_runs_ms": aa_groups["A"],
        "group_b_runs_ms": aa_groups["B"],
    }
    if len(aa_groups["A"]) >= 5 and len(aa_groups["B"]) >= 5:
        first, second = aa_groups["A"], aa_groups["B"]
        test = mannwhitneyu(first, second, alternative="two-sided", method="auto")
        median_a, median_b = median(first), median(second)
        overall_median = median(aa_values)
        aa_result.update({
            "group_a_median_ms": median_a,
            "group_b_median_ms": median_b,
            "overall_median_ms": overall_median,
            "relative_group_median_gap_percent": abs(median_a - median_b) / overall_median * 100 if overall_median else None,
            "p95_iqr_ms": float(np.quantile(aa_values, 0.75) - np.quantile(aa_values, 0.25)),
            "p95_min_ms": min(aa_values),
            "p95_max_ms": max(aa_values),
            "mann_whitney_p": float(test.pvalue),
            "cliffs_delta": cliffs_delta(first, second),
            "interpretation": "No statistically detectable A/A difference at alpha=0.05." if test.pvalue >= 0.05 else "A/A groups differ at alpha=0.05; investigate stand noise before interpreting the main experiment.",
        })
    (PROCESSED / "aa_test.json").write_text(json.dumps(aa_result, indent=2), encoding="utf-8")

    if full_rows:
        users_levels = sorted({int(row["users"]) for row in full_rows})
        fig, axes = plt.subplots(1, 2, figsize=(12, 5))
        colors = {"sync": "#3568a8", "async": "#de7b28"}
        for axis, metric, ylabel, title in (
            (axes[0], "p95_ms", "p95 latency per run (ms)", "Run-level p95 by concurrency"),
            (axes[1], "rps", "Requests per second", "Throughput by concurrency"),
        ):
            for offset, variant in enumerate(("sync", "async")):
                for i, users in enumerate(users_levels):
                    values = [float(row[metric]) for row in full_rows if int(row["users"]) == users and row["variant"] == variant]
                    axis.scatter([i + (offset - 0.5) * 0.16] * len(values), values, color=colors[variant], alpha=0.7, s=24)
                    if values:
                        axis.plot(i + (offset - 0.5) * 0.16, median(values), marker="_", markersize=18, color="black")
            axis.set_xticks(range(len(users_levels)), [str(value) for value in users_levels])
            axis.set_xlabel("Concurrent Locust users")
            axis.set_ylabel(ylabel)
            axis.set_title(title)
            axis.grid(axis="y", alpha=0.25)
        axes[0].legend(handles=[plt.Line2D([0], [0], marker="o", color="w", markerfacecolor=colors[name], label=name) for name in colors])
        fig.tight_layout()
        fig.savefig(PROCESSED / "benchmark-results.png", dpi=160)
        plt.close(fig)

        fig, axis = plt.subplots(figsize=(9, 5))
        for (users, variant), items in sorted(grouped.items()):
            ordered = sorted(items, key=lambda item: int(item["sequence_index"] or 0))
            axis.plot(
                range(1, len(ordered) + 1),
                [float(item["p95_ms"]) for item in ordered],
                marker="o",
                linewidth=1,
                label=f"{variant}, {users} users",
            )
        axis.set_xlabel("Run order")
        axis.set_ylabel("Run-level p95 latency (ms)")
        axis.set_title("Stability over experiment order")
        axis.grid(alpha=0.25)
        axis.legend()
        fig.tight_layout()
        fig.savefig(PROCESSED / "run-order-stability.png", dpi=160)
        plt.close(fig)

    result_bundle = {
        "summary": summary,
        "comparisons": comparisons,
        "stability": stability,
        "aa_test": aa_result,
        "final_design_version": FINAL_DESIGN_VERSION,
        "selected_full_batch": full_batch_id,
        "selected_aa_batch": aa_batch_id,
        "excluded_exploratory_full_runs": len(pilot_rows),
        "full_run_count": len(full_rows),
        "all_readable_run_count": len(rows),
    }
    (PROCESSED / "analysis.json").write_text(json.dumps(result_bundle, indent=2), encoding="utf-8")
    print(json.dumps(result_bundle, indent=2))


if __name__ == "__main__":
    main()
