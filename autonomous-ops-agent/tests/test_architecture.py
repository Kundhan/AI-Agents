import textwrap

import pytest

from ops_agent import alerting, architecture, tools
from ops_agent.architecture import ArchitectureError, Link, detected_links, load, problems
from ops_agent.sources import FixtureSource, Resource, find_resource


class FakeContext:
    def __init__(self, scenario="healthy"):
        self.state = {tools.SCENARIO_KEY: scenario}


@pytest.fixture(autouse=True)
def local_mode(monkeypatch):
    monkeypatch.setenv("OPS_MODE", "local")
    monkeypatch.setenv("OPS_SCENARIO", "healthy")
    monkeypatch.delenv("OPS_ARCHITECTURE", raising=False)
    # Use the committed example even if a developer has an architecture.local.yaml.
    monkeypatch.setattr(architecture, "LOCAL_FILE", architecture.ROOT / "no-such-file.yaml")


def write(tmp_path, text):
    path = tmp_path / "architecture.yaml"
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


def demo():
    source = FixtureSource("healthy")
    return load(resources=source.list_resources()), source


# The committed map


def test_the_committed_map_matches_the_demo_project():
    arch, source = demo()
    assert problems(arch, source.list_resources()) == []


def test_every_user_facing_component_has_contacts_and_a_runbook():
    arch, _ = demo()
    for c in arch.components.values():
        if c.user_facing:
            assert arch.escalation_for(c.name)[0] and c.runbooks, c.name


def test_runbook_links_point_at_runbooks_in_this_repo():
    arch, _ = demo()
    prefix = "https://github.com/Kundhan/AI-Agents/blob/main/autonomous-ops-agent/"
    for c in arch.components.values():
        for rb in c.runbooks:
            assert rb["url"].startswith(prefix), rb
            assert (architecture.ROOT / rb["url"][len(prefix) :].split("#")[0]).is_file(), rb


# Loading and checking


def test_escalation_comes_from_the_component_or_its_team(tmp_path):
    arch = load(
        write(
            tmp_path,
            """
            teams:
              t: {escalation: [{name: Team on-call, contact: "pagerduty:t"}]}
            components:
              a: {owner: t}
              b: {owner: t, escalation: [{name: Special, contact: "email:x@example.com"}]}
            """,
        )
    )
    assert arch.escalation_for("a") == (
        [{"name": "Team on-call", "contact": "pagerduty:t"}],
        "team t",
    )
    assert arch.escalation_for("b")[1] == "component"
    assert arch.escalation_for("zzz")[0] == []


def test_relations_point_from_the_failure_to_what_it_affects(tmp_path):
    arch = load(
        write(
            tmp_path,
            """
            components:
              api: {depends_on: db}
              sub: {delivers_to: api, dead_letter: dlq}
              job: {feeds: [report]}
            """,
        )
    )
    pairs = {(link.source, link.target) for link in arch.links}
    assert pairs == {("db", "api"), ("api", "sub"), ("sub", "dlq"), ("job", "report")}


def test_problems_catch_stale_and_missing_entries(tmp_path):
    arch = load(
        write(
            tmp_path,
            """
            components:
              api: {owner: ghosts, user_facing: true}
              old-service: {}
            flows:
              - {name: f, path: [api, gone]}
            """,
        )
    )
    resources = [
        Resource("cloud_run_service", "api", "r"),
        Resource("cloud_run_job", "new-job", "r"),
    ]
    found = "\n".join(problems(arch, resources))
    assert "'old-service' is in the architecture file but not in the project" in found
    assert "'gone' is in the architecture file" in found
    assert "'new-job' runs in the project but is not described" in found
    assert "'ghosts', which has no entry under teams" in found
    assert "'api' is user-facing but has no escalation contacts" in found
    assert "'api' is user-facing but has no runbook" in found


@pytest.mark.parametrize(
    "text",
    [
        "components: {a: {runbooks: [{title: no url}]}}",
        "components: {a: {escalation: [{name: no contact}]}}",
        "components: {a: {depends_on: {not: a list}}}",
        "flows: [{name: no path}]",
        "- a list at the top",
    ],
)
def test_invalid_files_are_refused(tmp_path, text):
    with pytest.raises(ArchitectureError):
        load(write(tmp_path, text))


def test_a_broken_file_is_reported_not_raised(monkeypatch, tmp_path):
    monkeypatch.setenv("OPS_ARCHITECTURE", str(write(tmp_path, "flows: [{name: x}]")))
    arch, found = architecture.for_source(FixtureSource("healthy"))
    assert arch is None and "needs name and path" in found[0]
    result = tools.triage_incidents(FakeContext("oom"))
    assert "cascades" not in result and result["architecture_problems"]


def test_the_local_file_wins_when_present(monkeypatch, tmp_path):
    local = write(tmp_path, "components: {}")
    monkeypatch.setattr(architecture, "LOCAL_FILE", local)
    assert architecture.architecture_path() == local


# Detected links


def test_links_are_detected_from_the_inventory():
    resources = [
        Resource("cloud_run_service", "demo", "r"),
        Resource("cloud_run_service", "demo-api", "r"),
        Resource(
            "pubsub_subscription",
            "s",
            "global",
            {
                "topic": "t",
                "dead_letter_topic": "dlq",
                "push_endpoint_host": "demo-api-abc-uc.a.run.app",
            },
        ),
    ]
    assert set(detected_links(resources)) == {
        Link("t", "s", "reads_topic", "detected"),
        Link("s", "dlq", "dead_letter", "detected"),
        Link("demo-api", "s", "delivers_to", "detected"),  # the longest matching service name
    }


def test_a_declared_link_is_not_duplicated_by_detection():
    arch, _ = demo()
    origins = [
        link.origin
        for link in arch.links
        if (link.source, link.target) == ("demo-api", "orders-push")
    ]
    assert origins == ["declared"]


# Cascades and blast radius


def test_push_errors_are_one_incident_starting_at_demo_api():
    result = tools.triage_incidents(FakeContext("push-errors"))
    assert len(result["incidents"]) == 3  # still listed per resource
    [group] = result["cascades"]
    assert group["starts_at"] == "demo-api"
    assert group["downstream_unhealthy"] == ["orders-push", "orders-dead-letter-sub"]
    assert group["paths"]["orders-dead-letter-sub"][0] == "demo-api"
    assert group["priority"] == "P1"  # the worst member, orders-push
    assert group["owner"] == "orders-team"
    assert group["escalation"][0]["contact"] == "pagerduty:orders-primary"
    assert [f["name"] for f in group["affected_flows"]] == ["order intake"]
    assert any("demo-api.md" in rb["url"] for rb in group["runbooks"])


def test_poison_starts_at_the_subscription_when_the_api_is_healthy():
    [group] = tools.triage_incidents(FakeContext("poison"))["cascades"]
    assert group["starts_at"] == "orders-push"
    assert group["downstream_unhealthy"] == ["orders-dead-letter-sub"]
    assert group["anyone_alerted"] is False


def test_unrelated_incidents_stay_separate(tmp_path, monkeypatch):
    path = write(tmp_path, "components: {a: {}, b: {}}")
    arch = load(path)
    groups = architecture.cascades(arch, ["a", "b"])
    assert [g["starts_at"] for g in groups] == ["a", "b"]


def test_a_cycle_still_produces_one_group(tmp_path):
    arch = load(write(tmp_path, "components: {a: {depends_on: b}, b: {depends_on: a}}"))
    groups = architecture.cascades(arch, ["a", "b"])
    assert len(groups) == 1 and set(
        [groups[0]["starts_at"], *groups[0]["downstream_unhealthy"]]
    ) == {"a", "b"}


def test_blast_radius_of_demo_api():
    result = tools.get_blast_radius("demo-api", FakeContext())
    names = [c["name"] for c in result["affected_components"]]
    assert names == ["orders-push", "orders-dead-letter", "orders-dead-letter-sub"]
    assert result["teams_to_inform"] == ["orders-team"]
    assert result["affected_flows"][0]["impact"] == "customers' orders are not recorded"


def test_get_architecture_for_one_resource():
    result = tools.get_architecture(FakeContext(), resource="orders-push")
    assert result["owner"] == "orders-team"
    assert result["escalation_from"] == "team orders-team"
    assert {x["target"] for x in result["affects"]} == {"orders-dead-letter"}
    assert {x["source"] for x in result["affected_by"]} == {"demo-api", "orders"}


def test_get_architecture_summary_and_unknown_names():
    summary = tools.get_architecture(FakeContext())
    assert summary["problems"] == [] and "orders-team" in summary["teams"]
    assert "known_resources" in tools.get_architecture(FakeContext(), resource="nope")
    assert "known_resources" in tools.get_blast_radius("nope", FakeContext())


# Drafts carry the runbook and escalation


def test_drafts_include_runbooks_and_escalation():
    doc = tools.draft_alert_policy("demo-api", "5xx-rate", FakeContext())["policy"]["documentation"]
    assert "docs/runbooks/demo-api.md" in doc["content"]
    assert "1. Orders on-call (example): pagerduty:orders-primary" in doc["content"]


def test_drafts_without_an_architecture_still_work():
    source = FixtureSource("healthy")
    resource = find_resource(source, "demo-api")
    draft = alerting.draft_policy(alerting.TEMPLATES["5xx-rate"], resource, "p")
    assert "Escalation" not in draft["documentation"]["content"]
