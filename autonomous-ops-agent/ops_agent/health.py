"""Project health: turns metrics and logs into signals, each with its evidence.

The checks only gather and grade facts. The agent explains them, connects them across
resources and decides what to say about them. Each window of points is split into "recent"
(the last third, about 20 minutes) and "earlier", so every signal shows what changed.

Thresholds are deliberately simple starting points for the demo services:

  Cloud Run service   5xx share of requests     warning 2%    critical 10%
                      429 share of requests     warning 1%    critical 5%
                      memory use (p99 of limit) warning 85%   critical when the system log
                                                              reports the limit was exceeded
                      active instances at the configured maximum: warning
  Cloud Run job       failed executions: critical; zero-record runs: critical;
                      failed task attempts while executions succeed: warning (retries hide them)
  Pub/Sub sub         oldest unacked message    warning 10 min   critical 30 min
                      push deliveries not acknowledged  warning 5%  critical 25%
                      messages sent to dead letter: warning; messages waiting in a
                      dead-letter subscription: warning
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .sources import Resource, TelemetrySource, TimeSeries

ORDER = {"ok": 0, "warning": 1, "critical": 2}


@dataclass
class Signal:
    name: str
    status: str
    evidence: str
    recent: float | None = None
    earlier: float | None = None


@dataclass
class ResourceHealth:
    type: str
    name: str
    region: str
    status: str = "ok"
    signals: list[Signal] = field(default_factory=list)
    config: dict = field(default_factory=dict)

    def add(self, signal: Signal) -> None:
        self.signals.append(signal)
        if ORDER[signal.status] > ORDER[self.status]:
            self.status = signal.status


def split(series: TimeSeries) -> tuple[list[float], list[float]]:
    values = [p.v for p in series.points]
    cut = len(values) - max(1, len(values) // 3)
    return values[:cut], values[cut:]


def _sum(series_list: list[TimeSeries], part: int, where=lambda s: True) -> float:
    return sum(sum(split(s)[part]) for s in series_list if where(s))


def _max(series_list: list[TimeSeries], part: int) -> float:
    values = [v for s in series_list for v in split(s)[part]]
    return max(values, default=0.0)


def _grade(value: float, warning: float, critical: float) -> str:
    if value >= critical:
        return "critical"
    if value >= warning:
        return "warning"
    return "ok"


def _pct(part: float, whole: float) -> float:
    return 100.0 * part / whole if whole else 0.0


def check_service(source: TelemetrySource, r: Resource) -> ResourceHealth:
    h = ResourceHealth(r.type, r.name, r.region, config=r.config)
    requests = source.time_series("run.googleapis.com/request_count", r.name)

    def code(prefix: str):
        return lambda s: str(s.labels.get("response_code", "")).startswith(prefix)

    total_recent, total_earlier = _sum(requests, 1), _sum(requests, 0)
    for label, match, warn, crit in (("5xx", code("5"), 2, 10), ("429", code("429"), 1, 5)):
        recent, earlier = _sum(requests, 1, match), _sum(requests, 0, match)
        share = _pct(recent, total_recent)
        h.add(
            Signal(
                name=f"{label} responses",
                status=_grade(share, warn, crit) if recent else "ok",
                recent=recent,
                earlier=earlier,
                evidence=(
                    f"{int(recent)} of {int(total_recent)} requests ({share:.0f}%) recently; "
                    f"{int(earlier)} of {int(total_earlier)} earlier"
                ),
            )
        )

    memory = source.time_series("run.googleapis.com/container/memory/utilizations", r.name)
    oom_logs = [
        e
        for e in source.logs(r.name, min_severity="ERROR")
        if e.log_name.endswith("varlog/system") and "memory limit" in e.message.lower()
    ]
    peak = _max(memory, 1)
    if oom_logs:
        status = "critical"
        evidence = (
            f"system log reports the memory limit was exceeded {len(oom_logs)} time(s); "
            f"latest: {oom_logs[0].message}"
        )
    else:
        status = _grade(peak * 100, 85, 1000)
        evidence = f"p99 memory use peaked at {peak:.0%} of the limit recently"
    h.add(Signal("memory", status, evidence, recent=peak, earlier=_max(memory, 0)))

    active = [
        s
        for s in source.time_series("run.googleapis.com/container/instance_count", r.name)
        if s.labels.get("state", "active") == "active"
    ]
    cap = r.config.get("max_instances")
    busiest = _max(active, 1)
    if cap:
        at_cap = busiest >= float(cap)
        h.add(
            Signal(
                "instances",
                "warning" if at_cap else "ok",
                f"up to {int(busiest)} active instance(s) recently; the maximum is {cap}",
                recent=busiest,
            )
        )
    return h


def check_job(source: TelemetrySource, r: Resource) -> ResourceHealth:
    h = ResourceHealth(r.type, r.name, r.region, config=r.config)

    def result(value: str):
        return lambda s: s.labels.get("result") == value

    executions = source.time_series("run.googleapis.com/job/completed_execution_count", r.name)
    failed = _sum(executions, 1, result("failed")) + _sum(executions, 0, result("failed"))
    succeeded = _sum(executions, 1, result("succeeded")) + _sum(executions, 0, result("succeeded"))
    h.add(
        Signal(
            "executions",
            "critical" if failed else "ok",
            f"{int(succeeded)} succeeded and {int(failed)} failed in the window",
            recent=failed,
        )
    )

    attempts = source.time_series("run.googleapis.com/job/completed_task_attempt_count", r.name)
    failed_attempts = _sum(attempts, 1, result("failed")) + _sum(attempts, 0, result("failed"))
    if failed_attempts and not failed:
        status = "warning"
        evidence = (
            f"{int(failed_attempts)} task attempt(s) failed, yet every execution succeeded: "
            "retries are hiding failures"
        )
    else:
        status = "ok"
        evidence = f"{int(failed_attempts)} failed task attempt(s) in the window"
    h.add(Signal("task attempts", status, evidence, recent=failed_attempts))

    zero = source.time_series("logging.googleapis.com/user/demo_job_zero_record_runs", r.name)
    zero_runs = _sum(zero, 1) + _sum(zero, 0)
    if zero:
        h.add(
            Signal(
                "records processed",
                "critical" if zero_runs else "ok",
                f"{int(zero_runs)} run(s) reported success but processed zero records",
                recent=zero_runs,
            )
        )
    return h


def check_subscription(source: TelemetrySource, r: Resource) -> ResourceHealth:
    h = ResourceHealth(r.type, r.name, r.region, config=r.config)
    prefix = "pubsub.googleapis.com/subscription/"

    age = source.time_series(prefix + "oldest_unacked_message_age", r.name)
    age_recent, age_earlier = _max(age, 1), _max(age, 0)
    h.add(
        Signal(
            "oldest unacked message",
            _grade(age_recent, 600, 1800),
            f"{int(age_recent)} s old recently (earlier peak {int(age_earlier)} s)",
            recent=age_recent,
            earlier=age_earlier,
        )
    )

    pushes = source.time_series(prefix + "push_request_count", r.name)
    if pushes:
        total = _sum(pushes, 1)
        not_acked = _sum(pushes, 1, lambda s: s.labels.get("response_class") != "ack")
        classes = sorted(
            {s.labels.get("response_class", "") for s in pushes if sum(split(s)[1])} - {"ack"}
        )
        share = _pct(not_acked, total)
        h.add(
            Signal(
                "push deliveries",
                _grade(share, 5, 25) if not_acked else "ok",
                f"{int(not_acked)} of {int(total)} deliveries not acknowledged ({share:.0f}%)"
                + (f": {', '.join(classes)}" if classes else ""),
                recent=not_acked,
            )
        )

    dead = source.time_series(prefix + "dead_letter_message_count", r.name)
    dead_total = _sum(dead, 1) + _sum(dead, 0)
    if dead:
        h.add(
            Signal(
                "dead-lettered",
                "warning" if dead_total else "ok",
                f"{int(dead_total)} message(s) moved to the dead-letter topic in the window",
                recent=dead_total,
            )
        )

    waiting = source.time_series(prefix + "num_undelivered_messages", r.name)
    if "dead-letter" in r.name or r.config.get("role") == "dead-letter":
        backlog = _max(waiting, 1)
        h.add(
            Signal(
                "waiting dead letters",
                "warning" if backlog else "ok",
                f"{int(backlog)} undeliverable message(s) waiting for someone to look at them",
                recent=backlog,
            )
        )
    return h


CHECKS = {
    "cloud_run_service": check_service,
    "cloud_run_job": check_job,
    "pubsub_subscription": check_subscription,
}


def check_project(source: TelemetrySource) -> dict:
    checked, unchecked = [], []
    for r in source.list_resources():
        check = CHECKS.get(r.type)
        if check is None:
            unchecked.append({"type": r.type, "name": r.name})
            continue
        checked.append(check(source, r))
    checked.sort(key=lambda h: (-ORDER[h.status], h.type, h.name))
    counts = {s: sum(1 for h in checked if h.status == s) for s in ("critical", "warning", "ok")}
    return {
        "summary": counts,
        "resources": [asdict(h) for h in checked],
        "running_without_checks": unchecked,
        "other_assets": source.other_assets(),
    }
