"""load-gen: a Cloud Run job that sends traffic to demo-api from inside the project.

demo-api accepts internal traffic only, so load comes from this job over the private VPC
instead of from a laptop. It signs each request with an ID token for its own service
account, fetched from the metadata server; no keys are involved.

  TARGET_URL   demo-api base URL (set by scripts/load.sh)
  REQUESTS     how many requests to send (default 300)
  PARALLEL     how many at a time (default 10)
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

METADATA_TOKEN_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/"
    "service-accounts/default/identity?audience={audience}"
)


def id_token(audience: str) -> str:
    request = urllib.request.Request(
        METADATA_TOKEN_URL.format(audience=audience), headers={"Metadata-Flavor": "Google"}
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.read().decode()


def call(url: str, token: str) -> str:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return str(response.status)
    except urllib.error.HTTPError as exc:
        return str(exc.code)
    except (urllib.error.URLError, TimeoutError) as exc:
        return type(exc).__name__


def main() -> dict[str, int]:
    base = os.environ["TARGET_URL"].rstrip("/")
    requests = int(os.environ.get("REQUESTS", "300"))
    parallel = int(os.environ.get("PARALLEL", "10"))
    token = id_token(base)
    with ThreadPoolExecutor(max_workers=parallel) as pool:
        results = Counter(pool.map(lambda _: call(f"{base}/work", token), range(requests)))
    summary = dict(sorted(results.items()))
    print(json.dumps({"severity": "INFO", "message": "load finished", "responses": summary}))
    return summary


if __name__ == "__main__":
    sys.exit(0 if main() else 1)
