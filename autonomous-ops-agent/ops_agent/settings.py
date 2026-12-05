"""Runtime settings, read from the environment each time so tests and sessions can change them.

GOOGLE_CLOUD_PROJECT   the project the agent watches (default gcp-operations-agent)
OPS_REGION             region of the Cloud Run resources (default us-central1)
OPS_MODE               local (recorded incidents, default) or live (the project itself)
OPS_SCENARIO           recorded incident used in local mode (default healthy)
OPS_MODEL              Gemini model (default gemini-3.8-flash)
OPS_MODEL_LOCATION     Vertex AI location for the model (default global)
OPS_ALLOW_CHANGES      true lets the action agent change the live project (default: off; local
                       mode only ever simulates changes)
OPS_ACTOR_SA           service account live changes are made as (default ops-actor@PROJECT)
OPS_ARCHITECTURE       architecture file (default architecture.local.yaml if present, else
                       architecture.yaml)
"""

from __future__ import annotations

import os


def project_id() -> str:
    return os.environ.get("GOOGLE_CLOUD_PROJECT", "gcp-operations-agent")


def region() -> str:
    return os.environ.get("OPS_REGION", "us-central1")


def mode() -> str:
    return os.environ.get("OPS_MODE", "local").lower()


def default_scenario() -> str:
    return os.environ.get("OPS_SCENARIO", "healthy")


def model() -> str:
    return os.environ.get("OPS_MODEL", "gemini-3.8-flash")


def model_location() -> str:
    return os.environ.get("OPS_MODEL_LOCATION", "global")


def architecture_file() -> str:
    return os.environ.get("OPS_ARCHITECTURE", "")


def allow_changes() -> bool:
    return os.environ.get("OPS_ALLOW_CHANGES", "").strip().lower() == "true"


def actor_service_account() -> str:
    return os.environ.get("OPS_ACTOR_SA", f"ops-actor@{project_id()}.iam.gserviceaccount.com")
