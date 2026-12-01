"""Factory-owned, one-at-a-time dispatch coordination."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from software_factory.runtime import RuntimeAdapter, RuntimeSupervisor


class Coordinator:
    """Selects the next persisted attempt and delegates its lease to the supervisor."""

    def __init__(self, database_path: str | Path, runtime: RuntimeAdapter):
        self.database_path = database_path
        self.runtime = runtime
        self.supervisor = RuntimeSupervisor(database_path, runtime)

    def run_next(
        self,
        *,
        worker_id: str,
        fixture_id: str | None = None,
        lease_seconds: int = 60,
    ) -> dict[str, Any]:
        return self.supervisor.run_next(
            worker_id=worker_id,
            fixture_id=fixture_id,
            lease_seconds=lease_seconds,
        )


def coordinator_status() -> dict[str, Any]:
    return {
        "coordinator": "available",
        "queue": "persistent_sqlite_dispatch_attempts",
        "dispatch_order": "created_at_then_attempt_id",
        "active_attempts_per_worker": 1,
        "scheduler": "one_attempt_per_run",
        "runtime": "fixture_only",
        "real_worker_execution": "disabled",
        "automatic_retry": False,
        "parallel_workers_spawned_automatically": False,
        "global_worker_concurrency_limit": 1,
        "global_active_attempts": 1,
    }
