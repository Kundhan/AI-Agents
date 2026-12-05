import pytest

from ops_agent import alerting, tools
from ops_agent.health import check_project
from ops_agent.sources import AlertPolicy, FixtureSource, Resource, find_resource


class FakeContext:
    def __init__(self, scenario="healthy"):
        self.state = {tools.SCENARIO_KEY: scenario}


@pytest.fixture(autouse=True)
def local_mode(monkeypatch):
    monkeypatch.setenv("OPS_MODE", "local")
    monkeypatch.setenv("OPS_SCENARIO", "healthy")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "test-project")


def incidents(scenario):
    result = tools.triage_incidents(FakeContext(scenario))
    return {i["resource"]: i for i in result["incidents"]}


def signal(incident, name):
    return next(s for s in incident["signals"] if s["signal"] == name)


API = Resource("cloud_run_service", "demo-api", "us-central1", {"max_instances": 2})


def policy(filter_, enabled=True, channels=1):
    return AlertPolicy(
        display_name="p",
        enabled=enabled,
        severity="CRITICAL",
        notification_channels=channels,
        conditions=[{"display_name": "c", "kind": "threshold", "filter": filter_}],
    )


FIVE_XX = (
    'metric.type="run.googleapis.com/request_count" AND resource.type="cloud_run_revision" '
    'AND {name}metric.labels.response_code_class="5xx"'
)


# Coverage matching


def test_a_policy_naming_the_resource_watches_it():
    p = policy(FIVE_XX.format(name='resource.labels.service_name="demo-api" AND '))
    assert alerting.watches(p, alerting.TEMPLATES["5xx-rate"], API)


def test_a_policy_for_another_resource_does_not():
    p = policy(FIVE_XX.format(name='resource.labels.service_name="other" AND '))
    assert not alerting.watches(p, alerting.TEMPLATES["5xx-rate"], API)


def test_a_policy_without_a_resource_name_watches_every_resource_of_its_type():
    assert alerting.watches(policy(FIVE_XX.format(name="")), alerting.TEMPLATES["5xx-rate"], API)


def test_a_policy_on_another_signal_of_the_same_metric_does_not_count():
    p = policy(FIVE_XX.format(name="").replace("5xx", "4xx"))
    assert not alerting.watches(p, alerting.TEMPLATES["5xx-rate"], API)


def test_disabled_or_silent_policies_are_not_coverage():
    template = alerting.TEMPLATES["5xx-rate"]
    for weak in (
        policy(FIVE_XX.format(name=""), enabled=False),
        policy(FIVE_XX.format(name=""), channels=0),
    ):
        cov = alerting.coverage(API, template, [weak])
        assert cov["policies"] and not cov["alerted"]


# Triage


def test_healthy_project_has_nothing_to_triage():
    result = tools.triage_incidents(FakeContext("healthy"))
    assert result["incidents"] == []
    assert "demo-api" in result["healthy_resources"]


def test_oom_is_p1_and_only_the_symptom_is_alerted():
    api = incidents("oom")["demo-api"]
    assert api["priority"] == "P1"
    assert signal(api, "5xx responses")["alerted"] is True
    assert signal(api, "memory")["alerted"] is False
    assert "memory-limit-exceeded" in signal(api, "memory")["recommended_policies"]


@pytest.mark.parametrize(
    "scenario,resource", [("zero-records", "demo-job"), ("poison", "orders-push")]
)
def test_silent_incidents_alert_nobody(scenario, resource):
    incident = incidents(scenario)[resource]
    assert incident["priority"] == "P1"
    assert incident["anyone_alerted"] is False


def test_a_disabled_policy_is_named_but_does_not_count():
    backlog = signal(incidents("push-errors")["orders-push"], "oldest unacked message")
    assert backlog["watching_policies"] == ["orders backlog age"]
    assert backlog["alerted"] is False


def test_incidents_are_ordered_by_priority():
    result = tools.triage_incidents(FakeContext("push-errors"))
    priorities = [i["priority"] for i in result["incidents"]]
    assert priorities == sorted(priorities)


# Policies and gaps


def test_list_alert_policies_flags_problems():
    policies = {p["display_name"]: p for p in tools.list_alert_policies(FakeContext())["policies"]}
    assert policies["demo-api 5xx error rate"]["problems"] == []
    assert any("notification" in x for x in policies["Cloud Run job failures"]["problems"])
    assert "disabled" in policies["orders backlog age"]["problems"]


def test_gaps_cover_every_checked_resource():
    result = tools.find_alert_gaps(FakeContext())
    rows = {
        (r["name"], x["policy"]): x["state"] for r in result["resources"] for x in r["recommended"]
    }
    assert rows[("demo-api", "5xx-rate")] == "covered"
    assert rows[("demo-job", "failed-executions")] == "weak"
    assert rows[("orders-push", "dead-lettered")] == "missing"
    s = result["summary"]
    assert s["covered"] + s["weak"] + s["missing"] == len(rows)
    assert s["recommended"] == len(rows)
    assert s["existing_policies"] == 3


def test_recommendations_fit_the_resource():
    source = FixtureSource("healthy")

    def keys(name):
        return {t.key for t in alerting.templates_for(find_resource(source, name), source)}

    assert "zero-record-runs" in keys("demo-job")
    assert "zero-record-runs" not in keys("load-gen")  # only demo-job reports zero-record runs
    assert "push-errors" not in keys("orders-dead-letter-sub")  # a pull subscription
    assert "oldest-unacked-age" not in keys("orders-dead-letter-sub")
    assert "dead-letter-backlog" in keys("orders-dead-letter-sub")


def test_every_signal_a_template_alerts_on_has_an_impact():
    assert {t.signal for t in alerting.RECOMMENDED} <= set(alerting.IMPACT)
    assert alerting.URGENT <= set(alerting.IMPACT)


# Drafts


def test_draft_ratio_policy():
    result = tools.draft_alert_policy("demo-api", "5xx-rate", FakeContext())
    assert result["created"] is False
    condition = result["policy"]["conditions"][0]["conditionThreshold"]
    assert 'resource.labels.service_name="demo-api"' in condition["filter"]
    assert 'response_code_class="5xx"' in condition["filter"]
    assert "5xx" not in condition["denominatorFilter"]
    assert condition["thresholdValue"] == pytest.approx(0.10)
    assert result["policy"]["notificationChannels"] == []
    assert "--project=test-project" in result["to_create"]


def test_draft_uses_the_resource_s_own_maximum():
    result = tools.draft_alert_policy("demo-api", "at-max-instances", FakeContext("capacity"))
    condition = result["policy"]["conditions"][0]["conditionThreshold"]
    assert condition["thresholdValue"] == 1.0  # capacity lowers max_instances to 1
    assert condition["comparison"] == "COMPARISON_GE"


def test_draft_log_policy_rate_limits_notifications():
    result = tools.draft_alert_policy("demo-api", "memory-limit-exceeded", FakeContext())
    policy = result["policy"]
    log_filter = policy["conditions"][0]["conditionMatchedLog"]["filter"]
    assert "projects/test-project/logs/run.googleapis.com%2Fvarlog%2Fsystem" in log_filter
    assert policy["alertStrategy"]["notificationRateLimit"]["period"] == "300s"


def test_drafted_policies_are_recognised_as_coverage():
    """A policy created from a draft must close the gap it was drafted for."""
    source = FixtureSource("healthy")
    for resource in source.list_resources():
        for template in alerting.templates_for(resource, source):
            draft = alerting.draft_policy(template, resource, "test-project")
            condition = draft["conditions"][0]
            body = condition.get("conditionThreshold") or condition["conditionMatchedLog"]
            created = policy(body["filter"])
            assert alerting.watches(created, template, resource), (resource.name, template.key)


def test_draft_refuses_policies_that_do_not_fit():
    result = tools.draft_alert_policy("demo-api", "dead-lettered", FakeContext())
    assert "error" in result
    assert "5xx-rate" in result["available_policies"]


def test_draft_refuses_unknown_resources():
    assert "known_resources" in tools.draft_alert_policy("demo-apii", "5xx-rate", FakeContext())


def test_triage_matches_the_health_check():
    source = FixtureSource("timeout")
    flagged = {h["name"] for h in check_project(source)["resources"] if h["status"] != "ok"}
    assert {
        i["resource"] for i in alerting.triage(source, check_project(source))["incidents"]
    } == flagged
