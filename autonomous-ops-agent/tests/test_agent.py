from ops_agent import live
from ops_agent.agent import app, root_agent
from ops_agent.alerting_agent import alerting_agent
from ops_agent.monitor_agent import monitor_agent


def test_coordinator_has_no_tools_and_delegates():
    assert root_agent.tools == []
    assert root_agent.generate_content_config.thinking_config.thinking_budget == 0
    assert [a.name for a in root_agent.sub_agents] == ["monitor", "alerting", "action"]
    assert app.root_agent is root_agent


def test_monitor_tools_are_read_only():
    names = {t.__name__ for t in monitor_agent.tools}
    assert names == {
        "check_project_health",
        "list_project_resources",
        "describe_resource",
        "get_metric",
        "read_logs",
        "list_recorded_incidents",
        "use_recorded_incident",
        "get_architecture",
        "get_blast_radius",
    }


def test_alerting_tools_are_read_only():
    names = {t.__name__ for t in alerting_agent.tools}
    assert names == {
        "triage_incidents",
        "list_alert_policies",
        "find_alert_gaps",
        "draft_alert_policy",
        "list_project_resources",
        "get_architecture",
        "get_blast_radius",
    }


def test_model_uses_vertex_ai_in_the_configured_project(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "some-project")
    from ops_agent.model import gemini

    model = gemini()
    assert model.model == "gemini-3.8-flash"
    assert model.client_kwargs == {
        "enterprise": True,
        "project": "some-project",
        "location": "global",
        "http_options": {"timeout": 120_000},
    }
    assert model.retry_options.attempts == 3


def test_live_helpers():
    assert live.asset_kind("run.googleapis.com/Service") == "cloud_run_service"
    assert live.asset_kind("run.googleapis.com/Revision") is None
    assert live.short_log_name("projects/p/logs/run.googleapis.com%2Fstderr") == (
        "run.googleapis.com/stderr"
    )
    assert live.resource_filter("cloud_run_job", "demo-job") == (
        'resource.type="cloud_run_job" AND resource.labels.job_name="demo-job"'
    )
    assert live._split_payload({"message": "hi", "n": 1}) == ("hi", {"n": 1})
    assert live._split_payload("plain") == ("plain", {})


def test_live_alert_policies_are_read_as_ours():
    from google.cloud import monitoring_v3 as m

    condition = m.AlertPolicy.Condition
    policy = m.AlertPolicy(
        name="projects/p/alertPolicies/1",
        display_name="api errors",
        severity=m.AlertPolicy.Severity.ERROR,
        notification_channels=["projects/p/notificationChannels/1"],
        conditions=[
            condition(
                display_name="5xx",
                condition_threshold=condition.MetricThreshold(filter='metric.type="x"'),
            ),
            condition(
                display_name="oom",
                condition_matched_log=condition.LogMatch(filter='textPayload:"Memory limit"'),
            ),
        ],
    )
    ours = live.policy_from_proto(policy)
    assert ours.enabled is True  # an unset enabled field means enabled
    assert ours.severity == "ERROR"
    assert ours.notification_channels == 1
    assert [c["kind"] for c in ours.conditions] == ["threshold", "log_match"]
    assert ours.conditions[1]["filter"] == 'textPayload:"Memory limit"'
    assert live.policy_from_proto(m.AlertPolicy(display_name="off", enabled=False)).enabled is False
