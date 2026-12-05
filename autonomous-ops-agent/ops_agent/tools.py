"""Read-only tools for the monitor and alerting subagents.

Every tool says where its data came from (local recording or the live project) and only
accepts resource names that exist in the inventory, so the agent cannot ask about, or
report on, something it guessed.
"""

from __future__ import annotations

from typing import Any

from google.adk.tools import ToolContext

from . import architecture, settings
from .alerting import TEMPLATES, draft_policy, find_gaps, policy_problems, templates_for, triage
from .health import check_project
from .metrics import SPECS, specs_for
from .sources import (
    SEVERITY_ORDER,
    FixtureError,
    FixtureSource,
    TelemetrySource,
    available_scenarios,
    find_resource,
    get_source,
)

SCENARIO_KEY = "ops_scenario"
SIMULATED_KEY = "simulated_changes"  # actions.OVERLAY_KEY
MAX_POINTS = 24


def _source(tool_context: ToolContext | None) -> TelemetrySource:
    scenario = tool_context.state.get(SCENARIO_KEY) if tool_context is not None else None
    source = get_source(scenario)
    overlay = tool_context.state.get(SIMULATED_KEY) if tool_context is not None else None
    if overlay and source.mode == "local":
        # Changes the action agent simulated in this conversation.
        from .actions import SimulatedSource

        return SimulatedSource(source, overlay)
    return source


def _where(source: TelemetrySource) -> dict[str, Any]:
    if source.mode == "local" and hasattr(source, "scenario"):
        return {
            "data_source": "recorded incident (local mode)",
            "scenario": source.scenario,
            "scenario_description": source.description,
            "hand_written_example": source.synthetic,
            **(
                {
                    "includes_simulated_changes": "settings changed by the action agent in this "
                    "conversation (simulated; metrics and logs are as recorded)"
                }
                if getattr(source, "_overlay", None)
                else {}
            ),
        }
    return {"data_source": "live project", "project": settings.project_id()}


def _unknown(source: TelemetrySource, name: str) -> dict[str, Any]:
    return {
        "error": f"No resource named '{name}' in the inventory. Use one of the names below.",
        "known_resources": [r.name for r in source.list_resources()],
        **_where(source),
    }


def list_project_resources(tool_context: ToolContext) -> dict:
    """Lists everything running in the project: Cloud Run services and jobs, Pub/Sub topics
    and subscriptions (with their key settings), plus a count of other asset types.

    Returns:
        resources: type, exact name, region and settings of each resource the agent checks.
        other_assets: other asset types found in the project, with how many of each.
    """
    source = _source(tool_context)
    return {
        **_where(source),
        "resources": [
            {"type": r.type, "name": r.name, "region": r.region, "config": r.config}
            for r in source.list_resources()
        ],
        "other_assets": source.other_assets(),
    }


def check_project_health(tool_context: ToolContext) -> dict:
    """Checks the health of every Cloud Run service, Cloud Run job and Pub/Sub subscription
    in the project. Each resource gets a status (ok, warning or critical) and signals that
    compare the recent ~20 minutes with earlier in the last hour, with evidence.

    Returns:
        summary: how many resources are critical, warning and ok.
        resources: per resource, its status, settings and signals (name, status, evidence).
        running_without_checks: resources found but not health-checked (e.g. Pub/Sub topics).
    """
    source = _source(tool_context)
    return {**_where(source), **check_project(source)}


def describe_resource(name: str, tool_context: ToolContext) -> dict:
    """Shows one resource's settings and the metrics available for it.

    Args:
        name: exact resource name, as returned by list_project_resources.
    """
    source = _source(tool_context)
    resource = find_resource(source, name)
    if resource is None:
        return _unknown(source, name)
    return {
        **_where(source),
        "type": resource.type,
        "name": resource.name,
        "region": resource.region,
        "config": resource.config,
        "metrics": [
            {"metric": s.metric, "description": s.description} for s in specs_for(resource.type)
        ],
    }


def get_metric(
    resource: str, metric: str, tool_context: ToolContext, window_minutes: int = 60
) -> dict:
    """Reads one metric for one resource as a time series, with min, max and latest values.

    Args:
        resource: exact resource name, as returned by list_project_resources.
        metric: a metric name from describe_resource, e.g. run.googleapis.com/request_count.
        window_minutes: how far back to read, 5 to 1440 (live mode only).
    """
    source = _source(tool_context)
    found = find_resource(source, resource)
    if found is None:
        return _unknown(source, resource)
    spec = SPECS.get(metric)
    if spec is None or spec.resource_type != found.type:
        return {
            "error": f"'{metric}' is not available for {found.type} resources.",
            "available_metrics": [s.metric for s in specs_for(found.type)],
        }
    window = max(5, min(int(window_minutes), 1440))
    series = source.time_series(metric, resource, window)
    out = []
    for s in series:
        values = [p.v for p in s.points]
        out.append(
            {
                "labels": s.labels,
                "min": min(values, default=None),
                "max": max(values, default=None),
                "latest": values[-1] if values else None,
                "points": [{"t": p.t, "v": p.v} for p in s.points[-MAX_POINTS:]],
            }
        )
    return {
        **_where(source),
        "resource": resource,
        "metric": metric,
        "description": spec.description,
        "series": out,
        "note": "" if out else "No data points in the window.",
    }


def read_logs(
    tool_context: ToolContext,
    resource: str = "",
    min_severity: str = "WARNING",
    window_minutes: int = 60,
    limit: int = 20,
) -> dict:
    """Reads recent log entries, newest first. Includes Cloud Run system logs, which hold
    causes that request logs do not show (for example, memory limit exceeded).

    Args:
        resource: exact resource name, or empty for the whole project.
        min_severity: lowest severity to include: DEBUG, INFO, NOTICE, WARNING, ERROR, CRITICAL.
            Use INFO to see success messages, such as a job's summary line.
        window_minutes: how far back to read, 5 to 1440 (live mode only).
        limit: most entries to return, 1 to 100.
    """
    source = _source(tool_context)
    if resource and find_resource(source, resource) is None:
        return _unknown(source, resource)
    severity = min_severity.upper()
    if severity not in SEVERITY_ORDER:
        return {"error": f"min_severity must be one of {', '.join(SEVERITY_ORDER)}"}
    entries = source.logs(
        resource or None,
        severity,
        max(5, min(int(window_minutes), 1440)),
        max(1, min(int(limit), 100)),
    )
    return {
        **_where(source),
        "entries": [
            {
                "timestamp": e.timestamp,
                "severity": e.severity,
                "resource": e.resource,
                "log": e.log_name,
                "message": e.message,
                "fields": e.fields,
            }
            for e in entries
        ],
    }


def list_recorded_incidents() -> dict:
    """Lists the recorded incidents available in local mode, with what each one shows."""
    incidents = []
    for name in available_scenarios():
        try:
            incidents.append({"scenario": name, "description": FixtureSource(name).description})
        except FixtureError as exc:
            incidents.append({"scenario": name, "error": str(exc)})
    return {"mode": settings.mode(), "incidents": incidents}


def use_recorded_incident(scenario: str, tool_context: ToolContext) -> dict:
    """Switches this conversation to another recorded incident (local mode only).

    Args:
        scenario: a name from list_recorded_incidents, e.g. healthy, oom, capacity.
    """
    if settings.mode() != "local":
        return {"error": "Recorded incidents are only used in local mode (OPS_MODE=local)."}
    try:
        source = FixtureSource(scenario)
    except FixtureError as exc:
        return {"error": str(exc)}
    tool_context.state[SCENARIO_KEY] = scenario
    # Simulated changes belong to the incident they were made on.
    tool_context.state[SIMULATED_KEY] = {}
    return {"switched_to": scenario, "description": source.description}


MONITOR_TOOLS = [
    check_project_health,
    list_project_resources,
    describe_resource,
    get_metric,
    read_logs,
    list_recorded_incidents,
    use_recorded_incident,
]


def triage_incidents(tool_context: ToolContext) -> dict:
    """Ranks everything the health check flags, from P1 (users failing or data being lost now)
    to P3 (a risk to watch), and says for each signal whether an existing alert policy would
    have notified someone.

    Returns:
        incidents: per affected resource, its priority and signals (impact, evidence, alerted,
            watching_policies, recommended_policies), most urgent first.
        cascades: from the team's architecture, incidents grouped along a dependency path:
            where the group starts, the unhealthy components downstream of it, affected
            business flows, the owner, escalation contacts and runbooks.
        healthy_resources: resources with nothing to report.
    """
    source = _source(tool_context)
    arch, arch_problems = architecture.for_source(source)
    result = {**_where(source), **triage(source, check_project(source), arch)}
    if arch_problems:
        result["architecture_problems"] = arch_problems
    return result


def list_alert_policies(tool_context: ToolContext) -> dict:
    """Lists the project's Cloud Monitoring alert policies with their conditions, and flags
    problems: policies that are disabled or have no notification channels (nobody is told)."""
    source = _source(tool_context)
    return {
        **_where(source),
        "policies": [
            {
                "display_name": p.display_name,
                "enabled": p.enabled,
                "severity": p.severity,
                "notification_channels": p.notification_channels,
                "conditions": p.conditions,
                "problems": policy_problems(p),
            }
            for p in source.alert_policies()
        ],
    }


def find_alert_gaps(tool_context: ToolContext) -> dict:
    """Compares the alert policies each resource should have with the ones that exist.

    Returns:
        summary: how many recommended policies are covered, weak or missing.
        resources: per resource, each recommended policy (its key for draft_alert_policy), its
            state and the existing policies that watch for it.
    """
    source = _source(tool_context)
    return {**_where(source), **find_gaps(source)}


def draft_alert_policy(resource: str, policy: str, tool_context: ToolContext) -> dict:
    """Drafts one recommended alert policy for one resource, as Cloud Monitoring AlertPolicy
    JSON. Nothing is created: the draft is for a person to review.

    Args:
        resource: exact resource name, as returned by list_project_resources.
        policy: a recommended policy key from find_alert_gaps, e.g. 5xx-rate or dead-lettered.
    """
    source = _source(tool_context)
    found = find_resource(source, resource)
    if found is None:
        return _unknown(source, resource)
    available = [t.key for t in templates_for(found, source)]
    template = TEMPLATES.get(policy)
    if template is None or policy not in available:
        return {
            "error": f"No recommended policy '{policy}' for {found.type} '{resource}'.",
            "available_policies": available,
        }
    return {
        **_where(source),
        "created": False,
        "policy": draft_policy(
            template, found, settings.project_id(), architecture.for_source(source)[0]
        ),
        "to_create": (
            "Add notification channels, save the JSON to a file and run: gcloud monitoring "
            f"policies create --policy-from-file=FILE --project={settings.project_id()}"
        ),
    }


def get_architecture(tool_context: ToolContext, resource: str = "") -> dict:
    """The team's architecture map. For one resource: its owner, escalation contacts (in
    order), runbooks, what it affects and what affects it (each link declared by the team or
    detected from the inventory) and the business flows it is part of. Without a resource: a
    summary of every component and flow, plus anything stale or missing in the map.

    Args:
        resource: exact resource name, or empty for the whole map.
    """
    source = _source(tool_context)
    arch, problems = architecture.for_source(source)
    if arch is None:
        return {"error": "No usable architecture file.", "problems": problems}
    if resource:
        if find_resource(source, resource) is None:
            return _unknown(source, resource)
        return {"architecture_file": arch.path, **architecture.describe(arch, resource)}
    return {
        "architecture_file": arch.path,
        "components": [
            {
                "name": c.name,
                "owner": c.owner,
                "user_facing": c.user_facing,
                "affects": [link.target for link in arch.affects(c.name)],
            }
            for c in arch.components.values()
        ],
        "flows": arch.flows,
        "teams": sorted(arch.teams),
        "problems": problems,
    }


def get_blast_radius(resource: str, tool_context: ToolContext) -> dict:
    """What a failure of one resource can affect, following the team's architecture map:
    every component downstream of it (nearest first), the business flows involved and the
    teams to inform. Use it for "what breaks if X goes down?"

    Args:
        resource: exact resource name, as returned by list_project_resources.
    """
    source = _source(tool_context)
    arch, problems = architecture.for_source(source)
    if arch is None:
        return {"error": "No usable architecture file.", "problems": problems}
    if find_resource(source, resource) is None:
        return _unknown(source, resource)
    return {**_where(source), **architecture.blast_radius(arch, resource)}


ARCHITECTURE_TOOLS = [get_architecture, get_blast_radius]

MONITOR_TOOLS = [*MONITOR_TOOLS, *ARCHITECTURE_TOOLS]

ALERTING_TOOLS = [
    triage_incidents,
    list_alert_policies,
    find_alert_gaps,
    draft_alert_policy,
    list_project_resources,
    *ARCHITECTURE_TOOLS,
]
