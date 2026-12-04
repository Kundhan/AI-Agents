"""API settings, read from the environment (Secret Manager values arrive as env vars)."""

import os


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except ValueError:
        return default


# Full resource name printed by `adk deploy agent_engine`:
# projects/<project>/locations/<region>/reasoningEngines/<id>
AGENT_ENGINE_RESOURCE = os.getenv("AGENT_ENGINE_RESOURCE", "")
GEOCODING_API_KEY = os.getenv("GEOCODING_API_KEY", "")
SERPAPI_API_KEY = os.getenv("SERPAPI_API_KEY", "")

# Comma-separated list of origins allowed to call the API (the Firebase Hosting URL).
ALLOWED_ORIGINS = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "").split(",") if o.strip()]

DAILY_MESSAGE_CAP = _int("DAILY_MESSAGE_CAP", 40)
DAILY_SESSION_CAP = _int("DAILY_SESSION_CAP", 20)
DAILY_OFFERS_CAP = _int("DAILY_OFFERS_CAP", 60)
MAX_MESSAGE_CHARS = 1000
