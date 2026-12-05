"""Alert design and incident triage: the facts behind the alerting subagent.

Like health.py, this module only gathers and grades facts; the agent explains them.

- RECOMMENDED lists the alert policies each resource type should have. Thresholds match the
  "critical" (or, where there is no critical level, "warning") grades in health.py, so an
  alert fires on the same evidence the health check reports.
- coverage() works out which existing Cloud Monitoring policies watch a resource for a
  recommended signal, and whether they would actually reach someone.
- triage() ranks the resources the health check flagged by impact.
- draft_policy() writes a recommended policy in the Cloud Monitoring API's AlertPolicy JSON
  format. Nothing here creates or changes a policy.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .architecture import Architecture, cascades
from .live import resource_filter
from .metrics import MONITORED_RESOURCE
from .sources import AlertPolicy, Resource, TelemetrySource

ZERO_RECORDS_METRIC = "logging.googleapis.com/user/demo_job_zero_record_runs"


@dataclass(frozen=True)
class PolicyTemplate:
    key: str
    resource_type: str
    signal: str  # the health.py signal this policy alerts on
    severity: str  # Cloud Monitoring policy severity: CRITICAL, ERROR or WARNING
    summary: str
    runbook: str  # first steps for whoever is notified; goes into the policy's documentation
    metric: str = ""  # threshold policies
    extra_filter: str = ""  # narrows the metric, e.g. to 5xx responses
    aligner: str = "ALIGN_DELTA"
    reducer: str = "REDUCE_SUM"
    comparison: str = "COMPARISON_GT"
    threshold: float = 0.0
    duration_seconds: int = 0
    ratio: bool = False  # threshold applies to filtered / all, for the same metric
    denominator_filter: str = ""  # narrows the denominator, when it is not the whole metric
    log_filter: str = ""  # log-match policies: what to find in the resource's logs
    applies: Callable[[Resource, TelemetrySource], bool] = lambda r, s: True

    def coverage_terms(self) -> list[str]:
        """Text a policy's condition filter must contain to watch for this signal."""
        if self.log_filter:
            return [self.log_filter]
        return [f'metric.type="{self.metric}"', *([self.extra_filter] if self.extra_filter else [])]


def _is_push(r: Resource, _: TelemetrySource) -> bool:
    return r.config.get("delivery") == "push"


def _has_dead_letter_topic(r: Resource, _: TelemetrySource) -> bool:
    return bool(r.config.get("dead_letter_topic"))


def _is_dead_letter_subscription(r: Resource, _: TelemetrySource) -> bool:
    return "dead-letter" in r.name or r.config.get("role") == "dead-letter"


def _is_work_subscription(r: Resource, source: TelemetrySource) -> bool:
    # Messages are meant to wait in a dead-letter subscription; dead-letter-backlog covers it.
    return not _is_dead_letter_subscription(r, source)


def _has_max_instances(r: Resource, _: TelemetrySource) -> bool:
    return bool(r.config.get("max_instances"))


def _reports_zero_records(r: Resource, source: TelemetrySource) -> bool:
    return bool(source.time_series(ZERO_RECORDS_METRIC, r.name))


RUN = "run.googleapis.com/"
SUB = "pubsub.googleapis.com/subscription/"

RECOMMENDED: list[PolicyTemplate] = [
    PolicyTemplate(
        key="5xx-rate",
        resource_type="cloud_run_service",
        signal="5xx responses",
        severity="CRITICAL",
        summary="More than 10% of requests fail with a 5xx response for 5 minutes",
        runbook="Check the service's system log for memory limit messages and restarts, then "
        "the request log for the failing paths.",
        metric=RUN + "request_count",
        extra_filter='metric.labels.response_code_class="5xx"',
        threshold=0.10,
        duration_seconds=300,
        ratio=True,
    ),
    PolicyTemplate(
        key="429-rate",
        resource_type="cloud_run_service",
        signal="429 responses",
        severity="ERROR",
        summary="More than 5% of requests are turned away with 429 for 5 minutes",
        runbook="Compare active instances with the maximum instance count; requests queue and "
        "are refused when the service cannot scale further.",
        metric=RUN + "request_count",
        extra_filter='metric.labels.response_code="429"',
        threshold=0.05,
        duration_seconds=300,
        ratio=True,
    ),
    PolicyTemplate(
        key="memory-limit-exceeded",
        resource_type="cloud_run_service",
        signal="memory",
        severity="CRITICAL",
        summary="The system log reports that a container exceeded its memory limit",
        runbook="The instance was restarted and its in-flight requests failed. Raise the "
        "memory limit or find what uses the memory.",
        log_filter='textPayload:"Memory limit"',
    ),
    PolicyTemplate(
        key="memory-high",
        resource_type="cloud_run_service",
        signal="memory",
        severity="WARNING",
        summary="p99 memory use stays above 85% of the limit for 10 minutes",
        runbook="The service is close to its memory limit; check recent traffic and releases "
        "before it starts restarting.",
        metric=RUN + "container/memory/utilizations",
        aligner="ALIGN_PERCENTILE_99",
        reducer="REDUCE_MAX",
        threshold=0.85,
        duration_seconds=600,
    ),
    PolicyTemplate(
        key="at-max-instances",
        resource_type="cloud_run_service",
        signal="instances",
        severity="WARNING",
        summary="Active instances stay at the configured maximum for 10 minutes",
        runbook="The service cannot scale further, so extra requests queue or get 429s. Raise "
        "the maximum instances or the concurrency, or reduce the load.",
        metric=RUN + "container/instance_count",
        extra_filter='metric.labels.state="active"',
        aligner="ALIGN_MAX",
        comparison="COMPARISON_GE",
        duration_seconds=600,
        applies=_has_max_instances,
    ),
    PolicyTemplate(
        key="failed-executions",
        resource_type="cloud_run_job",
        signal="executions",
        severity="CRITICAL",
        summary="A job execution fails",
        runbook="Read the failed execution's task logs; check the task timeout and memory.",
        metric=RUN + "job/completed_execution_count",
        extra_filter='metric.labels.result="failed"',
    ),
    PolicyTemplate(
        key="failed-task-attempts",
        resource_type="cloud_run_job",
        signal="task attempts",
        severity="WARNING",
        summary="A task attempt fails, even if a retry later succeeds",
        runbook="Retries can hide a job that is failing; read the failed attempt's logs.",
        metric=RUN + "job/completed_task_attempt_count",
        extra_filter='metric.labels.result="failed"',
    ),
    PolicyTemplate(
        key="zero-record-runs",
        resource_type="cloud_run_job",
        signal="records processed",
        severity="CRITICAL",
        summary="A job run reports success but processed zero records",
        runbook="The job ran but did no work; check its input source and the run's summary log.",
        metric=ZERO_RECORDS_METRIC,
        applies=_reports_zero_records,
    ),
    PolicyTemplate(
        key="oldest-unacked-age",
        resource_type="pubsub_subscription",
        signal="oldest unacked message",
        severity="CRITICAL",
        summary="The oldest unacknowledged message is older than 30 minutes",
        runbook="Subscribers are not keeping up or are rejecting messages; check push "
        "responses and the subscriber's logs.",
        metric=SUB + "oldest_unacked_message_age",
        aligner="ALIGN_MAX",
        reducer="REDUCE_MAX",
        threshold=1800,
        duration_seconds=300,
        applies=_is_work_subscription,
    ),
    PolicyTemplate(
        key="push-errors",
        resource_type="pubsub_subscription",
        signal="push deliveries",
        severity="CRITICAL",
        summary="More than 25% of push deliveries are not acknowledged for 5 minutes",
        runbook="The push endpoint is rejecting deliveries, so messages are redelivered; "
        "check the endpoint service's errors.",
        metric=SUB + "push_request_count",
        extra_filter='metric.labels.response_class!="ack"',
        threshold=0.25,
        duration_seconds=300,
        ratio=True,
        applies=_is_push,
    ),
    PolicyTemplate(
        key="dead-lettered",
        resource_type="pubsub_subscription",
        signal="dead-lettered",
        severity="ERROR",
        summary="Messages are moved to the dead-letter topic",
        runbook="These messages failed every delivery attempt; inspect them in the "
        "dead-letter subscription before they expire.",
        metric=SUB + "dead_letter_message_count",
        applies=_has_dead_letter_topic,
    ),
    PolicyTemplate(
        key="dead-letter-backlog",
        resource_type="pubsub_subscription",
        signal="waiting dead letters",
        severity="WARNING",
        summary="Undeliverable messages are waiting in the dead-letter subscription",
        runbook="Someone needs to inspect, fix and replay or discard these messages.",
        metric=SUB + "num_undelivered_messages",
        aligner="ALIGN_MAX",
        duration_seconds=300,
        applies=_is_dead_letter_subscription,
    ),
]

TEMPLATES = {t.key: t for t in RECOMMENDED}

# What each health signal means for the people relying on the resource. Signals in URGENT
# mean users are failing or data is being lost right now.
IMPACT = {
    "5xx responses": "users get errors",
    "429 responses": "users are turned away",
    "memory": "instances restart and drop in-flight requests",
    "instances": "no room to absorb more traffic",
    "executions": "batch output is missing",
    "task attempts": "retries are hiding failures",
    "records processed": "runs report success but produce nothing",
    "oldest unacked message": "messages are processed late",
    "push deliveries": "messages are not being processed",
    "dead-lettered": "messages are being dropped",
    "waiting dead letters": "dropped messages are waiting for someone",
}
URGENT = {
    "5xx responses",
    "429 responses",
    "memory",
    "records processed",
    "push deliveries",
    "dead-lettered",
}


def templates_for(resource: Resource, source: TelemetrySource) -> list[PolicyTemplate]:
    return [
        t for t in RECOMMENDED if t.resource_type == resource.type and t.applies(resource, source)
    ]


def _normalize(text: str) -> str:
    return "".join(text.split())


def watches(policy: AlertPolicy, template: PolicyTemplate, resource: Resource) -> bool:
    """Whether one of the policy's conditions watches this resource for the template's signal.

    A condition counts if its filter contains the template's terms and either names the
    resource or does not restrict the resource name at all (then it watches every resource
    of that type).
    """
    if template.resource_type not in MONITORED_RESOURCE:
        return False
    monitored_type, label = MONITORED_RESOURCE[template.resource_type]
    terms = [_normalize(t) for t in template.coverage_terms()]
    for condition in policy.conditions:
        text = _normalize(condition.get("filter", ""))
        if not all(term in text for term in terms):
            continue
        if f'resource.type="{monitored_type}"' not in text:
            continue
        if f'"{resource.name}"' in text or f"resource.labels.{label}" not in text:
            return True
    return False


def policy_problems(policy: AlertPolicy) -> list[str]:
    problems = []
    if not policy.enabled:
        problems.append("disabled")
    if not policy.notification_channels:
        problems.append("no notification channels, so nobody is told when it fires")
    return problems


def coverage(
    resource: Resource, template: PolicyTemplate, policies: list[AlertPolicy]
) -> dict[str, object]:
    """Which policies watch the resource for this signal, and whether anyone would be told."""
    watching = [p for p in policies if watches(p, template, resource)]
    return {
        "policies": [
            {"display_name": p.display_name, "problems": policy_problems(p)} for p in watching
        ],
        "alerted": any(not policy_problems(p) for p in watching),
    }


def find_gaps(source: TelemetrySource) -> dict[str, object]:
    policies = source.alert_policies()
    resources = []
    missing = weak = covered = 0
    for r in source.list_resources():
        templates = templates_for(r, source)
        if not templates:
            continue
        rows = []
        for t in templates:
            cov = coverage(r, t, policies)
            if cov["alerted"]:
                state = "covered"
                covered += 1
            elif cov["policies"]:
                state = "weak"
                weak += 1
            else:
                state = "missing"
                missing += 1
            rows.append(
                {
                    "policy": t.key,
                    "state": state,
                    "severity": t.severity,
                    "summary": t.summary,
                    "existing_policies": cov["policies"],
                }
            )
        resources.append({"type": r.type, "name": r.name, "recommended": rows})
    return {
        "summary": {
            "counts_are": "recommended policies across all resources, not existing policies",
            "recommended": covered + weak + missing,
            "covered": covered,
            "weak": weak,
            "missing": missing,
            "existing_policies": len(policies),
        },
        "states": {
            "covered": "an enabled policy with notification channels watches for it",
            "weak": "a policy watches for it, but it is disabled or notifies nobody",
            "missing": "no policy watches for it",
        },
        "resources": resources,
    }


def _priority(status: str, signal: str) -> int:
    if status == "critical":
        return 1 if signal in URGENT else 2
    return 2 if signal in URGENT else 3


def triage(
    source: TelemetrySource, health: dict, arch: Architecture | None = None
) -> dict[str, object]:
    """Ranks the resources health.check_project flagged: P1 (users failing or data being lost
    now) to P3 (a risk to watch), and says whether an existing alert covered each signal."""
    policies = source.alert_policies()
    by_name = {r.name: r for r in source.list_resources()}
    incidents = []
    for h in health["resources"]:
        bad = [s for s in h["signals"] if s["status"] != "ok"]
        resource = by_name.get(h["name"])
        if not bad or resource is None:
            continue
        templates = templates_for(resource, source)
        signals = []
        for s in bad:
            related = [t for t in templates if t.signal == s["name"]]
            covers = [coverage(resource, t, policies) for t in related]
            signals.append(
                {
                    "signal": s["name"],
                    "status": s["status"],
                    "priority": f"P{_priority(s['status'], s['name'])}",
                    "impact": IMPACT.get(s["name"], ""),
                    "evidence": s["evidence"],
                    "alerted": any(c["alerted"] for c in covers),
                    "watching_policies": sorted(
                        {p["display_name"] for c in covers for p in c["policies"]}
                    ),
                    "recommended_policies": [t.key for t in related],
                }
            )
        signals.sort(key=lambda s: s["priority"])
        incidents.append(
            {
                "resource": h["name"],
                "type": h["type"],
                "priority": signals[0]["priority"],
                "status": h["status"],
                "signals": signals,
                "anyone_alerted": any(s["alerted"] for s in signals),
            }
        )
    incidents.sort(key=lambda i: (i["priority"], i["resource"]))
    out = {
        "priorities": {
            "P1": "users are failing or data is being lost now",
            "P2": "something is broken but not yet hurting users, or a silent data risk",
            "P3": "a risk to watch",
        },
        "incidents": incidents,
        "healthy_resources": [h["name"] for h in health["resources"] if h["status"] == "ok"],
    }
    if arch is not None:
        out["cascades"] = group_incidents(arch, incidents)
    return out


def group_incidents(arch: Architecture, incidents: list[dict]) -> list[dict]:
    """Incidents grouped by the architecture: each group starts at the most upstream unhealthy
    component, with who to contact and which runbook to open for it."""
    by_name = {i["resource"]: i for i in incidents}
    groups = []
    for g in cascades(arch, [i["resource"] for i in incidents]):
        members = [g["starts_at"], *g["downstream_unhealthy"]]
        escalation, from_where = arch.escalation_for(g["starts_at"])
        start = arch.components.get(g["starts_at"])
        groups.append(
            {
                "starts_at": g["starts_at"],
                "downstream_unhealthy": g["downstream_unhealthy"],
                "paths": g["paths"],
                "priority": min(by_name[m]["priority"] for m in members),
                "anyone_alerted": any(by_name[m]["anyone_alerted"] for m in members),
                "affected_flows": arch.flows_through(set(members)),
                "owner": start.owner if start else "",
                "escalation": escalation,
                "escalation_from": from_where,
                "runbooks": [
                    rb
                    for m in members
                    if m in arch.components
                    for rb in arch.components[m].runbooks
                ],
            }
        )
    groups.sort(key=lambda g: (g["priority"], g["starts_at"]))
    return groups


def _seconds(n: int) -> str:
    return f"{int(n)}s"


def _documentation(template: PolicyTemplate, resource: Resource, arch) -> str:
    lines = [f"**{template.summary}** on `{resource.name}`.", "", template.runbook]
    if arch is not None and resource.name in arch.components:
        runbooks = arch.components[resource.name].runbooks
        escalation, _ = arch.escalation_for(resource.name)
        if runbooks:
            lines += ["", "**Runbooks**"] + [f"- [{r['title']}]({r['url']})" for r in runbooks]
        if escalation:
            lines += ["", "**Escalation**"] + [
                f"{n}. {e['name']}: {e['contact']}" for n, e in enumerate(escalation, 1)
            ]
    return "\n".join(lines)


def draft_policy(
    template: PolicyTemplate, resource: Resource, project_id: str, arch: Architecture | None = None
) -> dict:
    """The recommended policy as Cloud Monitoring AlertPolicy JSON (REST v3 field names).
    With the architecture, its documentation carries the runbook links and escalation."""
    base_filter = resource_filter(template.resource_type, resource.name)
    title = f"{resource.name}: {template.summary[0].lower()}{template.summary[1:]}"
    documentation = {
        "content": _documentation(template, resource, arch),
        "mimeType": "text/markdown",
    }
    labels = {"created_by": "ops-agent", "signal": template.key}

    if template.log_filter:
        monitored_type, label = MONITORED_RESOURCE[template.resource_type]
        log_filter = (
            f'resource.type="{monitored_type}" AND resource.labels.{label}="{resource.name}" '
            f'AND logName="projects/{project_id}/logs/run.googleapis.com%2Fvarlog%2Fsystem" '
            f"AND {template.log_filter}"
        )
        return {
            "displayName": title,
            "documentation": documentation,
            "userLabels": labels,
            "severity": template.severity,
            "combiner": "OR",
            "conditions": [
                {"displayName": template.summary, "conditionMatchedLog": {"filter": log_filter}}
            ],
            # Log-match policies must limit how often they notify.
            "alertStrategy": {"notificationRateLimit": {"period": "300s"}, "autoClose": "1800s"},
            "notificationChannels": [],
        }

    metric_filter = f'metric.type="{template.metric}" AND {base_filter}'
    aggregation = {
        "alignmentPeriod": "300s",
        "perSeriesAligner": template.aligner,
        "crossSeriesReducer": template.reducer,
    }
    threshold = template.threshold
    if template.key == "at-max-instances":
        threshold = float(resource.config["max_instances"])
    condition: dict[str, object] = {
        "filter": metric_filter
        + (f" AND {template.extra_filter}" if template.extra_filter else ""),
        "aggregations": [aggregation],
        "comparison": template.comparison,
        "thresholdValue": threshold,
        "duration": _seconds(template.duration_seconds),
        "trigger": {"count": 1},
    }
    if template.ratio:
        condition["denominatorFilter"] = metric_filter + (
            f" AND {template.denominator_filter}" if template.denominator_filter else ""
        )
        condition["denominatorAggregations"] = [aggregation]
    return {
        "displayName": title,
        "documentation": documentation,
        "userLabels": labels,
        "severity": template.severity,
        "combiner": "OR",
        "conditions": [{"displayName": template.summary, "conditionThreshold": condition}],
        "alertStrategy": {"autoClose": "1800s"},
        "notificationChannels": [],
    }
