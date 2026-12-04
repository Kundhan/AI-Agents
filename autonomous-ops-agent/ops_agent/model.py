"""The Gemini model every agent uses, on Vertex AI with Application Default Credentials."""

from __future__ import annotations

from google.adk.models import Gemini
from google.genai import types

from . import settings

# Without a timeout, a request whose connection drops (for example while the machine sleeps)
# waits forever. Two minutes is well above the slowest call seen, and failed or timed-out
# calls are retried with backoff.
REQUEST_TIMEOUT_MS = 120_000
RETRIES = types.HttpRetryOptions(attempts=3, initial_delay=2, max_delay=20)


def gemini() -> Gemini:
    return Gemini(
        model=settings.model(),
        retry_options=RETRIES,
        client_kwargs={
            "enterprise": True,  # Vertex AI, signed in through ADC; no API key
            "project": settings.project_id(),
            "location": settings.model_location(),
            "http_options": {"timeout": REQUEST_TIMEOUT_MS},
        },
    )
