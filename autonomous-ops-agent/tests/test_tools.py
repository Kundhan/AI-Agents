import pytest

from ops_agent import tools


class FakeContext:
    def __init__(self, scenario=None):
        self.state = {} if scenario is None else {tools.SCENARIO_KEY: scenario}


@pytest.fixture(autouse=True)
def local_mode(monkeypatch):
    monkeypatch.setenv("OPS_MODE", "local")
    monkeypatch.setenv("OPS_SCENARIO", "healthy")


def test_results_say_where_the_data_came_from():
    result = tools.list_project_resources(FakeContext("oom"))
    assert result["data_source"] == "recorded incident (local mode)"
    assert result["scenario"] == "oom"
    assert result["hand_written_example"] is True


def test_health_check_reports_the_incident():
    result = tools.check_project_health(FakeContext("capacity"))
    assert result["resources"][0]["name"] == "demo-api"
    assert result["resources"][0]["status"] == "critical"


def test_unknown_names_are_refused_with_the_real_names():
    result = tools.describe_resource("demo-apii", FakeContext())
    assert "error" in result
    assert "demo-api" in result["known_resources"]


def test_describe_lists_metrics_for_the_resource_type():
    result = tools.describe_resource("orders-push", FakeContext())
    assert result["config"]["max_delivery_attempts"] == 5
    assert any(m["metric"].endswith("push_request_count") for m in result["metrics"])


def test_get_metric_summarizes_series():
    result = tools.get_metric(
        "demo-api", "run.googleapis.com/container/memory/utilizations", FakeContext("oom")
    )
    series = result["series"][0]
    assert series["max"] == pytest.approx(0.99)
    assert series["latest"] == pytest.approx(0.61)


def test_get_metric_refuses_metrics_of_another_resource_type():
    result = tools.get_metric(
        "demo-job", "run.googleapis.com/request_count", FakeContext(), window_minutes=60
    )
    assert "error" in result
    assert "run.googleapis.com/job/completed_execution_count" in result["available_metrics"]


def test_read_logs_filters_by_severity():
    result = tools.read_logs(FakeContext("oom"), resource="demo-api", min_severity="error")
    assert result["entries"]
    assert all(e["severity"] == "ERROR" for e in result["entries"])


def test_read_logs_rejects_unknown_severity():
    assert "error" in tools.read_logs(FakeContext(), min_severity="LOUD")


def test_switching_incidents_is_per_conversation():
    context = FakeContext()
    assert tools.use_recorded_incident("poison", context)["switched_to"] == "poison"
    assert tools.check_project_health(context)["scenario"] == "poison"
    assert tools.check_project_health(FakeContext())["scenario"] == "healthy"


def test_switching_to_an_unknown_incident_fails_cleanly():
    assert "error" in tools.use_recorded_incident("nope", FakeContext())


def test_switching_is_refused_in_live_mode(monkeypatch):
    monkeypatch.setenv("OPS_MODE", "live")
    assert "error" in tools.use_recorded_incident("oom", FakeContext())


def test_list_recorded_incidents():
    names = {i["scenario"] for i in tools.list_recorded_incidents()["incidents"]}
    assert {"healthy", "oom", "poison"} <= names
