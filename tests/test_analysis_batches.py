from analysis.analyze import select_latest_complete_batch


def manifest(run_id: str, batch_id: str, started_at: str) -> dict[str, str]:
    return {
        "run_id": run_id,
        "batch_id": batch_id,
        "profile": "full",
        "design_version": "blocked-paired-v3",
        "started_at_utc": started_at,
    }


def test_selects_latest_complete_batch_not_a_newer_partial_batch() -> None:
    records = [
        manifest("old-1", "old", "2026-12-01T10:00:00+00:00"),
        manifest("old-2", "old", "2026-12-01T10:01:00+00:00"),
        manifest("partial-1", "partial", "2026-12-02T10:00:00+00:00"),
    ]

    batch_id, selected = select_latest_complete_batch(records, "full", expected_runs=2)

    assert batch_id == "old"
    assert {record["run_id"] for record in selected} == {"old-1", "old-2"}


def test_selects_the_newest_batch_when_both_batches_are_complete() -> None:
    records = [
        manifest("old-1", "old", "2026-12-01T10:00:00+00:00"),
        manifest("old-2", "old", "2026-12-01T10:01:00+00:00"),
        manifest("new-1", "new", "2026-12-02T10:00:00+00:00"),
        manifest("new-2", "new", "2026-12-02T10:01:00+00:00"),
    ]

    batch_id, selected = select_latest_complete_batch(records, "full", expected_runs=2)

    assert batch_id == "new"
    assert {record["run_id"] for record in selected} == {"new-1", "new-2"}
