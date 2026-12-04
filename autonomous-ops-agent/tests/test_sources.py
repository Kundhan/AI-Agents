import json

import pytest

from ops_agent.sources import (
    FixtureError,
    FixtureSource,
    available_scenarios,
    find_resource,
    get_source,
)

ALL_FIXTURES = available_scenarios()


@pytest.mark.parametrize("scenario", ALL_FIXTURES)
def test_every_fixture_loads(scenario):
    source = FixtureSource(scenario)
    assert source.scenario == scenario
    assert source.list_resources()


def test_all_six_incidents_and_the_baseline_are_recorded():
    expected = {"healthy", "oom", "capacity", "zero-records", "timeout", "push-errors", "poison"}
    assert expected <= set(ALL_FIXTURES)


def test_incidents_extend_the_whole_healthy_project():
    healthy = {r.name for r in FixtureSource("healthy").list_resources()}
    assert {r.name for r in FixtureSource("oom").list_resources()} == healthy


def test_an_incident_replaces_only_its_own_series_and_settings():
    capacity = FixtureSource("capacity")
    assert find_resource(capacity, "demo-api").config["max_instances"] == 1
    codes = {
        s.labels["response_code"]
        for s in capacity.time_series("run.googleapis.com/request_count", "demo-api")
    }
    assert codes == {"200", "204", "429"}  # 204 comes from the healthy base


def test_oom_fixture_hides_the_cause_in_the_system_log():
    source = FixtureSource("oom")
    system = [
        e
        for e in source.logs("demo-api", min_severity="ERROR")
        if e.log_name.endswith("varlog/system")
    ]
    assert any("Memory limit" in e.message for e in system)


def test_logs_are_newest_first_and_limited():
    entries = FixtureSource("timeout").logs("demo-job", limit=2)
    assert len(entries) == 2
    assert entries[0].timestamp > entries[1].timestamp


def test_zero_records_fixture_has_no_warnings():
    source = FixtureSource("zero-records")
    assert source.logs(min_severity="WARNING") == []
    assert source.logs("demo-job")[0].fields["records_processed"] == 0


def test_unknown_scenario_lists_what_exists():
    with pytest.raises(FixtureError, match="Available"):
        FixtureSource("does-not-exist")


def _write(tmp_path, name, data):
    (tmp_path / f"{name}.json").write_text(json.dumps(data))


def test_fixture_must_not_reference_unknown_resources(tmp_path):
    _write(
        tmp_path,
        "bad",
        {
            "scenario": "bad",
            "synthetic": True,
            "description": "x",
            "resources": [{"type": "cloud_run_service", "name": "a", "region": "us-central1"}],
            "metrics": [],
            "logs": [
                {
                    "timestamp": "t",
                    "severity": "INFO",
                    "resource": "b",
                    "log_name": "l",
                    "message": "m",
                }
            ],
        },
    )
    with pytest.raises(FixtureError, match="unknown resource 'b'"):
        FixtureSource("bad", fixtures_dir=tmp_path)


def test_extends_loops_are_reported(tmp_path):
    base = {"synthetic": True, "description": "x", "resources": [], "metrics": [], "logs": []}
    _write(tmp_path, "a", {**base, "scenario": "a", "extends": "b"})
    _write(tmp_path, "b", {**base, "scenario": "b", "extends": "a"})
    with pytest.raises(FixtureError, match="loop"):
        FixtureSource("a", fixtures_dir=tmp_path)


def test_mode_selection(monkeypatch):
    monkeypatch.delenv("OPS_MODE", raising=False)
    assert isinstance(get_source("oom"), FixtureSource)
    with pytest.raises(ValueError):
        get_source(mode="staging")
