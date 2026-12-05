"""Where the agent's tools read telemetry from.

The tools never call Google Cloud directly. They ask a TelemetrySource, and the mode picks it:

  local (default)  recorded incidents in fixtures/<scenario>.json; no cloud resources needed
  live             the Google Cloud project itself (ops_agent/live.py)

A fixture is one JSON file per incident. "extends" names another fixture to start from, so
each incident only lists what differs from the healthy project:

  {
    "scenario": "oom",
    "extends": "healthy",                    # optional
    "synthetic": true,                       # true = hand-written, false = recorded from a real run
    "description": "...",
    "resources": [{"type": "cloud_run_service", "name": "demo-api", "region": "us-central1",
                   "config": {"memory": "256Mi", ...}}],
    "metrics":   [{"metric": "...", "resource": "demo-api", "labels": {...},
                   "points": [{"t": "2026-11-29T10:00:00Z", "v": 0}, ...]}],
    "logs":      [{"timestamp": "...", "severity": "ERROR", "resource": "demo-api",
                   "log_name": "...", "message": "...", "fields": {...}}],
    "alert_policies": [{"display_name": "...", "enabled": true, "severity": "CRITICAL",
                        "notification_channels": 1,
                        "conditions": [{"display_name": "...", "kind": "threshold",
                                        "filter": "metric.type=..."}]}],  # optional
    "notification_channels": [{"name": "projects/.../notificationChannels/1",
                               "display_name": "...", "type": "email"}]   # optional
  }

When extending, a resource, a metric series (same metric, resource and labels) or an alert
policy (same display name) in the incident replaces the one in the base; logs are added to
the base's logs.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from . import settings

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"

SEVERITY_ORDER = ["DEFAULT", "DEBUG", "INFO", "NOTICE", "WARNING", "ERROR", "CRITICAL", "ALERT"]


@dataclass(frozen=True)
class Resource:
    type: str
    name: str
    region: str
    config: dict = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class Point:
    t: str
    v: float


@dataclass(frozen=True)
class TimeSeries:
    metric: str
    resource: str
    labels: dict[str, str]
    points: list[Point]


@dataclass(frozen=True)
class LogEntry:
    timestamp: str
    severity: str
    resource: str
    log_name: str
    message: str
    fields: dict = field(default_factory=dict)


@dataclass(frozen=True)
class AlertPolicy:
    """A Cloud Monitoring alert policy. Each condition is {display_name, kind, filter}, where
    kind is threshold, absent, log_match or promql, and filter is its filter or query."""

    display_name: str
    enabled: bool
    severity: str
    notification_channels: int
    conditions: list[dict] = field(default_factory=list)
    name: str = ""


class TelemetrySource(Protocol):
    mode: str

    def list_resources(self) -> list[Resource]: ...

    def other_assets(self) -> dict[str, int]: ...

    def alert_policies(self) -> list[AlertPolicy]: ...

    def notification_channels(self) -> list[dict]: ...

    def time_series(
        self, metric: str, resource: str, window_minutes: int = 60
    ) -> list[TimeSeries]: ...

    def logs(
        self,
        resource: str | None = None,
        min_severity: str = "DEFAULT",
        window_minutes: int = 60,
        limit: int = 50,
    ) -> list[LogEntry]: ...


def find_resource(source: TelemetrySource, name: str) -> Resource | None:
    return next((r for r in source.list_resources() if r.name == name), None)


def severity_at_least(severity: str, floor: str) -> bool:
    rank = SEVERITY_ORDER.index
    return rank(severity if severity in SEVERITY_ORDER else "DEFAULT") >= rank(floor)


class FixtureError(ValueError):
    """A fixture file is missing or does not match the format above."""


def _require(obj: dict, key: str, where: str):
    if key not in obj:
        raise FixtureError(f"{where}: missing '{key}'")
    return obj[key]


def available_scenarios(fixtures_dir: Path = FIXTURES_DIR) -> list[str]:
    return sorted(p.stem for p in fixtures_dir.glob("*.json"))


def _load_raw(scenario: str, fixtures_dir: Path, seen: tuple[str, ...] = ()) -> dict:
    path = fixtures_dir / f"{scenario}.json"
    if not path.is_file():
        available = ", ".join(available_scenarios(fixtures_dir))
        raise FixtureError(f"No fixture '{scenario}'. Available: {available}")
    if scenario in seen:
        raise FixtureError(f"Fixtures extend each other in a loop: {' -> '.join(seen)}")
    data = json.loads(path.read_text(encoding="utf-8"))
    base_name = data.get("extends")
    if not base_name:
        return data
    base = _load_raw(base_name, fixtures_dir, (*seen, scenario))

    def series_key(s: dict) -> tuple:
        return (s.get("metric"), s.get("resource"), tuple(sorted(s.get("labels", {}).items())))

    resources = {r.get("name"): r for r in base.get("resources", [])}
    resources.update({r.get("name"): r for r in data.get("resources", [])})
    metrics = {series_key(s): s for s in base.get("metrics", [])}
    metrics.update({series_key(s): s for s in data.get("metrics", [])})
    policies = {p.get("display_name"): p for p in base.get("alert_policies", [])}
    policies.update({p.get("display_name"): p for p in data.get("alert_policies", [])})
    logs = sorted(
        [*base.get("logs", []), *data.get("logs", [])], key=lambda e: e.get("timestamp", "")
    )
    return {
        **data,
        "resources": list(resources.values()),
        "metrics": list(metrics.values()),
        "logs": logs,
        "alert_policies": list(policies.values()),
        "notification_channels": data.get(
            "notification_channels", base.get("notification_channels", [])
        ),
        "other_assets": {**base.get("other_assets", {}), **data.get("other_assets", {})},
    }


class FixtureSource:
    """Reads one recorded incident from fixtures/<scenario>.json."""

    mode = "local"

    def __init__(self, scenario: str, fixtures_dir: Path = FIXTURES_DIR) -> None:
        data = _load_raw(scenario, fixtures_dir)
        where = f"{scenario}.json"

        self.scenario: str = _require(data, "scenario", where)
        self.synthetic: bool = bool(_require(data, "synthetic", where))
        self.description: str = _require(data, "description", where)
        self._other_assets: dict[str, int] = dict(data.get("other_assets", {}))
        self._resources = [
            Resource(
                type=_require(r, "type", where),
                name=_require(r, "name", where),
                region=_require(r, "region", where),
                config=dict(r.get("config", {})),
            )
            for r in _require(data, "resources", where)
        ]
        known = {r.name for r in self._resources}

        self._series: list[TimeSeries] = []
        for s in _require(data, "metrics", where):
            resource = _require(s, "resource", where)
            if resource not in known:
                raise FixtureError(f"{where}: metric for unknown resource '{resource}'")
            points = [
                Point(t=_require(p, "t", where), v=float(_require(p, "v", where)))
                for p in _require(s, "points", where)
            ]
            self._series.append(
                TimeSeries(
                    metric=_require(s, "metric", where),
                    resource=resource,
                    labels=dict(s.get("labels", {})),
                    points=points,
                )
            )

        self._logs: list[LogEntry] = []
        for e in _require(data, "logs", where):
            severity = _require(e, "severity", where)
            if severity not in SEVERITY_ORDER:
                raise FixtureError(f"{where}: unknown severity '{severity}'")
            resource = _require(e, "resource", where)
            if resource not in known:
                raise FixtureError(f"{where}: log for unknown resource '{resource}'")
            self._logs.append(
                LogEntry(
                    timestamp=_require(e, "timestamp", where),
                    severity=severity,
                    resource=resource,
                    log_name=_require(e, "log_name", where),
                    message=_require(e, "message", where),
                    fields=dict(e.get("fields", {})),
                )
            )

        self._policies = [
            AlertPolicy(
                display_name=_require(p, "display_name", where),
                enabled=bool(p.get("enabled", True)),
                severity=p.get("severity", "SEVERITY_UNSPECIFIED"),
                notification_channels=int(p.get("notification_channels", 0)),
                conditions=[dict(c) for c in _require(p, "conditions", where)],
                name=p.get("name", ""),
            )
            for p in data.get("alert_policies", [])
        ]
        self._channels = [
            {
                "name": _require(c, "name", where),
                "display_name": _require(c, "display_name", where),
                "type": c.get("type", ""),
            }
            for c in data.get("notification_channels", [])
        ]

    def list_resources(self) -> list[Resource]:
        return list(self._resources)

    def alert_policies(self) -> list[AlertPolicy]:
        return list(self._policies)

    def notification_channels(self) -> list[dict]:
        return [dict(c) for c in self._channels]

    def other_assets(self) -> dict[str, int]:
        return dict(self._other_assets)

    def time_series(self, metric: str, resource: str, window_minutes: int = 60) -> list[TimeSeries]:
        # Recorded incidents cover one fixed window, so window_minutes does not apply.
        return [s for s in self._series if s.metric == metric and s.resource == resource]

    def logs(
        self,
        resource: str | None = None,
        min_severity: str = "DEFAULT",
        window_minutes: int = 60,
        limit: int = 50,
    ) -> list[LogEntry]:
        matching = [
            e
            for e in self._logs
            if (resource is None or e.resource == resource)
            and severity_at_least(e.severity, min_severity)
        ]
        return sorted(matching, key=lambda e: e.timestamp, reverse=True)[:limit]


def get_source(scenario: str | None = None, mode: str | None = None) -> TelemetrySource:
    """The telemetry source for this call, chosen by OPS_MODE (default: local)."""
    mode = (mode or settings.mode()).lower()
    if mode == "local":
        return FixtureSource(scenario or settings.default_scenario())
    if mode == "live":
        from .live import LiveSource  # imported here so local mode never needs cloud libraries

        return LiveSource.shared(settings.project_id(), settings.region())
    raise ValueError(f"OPS_MODE must be 'local' or 'live', not '{mode}'")
