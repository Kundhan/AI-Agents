import pytest

from ops_agent.health import check_project
from ops_agent.sources import FixtureSource


def health(scenario):
    report = check_project(FixtureSource(scenario))
    by_name = {r["name"]: r for r in report["resources"]}
    return report, by_name


def signal(resource, name):
    return next(s for s in resource["signals"] if s["name"] == name)


def test_healthy_project_has_nothing_to_report():
    report, _ = health("healthy")
    assert report["summary"] == {"critical": 0, "warning": 0, "ok": 5}
    assert {r["name"] for r in report["running_without_checks"]} == {"orders", "orders-dead-letter"}
    assert report["other_assets"]["iam.googleapis.com/ServiceAccount"] == 7


@pytest.mark.parametrize(
    "scenario, resource, status, signal_name, evidence",
    [
        ("oom", "demo-api", "critical", "memory", "memory limit was exceeded"),
        ("oom", "demo-api", "critical", "5xx responses", "requests"),
        ("capacity", "demo-api", "critical", "429 responses", "requests"),
        ("capacity", "demo-api", "critical", "instances", "the maximum is 1"),
        ("zero-records", "demo-job", "critical", "records processed", "zero records"),
        ("timeout", "demo-job", "warning", "task attempts", "retries are hiding failures"),
        ("push-errors", "orders-push", "critical", "oldest unacked message", "1905 s"),
        ("push-errors", "orders-push", "critical", "push deliveries", "remote_server_5xx"),
        ("poison", "orders-push", "critical", "push deliveries", "remote_server_4xx"),
        ("poison", "orders-dead-letter-sub", "warning", "waiting dead letters", "10 undeliverable"),
    ],
)
def test_each_incident_is_found(scenario, resource, status, signal_name, evidence):
    _, by_name = health(scenario)
    found = by_name[resource]
    assert found["status"] == status
    assert evidence in signal(found, signal_name)["evidence"]


def test_worst_resources_come_first():
    report, _ = health("oom")
    assert report["resources"][0]["name"] == "demo-api"
    assert report["summary"]["critical"] == 1


def test_push_errors_show_up_on_the_service_too():
    _, by_name = health("push-errors")
    assert by_name["demo-api"]["status"] == "warning"
    assert "44 of" in signal(by_name["demo-api"], "5xx responses")["evidence"]


def test_incidents_do_not_leak_into_unrelated_resources():
    _, by_name = health("zero-records")
    assert by_name["demo-api"]["status"] == "ok"
    assert by_name["orders-push"]["status"] == "ok"
