"""Live telemetry from the Google Cloud project, behind the same interface as recorded incidents.

Read-only: inventory from Cloud Asset Inventory, settings from the Cloud Run and Pub/Sub APIs,
metrics from Cloud Monitoring and logs from Cloud Logging. Credentials come from Application
Default Credentials; no keys are read or stored.
"""

from __future__ import annotations

import datetime
import json
import threading
import urllib.parse
from functools import cache

from .metrics import MONITORED_RESOURCE, SPECS
from .sources import AlertPolicy, LogEntry, Point, Resource, TimeSeries, severity_at_least

ASSET_TYPES = {
    "run.googleapis.com/Service": "cloud_run_service",
    "run.googleapis.com/Job": "cloud_run_job",
    "pubsub.googleapis.com/Topic": "pubsub_topic",
    "pubsub.googleapis.com/Subscription": "pubsub_subscription",
}

# Children and settings of other resources, not things that run on their own.
IGNORED_ASSET_TYPES = {
    "run.googleapis.com/Revision",
    "run.googleapis.com/Execution",
    "run.googleapis.com/Task",
    "serviceusage.googleapis.com/Service",
}

ALIGNMENT_SECONDS = 300


def asset_kind(asset_type: str) -> str | None:
    """Our resource type for a Cloud Asset type, or None if the agent does not check it."""
    return ASSET_TYPES.get(asset_type)


def short_log_name(log_name: str) -> str:
    """projects/p/logs/run.googleapis.com%2Fstderr -> run.googleapis.com/stderr"""
    return urllib.parse.unquote(log_name.rsplit("/logs/", 1)[-1])


def resource_filter(resource_type: str, name: str) -> str:
    monitored_type, label = MONITORED_RESOURCE[resource_type]
    return f'resource.type="{monitored_type}" AND resource.labels.{label}="{name}"'


def _seconds(duration) -> str:
    if isinstance(duration, datetime.timedelta):
        return f"{int(duration.total_seconds())}s"
    return str(duration) if duration else ""


# How each kind of alert condition is stored, and the field that holds its filter or query.
CONDITION_KINDS = {
    "condition_threshold": ("threshold", "filter"),
    "condition_absent": ("absent", "filter"),
    "condition_matched_log": ("log_match", "filter"),
    "condition_prometheus_query_language": ("promql", "query"),
}


def policy_from_proto(policy) -> AlertPolicy:
    """A monitoring_v3.AlertPolicy as our AlertPolicy."""
    conditions = []
    for c in policy.conditions:
        which = type(c).pb(c).WhichOneof("condition")
        kind, attr = CONDITION_KINDS.get(which, (which or "unknown", ""))
        body = getattr(c, which) if which else None
        conditions.append(
            {
                "display_name": c.display_name,
                "kind": kind,
                "filter": str(getattr(body, attr, "")) if attr else "",
            }
        )
    return AlertPolicy(
        display_name=policy.display_name,
        # An unset enabled field means enabled.
        enabled=policy.enabled if "enabled" in policy else True,
        severity=policy.severity.name,
        notification_channels=len(policy.notification_channels),
        conditions=conditions,
        name=policy.name,
    )


def _split_payload(payload) -> tuple[str, dict]:
    if isinstance(payload, dict):
        fields = dict(payload)
        message = str(fields.pop("message", "") or json.dumps(fields)[:500])
        return message, fields
    return str(payload or ""), {}


class LiveSource:
    mode = "live"

    _shared: dict[tuple[str, str], LiveSource] = {}
    _lock = threading.Lock()

    def __init__(self, project_id: str, region: str) -> None:
        self.project_id = project_id
        self.region = region
        self._inventory: tuple[list[Resource], dict[str, int]] | None = None

    @classmethod
    def shared(cls, project_id: str, region: str) -> LiveSource:
        with cls._lock:
            key = (project_id, region)
            if key not in cls._shared:
                cls._shared[key] = cls(project_id, region)
            return cls._shared[key]

    # Clients are created on first use, so importing this module needs no credentials.
    @staticmethod
    @cache
    def _clients():
        from google.cloud import asset_v1, monitoring_v3, pubsub_v1, run_v2
        from google.cloud import logging as cloud_logging

        return {
            "asset": asset_v1.AssetServiceClient(),
            "monitoring": monitoring_v3.MetricServiceClient(),
            "alerts": monitoring_v3.AlertPolicyServiceClient(),
            "channels": monitoring_v3.NotificationChannelServiceClient(),
            "services": run_v2.ServicesClient(),
            "jobs": run_v2.JobsClient(),
            "subscriber": pubsub_v1.SubscriberClient(),
            "logging": cloud_logging.Client,  # needs the project, built per call
        }

    def _load_inventory(self) -> tuple[list[Resource], dict[str, int]]:
        asset = self._clients()["asset"]
        resources: list[Resource] = []
        others: dict[str, int] = {}
        for result in asset.search_all_resources(
            request={"scope": f"projects/{self.project_id}", "page_size": 500}
        ):
            kind = asset_kind(result.asset_type)
            if kind:
                resources.append(
                    Resource(
                        type=kind,
                        name=result.display_name or result.name.rsplit("/", 1)[-1],
                        region=result.location or "global",
                        config=self._config(kind, result.display_name, result.location),
                    )
                )
            elif result.asset_type not in IGNORED_ASSET_TYPES:
                others[result.asset_type] = others.get(result.asset_type, 0) + 1
        resources.sort(key=lambda r: (r.type, r.name))
        return resources, dict(sorted(others.items()))

    def _config(self, kind: str, name: str, location: str) -> dict:
        """The settings that matter for diagnosis. Errors are reported, not raised."""
        clients = self._clients()
        base = f"projects/{self.project_id}/locations/{location}"
        try:
            if kind == "cloud_run_service":
                svc = clients["services"].get_service(name=f"{base}/services/{name}")
                container = svc.template.containers[0] if svc.template.containers else None
                limits = dict(container.resources.limits) if container else {}
                return {
                    "memory": limits.get("memory", ""),
                    "cpu": limits.get("cpu", ""),
                    "concurrency": svc.template.max_instance_request_concurrency,
                    "min_instances": svc.template.scaling.min_instance_count,
                    "max_instances": svc.template.scaling.max_instance_count,
                    "request_timeout": _seconds(svc.template.timeout),
                    "ingress": svc.ingress.name,
                    "latest_revision": svc.latest_ready_revision.rsplit("/", 1)[-1],
                }
            if kind == "cloud_run_job":
                job = clients["jobs"].get_job(name=f"{base}/jobs/{name}")
                task = job.template.template
                limits = dict(task.containers[0].resources.limits) if task.containers else {}
                return {
                    "memory": limits.get("memory", ""),
                    "cpu": limits.get("cpu", ""),
                    "tasks": job.template.task_count,
                    "max_retries": task.max_retries,
                    "task_timeout": _seconds(task.timeout),
                }
            if kind == "pubsub_subscription":
                sub = clients["subscriber"].get_subscription(
                    subscription=f"projects/{self.project_id}/subscriptions/{name}"
                )
                config = {
                    "topic": sub.topic.rsplit("/", 1)[-1],
                    "ack_deadline_seconds": sub.ack_deadline_seconds,
                    "delivery": "push" if sub.push_config.push_endpoint else "pull",
                }
                if sub.push_config.push_endpoint:
                    # Only the host: links the subscription to the service behind it.
                    host = urllib.parse.urlsplit(sub.push_config.push_endpoint).hostname
                    config["push_endpoint_host"] = host or ""
                if sub.dead_letter_policy.dead_letter_topic:
                    config["dead_letter_topic"] = sub.dead_letter_policy.dead_letter_topic.rsplit(
                        "/", 1
                    )[-1]
                    config["max_delivery_attempts"] = sub.dead_letter_policy.max_delivery_attempts
                return config
        except Exception as exc:  # noqa: BLE001 - a missing permission should not hide the resource
            return {"error": f"could not read settings: {type(exc).__name__}"}
        return {}

    def list_resources(self) -> list[Resource]:
        if self._inventory is None:
            self._inventory = self._load_inventory()
        return list(self._inventory[0])

    def other_assets(self) -> dict[str, int]:
        if self._inventory is None:
            self._inventory = self._load_inventory()
        return dict(self._inventory[1])

    def alert_policies(self) -> list[AlertPolicy]:
        return [
            policy_from_proto(p)
            for p in self._clients()["alerts"].list_alert_policies(
                name=f"projects/{self.project_id}"
            )
        ]

    def notification_channels(self) -> list[dict]:
        return [
            {"name": c.name, "display_name": c.display_name, "type": c.type_}
            for c in self._clients()["channels"].list_notification_channels(
                name=f"projects/{self.project_id}"
            )
        ]

    def refresh(self) -> None:
        self._inventory = None

    def _resource_type(self, name: str) -> str | None:
        return next((r.type for r in self.list_resources() if r.name == name), None)

    def time_series(self, metric: str, resource: str, window_minutes: int = 60) -> list[TimeSeries]:
        from google.cloud import monitoring_v3

        spec = SPECS.get(metric)
        if spec is None:
            raise ValueError(f"Unknown metric '{metric}'. Known: {', '.join(sorted(SPECS))}")
        end = datetime.datetime.now(datetime.UTC)
        start = end - datetime.timedelta(minutes=window_minutes)
        aggregation = monitoring_v3.Aggregation(
            alignment_period={"seconds": ALIGNMENT_SECONDS},
            per_series_aligner=monitoring_v3.Aggregation.Aligner[spec.aligner],
            cross_series_reducer=monitoring_v3.Aggregation.Reducer[spec.reducer],
            group_by_fields=[f"metric.labels.{label}" for label in spec.group_by],
        )
        results = self._clients()["monitoring"].list_time_series(
            request={
                "name": f"projects/{self.project_id}",
                "filter": f'metric.type="{metric}" AND '
                + resource_filter(spec.resource_type, resource),
                "interval": monitoring_v3.TimeInterval(start_time=start, end_time=end),
                "view": monitoring_v3.ListTimeSeriesRequest.TimeSeriesView.FULL,
                "aggregation": aggregation,
            }
        )
        series = []
        for ts in results:
            points = [
                Point(
                    t=p.interval.end_time.isoformat(),
                    v=float(p.value.int64_value or p.value.double_value),
                )
                for p in reversed(list(ts.points))  # the API returns newest first
            ]
            labels = {k: v for k, v in ts.metric.labels.items() if k in spec.group_by}
            labels.update(dict(spec.extra_labels))
            series.append(
                TimeSeries(metric=metric, resource=resource, labels=labels, points=points)
            )
        return series

    def logs(
        self,
        resource: str | None = None,
        min_severity: str = "DEFAULT",
        window_minutes: int = 60,
        limit: int = 50,
    ) -> list[LogEntry]:
        since = datetime.datetime.now(datetime.UTC) - datetime.timedelta(minutes=window_minutes)
        clauses = [f'timestamp>="{since.isoformat()}"', f"severity>={min_severity}"]
        if resource is not None:
            kind = self._resource_type(resource)
            if kind is None or kind not in MONITORED_RESOURCE:
                return []
            clauses.append(resource_filter(kind, resource))
        client = self._clients()["logging"](project=self.project_id)
        from google.cloud import logging as cloud_logging

        entries = []
        for entry in client.list_entries(
            resource_names=[f"projects/{self.project_id}"],
            filter_=" AND ".join(clauses),
            order_by=cloud_logging.DESCENDING,
            max_results=limit,
        ):
            message, fields = _split_payload(entry.payload)
            labels = dict(entry.resource.labels) if entry.resource else {}
            name = next((labels[k] for _, k in MONITORED_RESOURCE.values() if k in labels), "")
            severity = str(entry.severity or "DEFAULT")
            if not severity_at_least(severity, min_severity):
                continue
            entries.append(
                LogEntry(
                    timestamp=entry.timestamp.isoformat() if entry.timestamp else "",
                    severity=severity,
                    resource=resource or name,
                    log_name=short_log_name(entry.log_name or ""),
                    message=message,
                    fields=fields,
                )
            )
        return entries
