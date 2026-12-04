from ops_agent import live
from ops_agent.agent import app, root_agent
from ops_agent.monitor_agent import monitor_agent


def test_coordinator_has_no_tools_and_delegates():
    assert root_agent.tools == []
    assert root_agent.generate_content_config.thinking_config.thinking_budget == 0
    assert [a.name for a in root_agent.sub_agents] == ["monitor"]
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
