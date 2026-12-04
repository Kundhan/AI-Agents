"""demo-job: a Cloud Run batch job with faults you can switch on, for the ops agent demos.

  RECORDS              records a normal run processes (default 100)
  FAULT_ZERO_RECORDS   "1": the source is empty and the job still reports success
  FAULT_SLOW_RATE      chance from 0 to 1 that a task attempt stalls (default 0, off)
  FAULT_SLOW_SECONDS   how long a stalled attempt waits (default 90; the task timeout is 60 s)

Every run ends with one "job_summary" log line carrying records_processed, which the
log-based metric created by scripts/deploy_estate.sh counts.
"""

from __future__ import annotations

import json
import os
import random
import sys
import time
from collections.abc import Callable, Mapping


def log(severity: str, message: str, **fields: object) -> None:
    print(
        json.dumps({"severity": severity, "message": message, **fields}),
        file=sys.stdout,
        flush=True,
    )


def read_source(count: int, empty: bool) -> list[dict]:
    """Stand-in for an upstream export. When the fault is on, the export is empty."""
    if empty:
        return []
    return [{"id": i, "value": (i * 3) % 17} for i in range(count)]


def main(
    env: Mapping[str, str] = os.environ,
    sleep: Callable[[float], None] = time.sleep,
    chance: Callable[[], float] = random.random,
) -> dict:
    where = {
        "execution": env.get("CLOUD_RUN_EXECUTION", "local"),
        "task_index": int(env.get("CLOUD_RUN_TASK_INDEX", "0")),
        "attempt": int(env.get("CLOUD_RUN_TASK_ATTEMPT", "0")),
    }

    slow_rate = float(env.get("FAULT_SLOW_RATE", "0") or 0)
    if slow_rate > 0 and chance() < slow_rate:
        # Looks harmless in the logs; the task timeout kills the attempt and a retry follows.
        log("INFO", "waiting on upstream export", **where)
        sleep(float(env.get("FAULT_SLOW_SECONDS", "90")))

    records = read_source(int(env.get("RECORDS", "100")), env.get("FAULT_ZERO_RECORDS") == "1")
    summary = {
        "event": "job_summary",
        "records_processed": len(records),
        "checksum": sum(r["value"] for r in records),
        **where,
    }
    log("INFO", "job completed successfully", **summary)
    return summary


if __name__ == "__main__":
    main()
