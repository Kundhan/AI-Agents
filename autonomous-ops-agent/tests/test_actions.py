import datetime as dt
from types import SimpleNamespace

import pytest

from ops_agent import action_tools, actions, tools
from ops_agent.action_agent import action_agent
from ops_agent.actions import LiveActor, Refused, plan_job_change, plan_service_change
from ops_agent.sources import FixtureSource, find_resource


class Confirmation:
    def __init__(self, confirmed):
        self.confirmed = confirmed


class FakeContext:
    """Enough of ADK's ToolContext for the approval flow."""

    def __init__(self, scenario="healthy"):
        self.state = {tools.SCENARIO_KEY: scenario}
        self.function_call_id = "call-1"
        self.tool_confirmation = None
        self.requested = None
        self.actions = SimpleNamespace(skip_summarization=False)

    def request_confirmation(self, hint=None, payload=None):
        self.requested = {"hint": hint, "payload": payload}

    def answer(self, confirmed):
        self.tool_confirmation = Confirmation(confirmed)
        return self


@pytest.fixture(autouse=True)
def local_mode(monkeypatch):
    monkeypatch.setenv("OPS_MODE", "local")
    monkeypatch.setenv("OPS_SCENARIO", "healthy")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "test-project")
    monkeypatch.delenv("OPS_ALLOW_CHANGES", raising=False)


def api(scenario="healthy"):
    return find_resource(FixtureSource(scenario), "demo-api")


# Plans and limits


def test_service_plan_shows_from_and_to():
    plan = plan_service_change(api("oom"), memory="512Mi")
    assert plan.changes == {"memory": {"from": "256Mi", "to": "512Mi"}}
    assert any("new revision" in n for n in plan.notes)


@pytest.mark.parametrize(
    "kwargs,reason",
    [
        ({"memory": "64Gi"}, "memory_mib"),
        ({"memory": "lots"}, "512Mi or 1Gi"),
        ({"cpu": "8"}, "cpu must be one of"),
        ({"max_instances": 500}, "max_instances must be between"),
        ({"concurrency": 0}, "concurrency must be between"),
        ({"min_instances": 2, "max_instances": 1}, "cannot be above"),
        ({"request_timeout_seconds": 3600}, "request_timeout_seconds"),
        ({"memory": "256Mi"}, "Nothing to change"),
    ],
)
def test_service_plans_outside_the_limits_are_refused(kwargs, reason):
    with pytest.raises(Refused, match=reason):
        plan_service_change(api(), **kwargs)


def test_every_limit_problem_is_reported_at_once():
    # Reporting only the first one let the agent offer another refused value as the fix.
    with pytest.raises(Refused) as exc:
        plan_service_change(api(), memory="8Gi", max_instances=100)
    assert "memory_mib" in str(exc.value) and "max_instances" in str(exc.value)
    job = find_resource(FixtureSource("timeout"), "demo-job")
    with pytest.raises(Refused) as exc:
        plan_job_change(job, task_timeout_seconds=9999, max_retries=50)
    assert "task_timeout_seconds" in str(exc.value) and "max_retries" in str(exc.value)


def test_create_alert_policy_lists_every_policy_key():
    from ops_agent.alerting import TEMPLATES

    doc = action_tools.create_alert_policy.__doc__
    assert [k for k in TEMPLATES if k not in doc] == []


def test_min_instances_cost_is_noted():
    plan = plan_service_change(api(), min_instances=1)
    assert any("billed" in n for n in plan.notes)


def test_job_plan_and_wrong_resource_type():
    job = find_resource(FixtureSource("timeout"), "demo-job")
    plan = plan_job_change(job, task_timeout_seconds=300)
    assert plan.changes["task_timeout"]["to"] == "300s"
    with pytest.raises(Refused, match="not a Cloud Run service"):
        plan_service_change(job, memory="1Gi")
    with pytest.raises(Refused, match="not a Cloud Run job"):
        plan_job_change(api(), max_retries=1)


# The approval flow


def test_a_change_waits_for_approval_and_changes_nothing_yet():
    ctx = FakeContext("oom")
    result = action_tools.change_service_settings("demo-api", ctx, memory="512Mi")
    assert result["status"] == "awaiting_approval"
    assert result["mode"] == "simulated"
    assert "256Mi -> 512Mi" in ctx.requested["hint"]
    assert ctx.actions.skip_summarization is True
    assert tools.describe_resource("demo-api", ctx)["config"]["memory"] == "256Mi"
    assert [h["status"] for h in ctx.state[actions.HISTORY_KEY]] == ["proposed"]


def test_an_approved_change_is_simulated_and_visible_to_the_other_tools():
    ctx = FakeContext("oom")
    action_tools.change_service_settings("demo-api", ctx, memory="512Mi")
    result = action_tools.change_service_settings("demo-api", ctx.answer(True), memory="512Mi")
    assert result["status"] == "applied" and result["result"] == {"simulated": True}
    described = tools.describe_resource("demo-api", ctx)
    assert described["config"]["memory"] == "512Mi"
    assert "includes_simulated_changes" in described
    assert [h["status"] for h in ctx.state[actions.HISTORY_KEY]] == ["proposed", "applied"]
    # Another conversation does not see it.
    assert tools.describe_resource("demo-api", FakeContext("oom"))["config"]["memory"] == "256Mi"


def test_a_rejected_change_changes_nothing():
    ctx = FakeContext("oom")
    action_tools.change_service_settings("demo-api", ctx, memory="512Mi")
    result = action_tools.change_service_settings("demo-api", ctx.answer(False), memory="512Mi")
    assert result["status"] == "rejected"
    assert tools.describe_resource("demo-api", ctx)["config"]["memory"] == "256Mi"
    assert ctx.state[actions.HISTORY_KEY][-1]["status"] == "rejected"


def test_nothing_is_applied_if_the_plan_changed_after_approval():
    ctx = FakeContext("oom")
    action_tools.change_service_settings("demo-api", ctx, memory="512Mi")
    ctx.answer(True)
    # Something else changed the service between the prompt and the approval.
    ctx.state[actions.OVERLAY_KEY] = {"configs": {"demo-api": {"memory": "384Mi"}}}
    result = action_tools.change_service_settings("demo-api", ctx, memory="512Mi")
    assert result["status"] == "stopped"
    assert tools.describe_resource("demo-api", ctx)["config"]["memory"] == "384Mi"


def test_refusals_do_not_ask_for_approval():
    ctx = FakeContext()
    result = action_tools.change_service_settings("demo-api", ctx, max_instances=100)
    assert result["status"] == "refused" and ctx.requested is None
    assert action_tools.change_service_settings("nope", ctx, memory="1Gi")["status"] == "refused"


def test_switching_incidents_clears_simulated_changes():
    ctx = FakeContext("oom")
    action_tools.change_service_settings("demo-api", ctx, memory="512Mi")
    action_tools.change_service_settings("demo-api", ctx.answer(True), memory="512Mi")
    tools.use_recorded_incident("capacity", ctx)
    assert tools.describe_resource("demo-api", ctx)["config"]["memory"] == "256Mi"


# Alert policies


def test_creating_a_policy_closes_the_gap():
    ctx = FakeContext("poison")
    args = ("orders-push", "dead-lettered", ["Orders on-call pager (example)"])
    first = action_tools.create_alert_policy(*args, ctx)
    assert first["status"] == "awaiting_approval"
    assert first["plan"]["policy"]["notificationChannels"] == [
        "projects/gcp-operations-agent/notificationChannels/4402917865503112081"
    ]
    assert "Escalation" in first["plan"]["policy"]["documentation"]["content"]
    assert action_tools.create_alert_policy(*args, ctx.answer(True))["status"] == "applied"
    gaps = tools.find_alert_gaps(ctx)
    state = {
        (r["name"], x["policy"]): x["state"] for r in gaps["resources"] for x in r["recommended"]
    }
    assert state[("orders-push", "dead-lettered")] == "covered"


def test_a_policy_needs_a_known_channel_and_must_not_duplicate():
    ctx = FakeContext()
    assert (
        "at least one"
        in action_tools.create_alert_policy("demo-api", "429-rate", [], ctx)["reason"]
    )
    assert (
        "No notification channel"
        in action_tools.create_alert_policy("demo-api", "429-rate", ["nobody"], ctx)["reason"]
    )
    assert (
        "Already covered"
        in action_tools.create_alert_policy(
            "demo-api", "5xx-rate", ["Orders on-call pager (example)"], ctx
        )["reason"]
    )


def test_enabling_a_policy_and_adding_a_channel():
    ctx = FakeContext("push-errors")
    action_tools.update_alert_policy("orders backlog age", ctx, enabled=True)
    action_tools.update_alert_policy("orders backlog age", ctx.answer(True), enabled=True)
    ctx2 = FakeContext()
    action_tools.update_alert_policy(
        "Cloud Run job failures", ctx2, add_notification_channels=["Data on-call pager (example)"]
    )
    action_tools.update_alert_policy(
        "Cloud Run job failures",
        ctx2.answer(True),
        add_notification_channels=["Data on-call pager (example)"],
    )
    policies = {p["display_name"]: p for p in tools.list_alert_policies(ctx)["policies"]}
    assert policies["orders backlog age"]["enabled"] is True
    policies2 = {p["display_name"]: p for p in tools.list_alert_policies(ctx2)["policies"]}
    assert policies2["Cloud Run job failures"]["problems"] == []
    assert (
        "Nothing to change"
        in action_tools.update_alert_policy("demo-api 5xx error rate", FakeContext(), enabled=True)[
            "reason"
        ]
    )


# Live mode


def test_live_changes_are_off_unless_allowed(monkeypatch):
    monkeypatch.setenv("OPS_MODE", "live")
    result = action_tools.change_service_settings("demo-api", FakeContext(), memory="512Mi")
    assert result["status"] == "refused" and "OPS_ALLOW_CHANGES" in result["reason"]


class FakeOperation:
    def __init__(self, value):
        self.value = value

    def result(self, timeout=None):
        return self.value


class FakeServices:
    def __init__(self):
        from google.cloud import run_v2

        self.service = run_v2.Service(
            name="projects/p/locations/r/services/demo-api",
            latest_ready_revision="projects/p/locations/r/services/demo-api/revisions/demo-api-00004",
            template=run_v2.RevisionTemplate(
                revision="demo-api-00003",
                containers=[
                    run_v2.Container(
                        resources=run_v2.ResourceRequirements(
                            limits={"memory": "256Mi", "cpu": "1"}
                        )
                    )
                ],
                scaling=run_v2.RevisionScaling(max_instance_count=2),
            ),
        )
        self.requests = []

    def get_service(self, name):
        from google.cloud import run_v2

        return run_v2.Service.deserialize(run_v2.Service.serialize(self.service))

    def update_service(self, request):
        self.requests.append(request)
        return FakeOperation(request["service"])


def test_live_actor_validates_then_applies_only_the_planned_fields():
    services = FakeServices()
    actor = LiveActor("p", "r", clients={"services": services})
    plan = plan_service_change(api(), memory="512Mi", max_instances=4, request_timeout_seconds=60)
    assert "validated" in actor.validate(plan)
    assert services.requests[0]["validate_only"] is True
    actor.apply(plan)
    sent = services.requests[1]["service"]
    assert "validate_only" not in services.requests[1]
    assert sent.template.containers[0].resources.limits["memory"] == "512Mi"
    assert sent.template.containers[0].resources.limits["cpu"] == "1"  # untouched
    assert sent.template.scaling.max_instance_count == 4
    assert sent.template.timeout == dt.timedelta(seconds=60)
    assert sent.template.revision == ""  # Cloud Run names the new revision


def test_live_mode_applies_through_the_actor(monkeypatch):
    monkeypatch.setenv("OPS_MODE", "live")
    monkeypatch.setenv("OPS_ALLOW_CHANGES", "true")
    source = FixtureSource("oom")
    monkeypatch.setattr(action_tools, "_source", lambda ctx: source)
    services = FakeServices()
    monkeypatch.setattr(
        action_tools, "_actor", lambda: LiveActor("p", "r", clients={"services": services})
    )
    ctx = FakeContext("oom")
    first = action_tools.change_service_settings("demo-api", ctx, memory="512Mi")
    assert first["mode"] == "live" and "validated" in first["dry_run"]
    result = action_tools.change_service_settings("demo-api", ctx.answer(True), memory="512Mi")
    assert result["status"] == "applied"
    assert result["result"] == {"latest_revision": "demo-api-00004"}


def test_the_actor_impersonates_ops_actor_by_default():
    from ops_agent import settings

    assert settings.actor_service_account() == "ops-actor@test-project.iam.gserviceaccount.com"


def test_action_agent_tools():
    names = {t.__name__ for t in action_agent.tools}
    assert {
        "change_service_settings",
        "change_job_settings",
        "create_alert_policy",
        "update_alert_policy",
        "list_change_history",
    } <= names
    assert "check_project_health" not in names  # it does not diagnose
