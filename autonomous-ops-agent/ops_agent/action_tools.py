"""Tools for the action agent: each change pauses for a person's approval in the ADK web UI.

The first call to a change tool builds the plan and asks for approval (ADK's
request_confirmation). ADK calls the tool again once the person answers; the plan is then
built again and applied only if it is the same plan the person approved.
"""

from __future__ import annotations

import logging

from google.adk.tools import ToolContext

from . import architecture, settings
from .actions import (
    HISTORY_KEY,
    OVERLAY_KEY,
    PENDING_KEY,
    LiveActor,
    Plan,
    Refused,
    history_entry,
    plan_as_dict,
    plan_create_policy,
    plan_job_change,
    plan_service_change,
    plan_update_policy,
    resolve,
    simulate,
)
from .tools import _source, _where, describe_resource, list_alert_policies, list_project_resources

log = logging.getLogger(__name__)


def _record(tool_context: ToolContext, entry: dict) -> None:
    tool_context.state[HISTORY_KEY] = [*tool_context.state.get(HISTORY_KEY, []), entry]
    log.info("ops-agent change %s", entry)


def _mode() -> str:
    return "simulated" if settings.mode() == "local" else "live"


def _actor() -> LiveActor:
    return LiveActor(settings.project_id(), settings.region())


def _run(tool_context: ToolContext, build) -> dict:
    """Plan, ask for approval, re-check and apply one change."""
    mode = _mode()
    if mode == "live" and not settings.allow_changes():
        return {
            "status": "refused",
            "reason": "Changes to the live project are switched off (OPS_ALLOW_CHANGES is not "
            "true). Recommend the change instead.",
        }
    source = _source(tool_context)
    try:
        plan: Plan = build(source)
    except Refused as exc:
        return {"status": "refused", "reason": str(exc), **_where(source)}

    call_id = tool_context.function_call_id or ""
    confirmation = tool_context.tool_confirmation
    pending = dict(tool_context.state.get(PENDING_KEY, {}))

    if confirmation is None:
        validation = "Simulated: nothing in Google Cloud will change."
        if mode == "live":
            try:
                validation = _actor().validate(plan)
            except Exception as exc:  # noqa: BLE001 - report the API's reason, apply nothing
                return {
                    "status": "refused",
                    "reason": f"Dry run failed: {exc}",
                    "plan": plan_as_dict(plan),
                }
        pending[call_id] = plan.fingerprint()
        tool_context.state[PENDING_KEY] = pending
        _record(tool_context, history_entry(plan, "proposed", mode, validation))
        tool_context.request_confirmation(
            hint=f"Approve this change ({mode})?\n{plan.summary()}\n{validation}",
            payload={"plan": plan_as_dict(plan), "mode": mode},
        )
        tool_context.actions.skip_summarization = True
        return {
            "status": "awaiting_approval",
            "mode": mode,
            "plan": plan_as_dict(plan),
            "dry_run": validation,
        }

    approved = pending.pop(call_id, None)
    tool_context.state[PENDING_KEY] = pending
    if not confirmation.confirmed:
        _record(tool_context, history_entry(plan, "rejected", mode))
        return {"status": "rejected", "detail": "The person rejected the change; nothing changed."}
    if approved != plan.fingerprint():
        _record(tool_context, history_entry(plan, "stopped", mode, "changed since approval"))
        return {
            "status": "stopped",
            "detail": "The resource or the plan changed after it was shown for approval, so "
            "nothing was applied. Show the new plan and ask again.",
            "plan": plan_as_dict(plan),
        }

    if mode == "simulated":
        tool_context.state[OVERLAY_KEY] = simulate(tool_context.state.get(OVERLAY_KEY, {}), plan)
        result = {"simulated": True}
    else:
        try:
            result = _actor().apply(plan)
        except Exception as exc:  # noqa: BLE001
            _record(tool_context, history_entry(plan, "failed", mode, str(exc)))
            return {"status": "failed", "detail": str(exc), "plan": plan_as_dict(plan)}
    _record(tool_context, history_entry(plan, "applied", mode, str(result)))
    return {"status": "applied", "mode": mode, "result": result, "plan": plan_as_dict(plan)}


def change_service_settings(
    service: str,
    tool_context: ToolContext,
    memory: str = "",
    cpu: str = "",
    max_instances: int | None = None,
    min_instances: int | None = None,
    concurrency: int | None = None,
    request_timeout_seconds: int | None = None,
) -> dict:
    """Changes a Cloud Run service's settings after a person approves. Pass only the settings
    to change. Shows the current and proposed values and waits for approval.

    Args:
        service: exact Cloud Run service name.
        memory: new memory limit, e.g. 512Mi or 1Gi.
        cpu: new CPU limit, "1" or "2".
        max_instances: new maximum instance count.
        min_instances: new minimum instance count (above 0 is billed while idle).
        concurrency: new maximum concurrent requests per instance.
        request_timeout_seconds: new request timeout in seconds.
    """
    return _run(
        tool_context,
        lambda source: plan_service_change(
            resolve(source, service),
            memory,
            cpu,
            max_instances,
            min_instances,
            concurrency,
            request_timeout_seconds,
        ),
    )


def change_job_settings(
    job: str,
    tool_context: ToolContext,
    memory: str = "",
    task_timeout_seconds: int | None = None,
    max_retries: int | None = None,
) -> dict:
    """Changes a Cloud Run job's settings after a person approves. Pass only the settings to
    change. Shows the current and proposed values and waits for approval.

    Args:
        job: exact Cloud Run job name.
        memory: new memory limit per task, e.g. 1Gi.
        task_timeout_seconds: new task timeout in seconds.
        max_retries: new number of retries per failed task.
    """
    return _run(
        tool_context,
        lambda source: plan_job_change(
            resolve(source, job), memory, task_timeout_seconds, max_retries
        ),
    )


def create_alert_policy(
    resource: str, policy: str, notification_channels: list[str], tool_context: ToolContext
) -> dict:
    """Creates one recommended alert policy after a person approves.

    Args:
        resource: exact resource name.
        policy: recommended policy key. Cloud Run services: 5xx-rate, 429-rate,
            memory-limit-exceeded, memory-high, at-max-instances. Cloud Run jobs:
            failed-executions, failed-task-attempts, zero-record-runs. Pub/Sub subscriptions:
            oldest-unacked-age, push-errors, dead-lettered (messages moved to the dead-letter
            topic), dead-letter-backlog (messages waiting on a dead-letter subscription).
        notification_channels: channel names or display names from list_notification_channels.
    """

    def build(source):
        arch, _ = architecture.for_source(source)
        return plan_create_policy(
            source,
            resolve(source, resource),
            policy,
            notification_channels,
            settings.project_id(),
            arch,
        )

    return _run(tool_context, build)


def update_alert_policy(
    policy_name: str,
    tool_context: ToolContext,
    enabled: bool | None = None,
    add_notification_channels: list[str] | None = None,
) -> dict:
    """Switches an existing alert policy on or off, or adds notification channels to it, after
    a person approves.

    Args:
        policy_name: the policy's display name, as list_alert_policies shows it.
        enabled: true to switch it on, false to switch it off.
        add_notification_channels: channel names or display names to add.
    """
    return _run(
        tool_context,
        lambda source: plan_update_policy(source, policy_name, enabled, add_notification_channels),
    )


def list_notification_channels(tool_context: ToolContext) -> dict:
    """Lists the notification channels alert policies can notify."""
    source = _source(tool_context)
    return {**_where(source), "channels": source.notification_channels()}


def list_change_history(tool_context: ToolContext) -> dict:
    """Every change proposed in this conversation: approved, rejected, applied or stopped."""
    return {"mode": _mode(), "history": tool_context.state.get(HISTORY_KEY, [])}


ACTION_TOOLS = [
    change_service_settings,
    change_job_settings,
    create_alert_policy,
    update_alert_policy,
    list_notification_channels,
    list_change_history,
    describe_resource,
    list_project_resources,
    list_alert_policies,
]
