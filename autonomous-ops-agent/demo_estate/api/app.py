"""demo-api: a small Cloud Run service with faults you can switch on, for the ops agent demos.

Faults are read from environment variables on every request. scripts/break.sh and
scripts/fix.sh switch them by deploying a new revision with different variables.

  WORK_MS                   how long each /work request takes, in ms (default 50)
  FAULT_OOM_MB_PER_REQUEST  memory each /work request keeps and never frees, in MB (default 0, off)
  FAULT_PUSH_ERRORS         "1": /pubsub/push answers 500 to every message
"""

from __future__ import annotations

import base64
import json
import os
import sys
import time

from flask import Flask, request

app = Flask(__name__)

# Memory held on purpose by the OOM fault. It only grows until the instance is killed.
_leaked: list[bytearray] = []


def log(severity: str, message: str, **fields: object) -> None:
    """One JSON line on stdout; Cloud Run turns it into a structured log entry."""
    print(
        json.dumps({"severity": severity, "message": message, **fields}),
        file=sys.stdout,
        flush=True,
    )


def _int_env(name: str, default: int = 0) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


@app.get("/")
def health():
    return {"status": "ok"}


@app.get("/work")
def work():
    leak_mb = _int_env("FAULT_OOM_MB_PER_REQUEST")
    if leak_mb > 0:
        block = bytearray(leak_mb * 1024 * 1024)
        for i in range(0, len(block), 4096):  # touch every page so it counts as used memory
            block[i] = 1
        _leaked.append(block)
    time.sleep(_int_env("WORK_MS", 50) / 1000)
    return {"status": "done", "held_mb": sum(len(b) for b in _leaked) // (1024 * 1024)}


@app.post("/pubsub/push")
def pubsub_push():
    envelope = request.get_json(silent=True) or {}
    message = envelope.get("message") or {}
    context = {
        "message_id": message.get("messageId", ""),
        "delivery_attempt": envelope.get("deliveryAttempt"),
    }

    if os.environ.get("FAULT_PUSH_ERRORS") == "1":
        log("ERROR", "order handler unavailable", **context)
        return {"error": "order handler unavailable"}, 500

    try:
        order = json.loads(base64.b64decode(message.get("data", "")).decode("utf-8"))
        order_id = str(order["order_id"])
        amount = float(order["amount"])
    except (ValueError, KeyError, TypeError) as exc:
        # The handler rejects bad input instead of parking it, so Pub/Sub keeps redelivering
        # it until the dead-letter policy moves it aside.
        log("WARNING", "rejected malformed order", error=type(exc).__name__, **context)
        return {"error": "malformed order"}, 400

    log("INFO", "order processed", order_id=order_id, amount=amount, **context)
    return "", 204
