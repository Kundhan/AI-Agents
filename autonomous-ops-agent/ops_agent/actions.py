"""Approved changes: plans, guardrails, simulation and the live executor for the action agent.

Every change goes through the same steps, enforced here rather than in a prompt:

  1. plan       the current value and the proposed value of every field, checked against
                LIMITS. Live mode also asks Cloud Run to validate the change (validate_only).
  2. approval   the tool pauses with ADK's request_confirmation; the person sees the plan in
                the ADK web UI and approves or rejects it.
  3. re-check   on approval the plan is computed again; if anything changed since it was shown,
                nothing is applied.
  4. apply      local mode records the change in this conversation only (simulated: nothing in
                Google Cloud changes, but the agents then see the new settings). Live mode
                applies it as the ops-actor service account, through short-lived impersonation,
                and only when OPS_ALLOW_CHANGES=true.
  5. record     every proposal, approval, rejection and change goes into the change history.

One change per approval, only on resources that exist in the inventory.
"""

from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import logging
import re
from dataclasses import asdict, dataclass, field
from functools import cache

from . import settings
from .alerting import TEMPLATES, coverage, draft_policy, templates_for
from .sources import AlertPolicy, Resource, TelemetrySource, find_resource

log = logging.getLogger(__name__)

# Bounds for this demo project. Cloud Run allows more; these keep a mistaken or manipulated
# request from running up cost or taking a service down.
LIMITS = {
    "memory_mib": (128, 2048),
    "cpu": ("1", "2"),
    "max_instances": (1, 10),
    "min_instances": (0, 2),
    "concurrency": (1, 80),
    "request_timeout_seconds": (1, 300),
    "task_timeout_seconds": (10, 3600),
    "max_retries": (0, 5),
}

OVERLAY_KEY = "simulated_changes"
HISTORY_KEY = "change_history"
PENDING_KEY = "pending_changes"


class Refused(ValueError):
    """The change breaks a guardrail; the message says which."""


@dataclass
class Plan:
    action: str
    resource: str
    resource_type: str
    changes: dict[str, dict]  # field -> {"from": current, "to": proposed}
    notes: list[str] = field(default_factory=list)
    policy: dict | None = None  # create_alert_policy: the policy to create
    policy_name: str = ""  # update_alert_policy: the policy's resource name, if known

    def fingerprint(self) -> str:
        body = json.dumps(
            {"a": self.action, "r": self.resource, "c": self.changes, "p": self.policy},
            sort_keys=True,
            default=str,
        )
        return hashlib.sha256(body.encode()).hexdigest()[:16]

    def summary(self) -> str:
        lines = [f"{self.action} on {self.resource}:"]
        for name, change in self.changes.items():
            lines.append(f"  {name}: {change['from']} -> {change['to']}")
        lines += [f"  note: {n}" for n in self.notes]
        return "\n".join(lines)


# --- Parsing and limits -------------------------------------------------------------------


def memory_mib(text: str) -> int:
    m = re.fullmatch(r"\s*(\d+)\s*(Mi|Gi|M|G)\s*", str(text))
    if not m:
        raise Refused(f"Memory must look like 512Mi or 1Gi, not '{text}'.")
    value, unit = int(m.group(1)), m.group(2)
    return value * 1024 if unit.startswith("G") else value


def seconds(text: str | int) -> int:
    if isinstance(text, int):
        return text
    m = re.fullmatch(r"\s*(\d+)\s*s?\s*", str(text))
    return int(m.group(1)) if m else 0


def _within(name: str, value: int, problems: list[str]) -> int:
    """Notes a value outside LIMITS in problems (so every one is reported at once)."""
    low, high = LIMITS[name]
    if not low <= value <= high:
        problems.append(f"{name} must be between {low} and {high} in this project, not {value}.")
    return value


def _refuse_if(problems: list[str]) -> None:
    if problems:
        raise Refused(" ".join(problems))


def _change(changes: dict, name: str, current, proposed) -> None:
    if str(current) != str(proposed):
        changes[name] = {"from": current, "to": proposed}


def _require_changes(plan: Plan) -> Plan:
    if not plan.changes:
        raise Refused("Nothing to change: the proposed values match the current ones.")
    return plan


# --- Plans --------------------------------------------------------------------------------


def plan_service_change(
    resource: Resource,
    memory: str = "",
    cpu: str = "",
    max_instances: int | None = None,
    min_instances: int | None = None,
    concurrency: int | None = None,
    request_timeout_seconds: int | None = None,
) -> Plan:
    if resource.type != "cloud_run_service":
        raise Refused(f"'{resource.name}' is a {resource.type}, not a Cloud Run service.")
    c = resource.config
    changes: dict[str, dict] = {}
    notes = []
    problems: list[str] = []
    if memory:
        _within("memory_mib", memory_mib(memory), problems)
        _change(changes, "memory", c.get("memory", ""), memory.strip())
    if cpu:
        if str(cpu) not in LIMITS["cpu"]:
            problems.append(f"cpu must be one of {', '.join(LIMITS['cpu'])} in this project.")
        _change(changes, "cpu", c.get("cpu", ""), str(cpu))
    new_max = c.get("max_instances")
    if max_instances is not None:
        new_max = _within("max_instances", int(max_instances), problems)
        _change(changes, "max_instances", c.get("max_instances"), new_max)
    new_min = c.get("min_instances", 0)
    if min_instances is not None:
        new_min = _within("min_instances", int(min_instances), problems)
        _change(changes, "min_instances", c.get("min_instances"), new_min)
        if new_min > 0:
            notes.append("Minimum instances above 0 are billed even when idle.")
    if new_max is not None and new_min is not None and int(new_min) > int(new_max):
        problems.append("min_instances cannot be above max_instances.")
    if concurrency is not None:
        value = _within("concurrency", int(concurrency), problems)
        _change(changes, "concurrency", c.get("concurrency"), value)
    if request_timeout_seconds is not None:
        value = _within("request_timeout_seconds", int(request_timeout_seconds), problems)
        _change(changes, "request_timeout", c.get("request_timeout", ""), f"{value}s")
    _refuse_if(problems)
    if changes:
        notes.append("Cloud Run deploys a new revision with these settings; traffic moves to it.")
    return _require_changes(
        Plan("change_service_settings", resource.name, resource.type, changes, notes)
    )


def plan_job_change(
    resource: Resource,
    memory: str = "",
    task_timeout_seconds: int | None = None,
    max_retries: int | None = None,
) -> Plan:
    if resource.type != "cloud_run_job":
        raise Refused(f"'{resource.name}' is a {resource.type}, not a Cloud Run job.")
    c = resource.config
    changes: dict[str, dict] = {}
    problems: list[str] = []
    if memory:
        _within("memory_mib", memory_mib(memory), problems)
        _change(changes, "memory", c.get("memory", ""), memory.strip())
    if task_timeout_seconds is not None:
        value = _within("task_timeout_seconds", int(task_timeout_seconds), problems)
        _change(changes, "task_timeout", c.get("task_timeout", ""), f"{value}s")
    if max_retries is not None:
        value = _within("max_retries", int(max_retries), problems)
        _change(changes, "max_retries", c.get("max_retries"), value)
    _refuse_if(problems)
    notes = ["Applies from the next execution; a running execution is not affected."]
    return _require_changes(
        Plan("change_job_settings", resource.name, resource.type, changes, notes)
    )


def _channels(source: TelemetrySource, wanted: list[str]) -> list[dict]:
    known = {c["name"]: c for c in source.notification_channels()}
    by_display = {c["display_name"]: c for c in known.values()}
    out = []
    for w in wanted:
        channel = known.get(w) or by_display.get(w)
        if channel is None:
            raise Refused(
                f"No notification channel '{w}'. Use list_notification_channels; "
                f"known: {', '.join(by_display) or 'none'}."
            )
        out.append(channel)
    return out


def plan_create_policy(
    source: TelemetrySource,
    resource: Resource,
    policy_key: str,
    notification_channels: list[str],
    project_id: str,
    arch=None,
) -> Plan:
    template = TEMPLATES.get(policy_key)
    available = [t.key for t in templates_for(resource, source)]
    if template is None or policy_key not in available:
        raise Refused(
            f"No recommended policy '{policy_key}' for '{resource.name}'. "
            f"Available: {', '.join(available)}."
        )
    if not notification_channels:
        raise Refused("A new policy needs at least one notification channel, or nobody is told.")
    channels = _channels(source, notification_channels)
    existing = coverage(resource, template, source.alert_policies())
    if existing["alerted"]:
        names = ", ".join(p["display_name"] for p in existing["policies"])
        raise Refused(f"Already covered by {names}; creating another would duplicate alerts.")
    policy = draft_policy(template, resource, project_id, arch)
    policy["notificationChannels"] = [c["name"] for c in channels]
    notes = [f"Notifies: {', '.join(c['display_name'] for c in channels)}."]
    if existing["policies"]:
        names = ", ".join(p["display_name"] for p in existing["policies"])
        notes.append(f"{names} also watches this but notifies nobody or is disabled.")
    changes = {
        "alert policy": {"from": "none", "to": policy["displayName"]},
        "notification channels": {"from": [], "to": [c["display_name"] for c in channels]},
    }
    return Plan("create_alert_policy", resource.name, resource.type, changes, notes, policy=policy)


def plan_update_policy(
    source: TelemetrySource,
    display_name: str,
    enabled: bool | None = None,
    add_notification_channels: list[str] | None = None,
) -> Plan:
    matches = [p for p in source.alert_policies() if p.display_name == display_name]
    if not matches:
        known = ", ".join(p.display_name for p in source.alert_policies())
        raise Refused(f"No alert policy named '{display_name}'. Known: {known}.")
    if len(matches) > 1:
        raise Refused(f"More than one policy is named '{display_name}'; rename one first.")
    policy = matches[0]
    changes: dict[str, dict] = {}
    if enabled is not None:
        _change(changes, "enabled", policy.enabled, bool(enabled))
    if add_notification_channels:
        channels = _channels(source, add_notification_channels)
        names = [c["display_name"] for c in channels]
        changes["notification channels added"] = {"from": policy.notification_channels, "to": names}
    plan = Plan(
        "update_alert_policy", display_name, "alert_policy", changes, policy_name=policy.name
    )
    if add_notification_channels:
        plan.policy = {"add_channels": [c["name"] for c in channels]}
    return _require_changes(plan)


# --- Simulation (local mode) --------------------------------------------------------------


class SimulatedSource:
    """A source with this conversation's simulated changes applied on top. Metrics and logs
    are unchanged: a simulated change cannot show its effect on traffic."""

    def __init__(self, base: TelemetrySource, overlay: dict) -> None:
        self._base = base
        self._overlay = overlay
        self.mode = base.mode
        for attr in ("scenario", "description", "synthetic"):
            if hasattr(base, attr):
                setattr(self, attr, getattr(base, attr))

    def list_resources(self) -> list[Resource]:
        patches = self._overlay.get("configs", {})
        return [
            Resource(r.type, r.name, r.region, {**r.config, **patches.get(r.name, {})})
            for r in self._base.list_resources()
        ]

    def alert_policies(self) -> list[AlertPolicy]:
        updates = self._overlay.get("policies", {})
        out = []
        for p in self._base.alert_policies():
            u = updates.get(p.display_name, {})
            out.append(
                AlertPolicy(
                    display_name=p.display_name,
                    enabled=u.get("enabled", p.enabled),
                    severity=p.severity,
                    notification_channels=p.notification_channels + u.get("added_channels", 0),
                    conditions=p.conditions,
                    name=p.name,
                )
            )
        for created in self._overlay.get("created_policies", []):
            out.append(AlertPolicy(**created))
        return out

    def __getattr__(self, name):  # time_series, logs, other_assets, notification_channels
        return getattr(self._base, name)


def simulate(overlay: dict, plan: Plan) -> dict:
    """The overlay with the plan applied. Returns a new dict (ADK tracks state by assignment)."""
    out = copy.deepcopy(overlay) or {}
    if plan.action in ("change_service_settings", "change_job_settings"):
        patch = out.setdefault("configs", {}).setdefault(plan.resource, {})
        for name, change in plan.changes.items():
            patch[name] = change["to"]
    elif plan.action == "create_alert_policy":
        condition = plan.policy["conditions"][0]
        body = condition.get("conditionThreshold") or condition.get("conditionMatchedLog")
        kind = "threshold" if "conditionThreshold" in condition else "log_match"
        out.setdefault("created_policies", []).append(
            {
                "display_name": plan.policy["displayName"],
                "enabled": True,
                "severity": plan.policy["severity"],
                "notification_channels": len(plan.policy["notificationChannels"]),
                "conditions": [
                    {
                        "display_name": condition["displayName"],
                        "kind": kind,
                        "filter": body["filter"],
                    }
                ],
                "name": f"simulated/{plan.policy['displayName']}",
            }
        )
    elif plan.action == "update_alert_policy":
        u = out.setdefault("policies", {}).setdefault(plan.resource, {})
        if "enabled" in plan.changes:
            u["enabled"] = plan.changes["enabled"]["to"]
        if plan.policy and plan.policy.get("add_channels"):
            u["added_channels"] = u.get("added_channels", 0) + len(plan.policy["add_channels"])
    return out


# --- Live executor ------------------------------------------------------------------------


@cache
def _actor_credentials():
    import google.auth
    from google.auth import impersonated_credentials

    source, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
    return impersonated_credentials.Credentials(
        source_credentials=source,
        target_principal=settings.actor_service_account(),
        target_scopes=["https://www.googleapis.com/auth/cloud-platform"],
        lifetime=900,
    )


class LiveActor:
    """Applies approved plans to the project as the ops-actor service account."""

    def __init__(self, project_id: str, region: str, clients: dict | None = None) -> None:
        self.project_id = project_id
        self.region = region
        self._clients = clients

    def clients(self) -> dict:
        if self._clients is None:
            from google.cloud import monitoring_v3, run_v2

            creds = _actor_credentials()
            self._clients = {
                "services": run_v2.ServicesClient(credentials=creds),
                "jobs": run_v2.JobsClient(credentials=creds),
                "alerts": monitoring_v3.AlertPolicyServiceClient(credentials=creds),
            }
        return self._clients

    def _name(self, kind: str, name: str) -> str:
        return f"projects/{self.project_id}/locations/{self.region}/{kind}/{name}"

    def _service_with(self, plan: Plan):
        svc = self.clients()["services"].get_service(name=self._name("services", plan.resource))
        template = svc.template
        container = template.containers[0]
        for name, change in plan.changes.items():
            to = change["to"]
            if name == "memory":
                container.resources.limits["memory"] = to
            elif name == "cpu":
                container.resources.limits["cpu"] = to
            elif name == "max_instances":
                template.scaling.max_instance_count = int(to)
            elif name == "min_instances":
                template.scaling.min_instance_count = int(to)
            elif name == "concurrency":
                template.max_instance_request_concurrency = int(to)
            elif name == "request_timeout":
                template.timeout = dt.timedelta(seconds=seconds(to))
        template.revision = ""  # let Cloud Run name the new revision
        return svc

    def _job_with(self, plan: Plan):
        job = self.clients()["jobs"].get_job(name=self._name("jobs", plan.resource))
        task = job.template.template
        for name, change in plan.changes.items():
            to = change["to"]
            if name == "memory":
                task.containers[0].resources.limits["memory"] = to
            elif name == "task_timeout":
                task.timeout = dt.timedelta(seconds=seconds(to))
            elif name == "max_retries":
                task.max_retries = int(to)
        return job

    def validate(self, plan: Plan) -> str:
        """Cloud Run's own dry run (validate_only); nothing is changed."""
        if plan.action == "change_service_settings":
            self.clients()["services"].update_service(
                request={"service": self._service_with(plan), "validate_only": True}
            )
            return "Cloud Run validated the change (validate_only)."
        if plan.action == "change_job_settings":
            self.clients()["jobs"].update_job(
                request={"job": self._job_with(plan), "validate_only": True}
            )
            return "Cloud Run validated the change (validate_only)."
        return "Cloud Monitoring has no validate-only call; the plan was checked locally."

    def apply(self, plan: Plan) -> dict:
        if plan.action == "change_service_settings":
            op = self.clients()["services"].update_service(
                request={"service": self._service_with(plan)}
            )
            svc = op.result(timeout=300)
            return {"latest_revision": svc.latest_ready_revision.rsplit("/", 1)[-1]}
        if plan.action == "change_job_settings":
            op = self.clients()["jobs"].update_job(request={"job": self._job_with(plan)})
            op.result(timeout=300)
            return {"job": plan.resource}
        if plan.action == "create_alert_policy":
            from google.cloud import monitoring_v3

            created = self.clients()["alerts"].create_alert_policy(
                name=f"projects/{self.project_id}",
                alert_policy=monitoring_v3.AlertPolicy.from_json(json.dumps(plan.policy)),
            )
            return {"policy": created.name}
        if plan.action == "update_alert_policy":
            alerts = self.clients()["alerts"]
            policy = alerts.get_alert_policy(name=plan.policy_name)
            mask = []
            if "enabled" in plan.changes:
                policy.enabled = bool(plan.changes["enabled"]["to"])
                mask.append("enabled")
            if plan.policy and plan.policy.get("add_channels"):
                for channel in plan.policy["add_channels"]:
                    if channel not in policy.notification_channels:
                        policy.notification_channels.append(channel)
                mask.append("notification_channels")
            updated = alerts.update_alert_policy(alert_policy=policy, update_mask={"paths": mask})
            return {"policy": updated.name}
        raise Refused(f"Unknown action {plan.action}")


def history_entry(plan: Plan, status: str, mode: str, detail: str = "") -> dict:
    return {
        "time": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
        "action": plan.action,
        "resource": plan.resource,
        "changes": plan.changes,
        "status": status,
        "mode": mode,
        "detail": detail,
    }


def plan_as_dict(plan: Plan) -> dict:
    out = asdict(plan)
    if plan.action != "create_alert_policy":
        out.pop("policy", None)
    out.pop("policy_name", None)
    return out


def resolve(source: TelemetrySource, name: str) -> Resource:
    resource = find_resource(source, name)
    if resource is None:
        known = ", ".join(r.name for r in source.list_resources())
        raise Refused(f"No resource named '{name}'. Known: {known}.")
    return resource
