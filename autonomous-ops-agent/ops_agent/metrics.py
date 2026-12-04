"""The Cloud Monitoring metrics the agent reads, and how each one is aggregated.

Live mode turns a spec into a Cloud Monitoring query. Local mode uses the same metric names,
so fixtures and live data look alike to the tools.
"""

from __future__ import annotations

from dataclasses import dataclass

# Our resource types, and how Cloud Monitoring and Cloud Logging identify each one.
MONITORED_RESOURCE = {
    "cloud_run_service": ("cloud_run_revision", "service_name"),
    "cloud_run_job": ("cloud_run_job", "job_name"),
    "pubsub_subscription": ("pubsub_subscription", "subscription_id"),
    "pubsub_topic": ("pubsub_topic", "topic_id"),
}


@dataclass(frozen=True)
class MetricSpec:
    metric: str
    resource_type: str  # one of MONITORED_RESOURCE's keys
    aligner: str  # Cloud Monitoring per-series aligner
    reducer: str  # cross-series reducer
    group_by: tuple[str, ...] = ()  # metric labels kept after reducing
    extra_labels: tuple[tuple[str, str], ...] = ()  # labels added to the result, e.g. a statistic
    description: str = ""


SPECS: dict[str, MetricSpec] = {
    s.metric: s
    for s in (
        MetricSpec(
            "run.googleapis.com/request_count",
            "cloud_run_service",
            "ALIGN_DELTA",
            "REDUCE_SUM",
            ("response_code",),
            description="Requests per interval, by HTTP response code",
        ),
        MetricSpec(
            "run.googleapis.com/container/memory/utilizations",
            "cloud_run_service",
            "ALIGN_PERCENTILE_99",
            "REDUCE_MAX",
            extra_labels=(("statistic", "p99"),),
            description="Container memory use as a fraction of the limit (p99)",
        ),
        MetricSpec(
            "run.googleapis.com/container/instance_count",
            "cloud_run_service",
            "ALIGN_MAX",
            "REDUCE_SUM",
            ("state",),
            description="Container instances, by state (active or idle)",
        ),
        MetricSpec(
            "run.googleapis.com/job/completed_execution_count",
            "cloud_run_job",
            "ALIGN_DELTA",
            "REDUCE_SUM",
            ("result",),
            description="Finished job executions, by result",
        ),
        MetricSpec(
            "run.googleapis.com/job/completed_task_attempt_count",
            "cloud_run_job",
            "ALIGN_DELTA",
            "REDUCE_SUM",
            ("result",),
            description="Finished task attempts by result; retries can hide failed attempts",
        ),
        MetricSpec(
            "logging.googleapis.com/user/demo_job_zero_record_runs",
            "cloud_run_job",
            "ALIGN_DELTA",
            "REDUCE_SUM",
            description="Job runs that reported success but processed zero records",
        ),
        MetricSpec(
            "pubsub.googleapis.com/subscription/oldest_unacked_message_age",
            "pubsub_subscription",
            "ALIGN_MAX",
            "REDUCE_MAX",
            description="Age of the oldest message not yet acknowledged, in seconds",
        ),
        MetricSpec(
            "pubsub.googleapis.com/subscription/num_undelivered_messages",
            "pubsub_subscription",
            "ALIGN_MAX",
            "REDUCE_SUM",
            description="Messages waiting in the subscription",
        ),
        MetricSpec(
            "pubsub.googleapis.com/subscription/push_request_count",
            "pubsub_subscription",
            "ALIGN_DELTA",
            "REDUCE_SUM",
            ("response_class",),
            description="Push deliveries, by how the endpoint answered",
        ),
        MetricSpec(
            "pubsub.googleapis.com/subscription/dead_letter_message_count",
            "pubsub_subscription",
            "ALIGN_DELTA",
            "REDUCE_SUM",
            description="Messages moved to the dead-letter topic",
        ),
    )
}


def specs_for(resource_type: str) -> list[MetricSpec]:
    return [s for s in SPECS.values() if s.resource_type == resource_type]
