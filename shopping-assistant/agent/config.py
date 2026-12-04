"""Settings read from the environment (agent/.env locally, deploy settings in the cloud)."""

import os

from google.adk.models import Gemini

# Model name, pinned. Avoid "-latest" aliases: they move to the newest model,
# which is often the most overloaded (seen 2026-11-21 on the free tier).
# Override with AGENT_MODEL in agent/.env.
MODEL_NAME = os.getenv("AGENT_MODEL", "gemini-3.5-flash")

# On Vertex AI, Gemini 3.x models are served from the "global" location only
# (checked 2026-11-21: us-central1 returns 404). Agent Engine runs in a region
# and sets GOOGLE_CLOUD_LOCATION to it, so the model client gets its own
# location here, as ADK documents for Gemini(client_kwargs=...).
MODEL_LOCATION = os.getenv("AGENT_MODEL_LOCATION", "global")
_PROJECT = os.getenv("GOOGLE_CLOUD_PROJECT", "")
_ON_VERTEX = os.getenv("GOOGLE_GENAI_USE_ENTERPRISE") == "1" or \
    os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").lower() in ("1", "true")


def make_model():
    """Returns the model for an agent: a Gemini object pinned to the model's
    location on Vertex AI, or the plain model name for a Gemini API key."""
    if _ON_VERTEX:
        kwargs = {"enterprise": True, "location": MODEL_LOCATION}
        if _PROJECT:
            kwargs["project"] = _PROJECT
        return Gemini(model=MODEL_NAME, client_kwargs=kwargs)
    return MODEL_NAME
