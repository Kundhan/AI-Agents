"""Chat with the deployed agent on Agent Engine from the terminal.

Usage (repo root):
  .venv\\Scripts\\python.exe scripts\\ask.py
  .venv\\Scripts\\python.exe scripts\\ask.py --location "Austin, Texas, United States"
  .venv\\Scripts\\python.exe scripts\\ask.py --user someone-else      # a different shopper

Type a message and press Enter. Type "new" to start a new session (memory and
profile carry over for the same --user), "quit" to exit.
Uses your gcloud application-default login and the GOOGLE_CLOUD_PROJECT
environment variable. Tool calls are shown as one line each.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
REGION = "us-central1"


def agent_name() -> str:
    if not PROJECT:
        sys.exit("Set GOOGLE_CLOUD_PROJECT to the project the agent is deployed in.")
    id_file = ROOT / "deploy" / "agent_engine_id.txt"
    if not id_file.exists():
        sys.exit("No deployed agent yet: run .\\scripts\\deploy_agent.ps1 first.")
    return f"projects/{PROJECT}/locations/{REGION}/reasoningEngines/{id_file.read_text().strip()}"


def short(obj, limit=140) -> str:
    text = json.dumps(obj, default=str)
    return text if len(text) <= limit else text[: limit - 1] + "…"


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", default="cli-tester", help="opaque shopper ID (sessions and memory are per user)")
    ap.add_argument("--location", help='e.g. "Austin, Texas, United States"')
    args = ap.parse_args()

    import agentplatform

    client = agentplatform.Client(project=PROJECT, location=REGION)
    app = client.runtimes.get(name=agent_name())

    async def new_session() -> str:
        state = {"location": args.location} if args.location else {}
        session = await app.async_create_session(user_id=args.user, state=state)
        sid = session["id"] if isinstance(session, dict) else session.id
        print(f"[new session {sid} for user {args.user}]")
        return sid

    session_id = await new_session()
    while True:
        try:
            message = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not message:
            continue
        if message.lower() in ("quit", "exit"):
            break
        if message.lower() == "new":
            session_id = await new_session()
            continue

        t0 = time.perf_counter()
        printed_label = False
        async for event in app.async_stream_query(user_id=args.user, session_id=session_id, message=message):
            content = event.get("content") or {}
            for part in content.get("parts") or []:
                if part.get("function_call"):
                    fc = part["function_call"]
                    print(f"  [tool] {fc.get('name')} {short(fc.get('args'))}")
                elif part.get("function_response"):
                    fr = part["function_response"]
                    resp = fr.get("response") or {}
                    summary = {k: resp[k] for k in ("status", "total_found", "price_verdict", "message") if k in resp}
                    print(f"  [result] {fr.get('name')} {short(summary)}")
                elif part.get("text") and not part.get("thought") and event.get("author") != "user":
                    if not printed_label:
                        print("agent> ", end="")
                        printed_label = True
                    print(part["text"], end="", flush=True)
        print(f"\n  ({time.perf_counter() - t0:.1f}s)")


if __name__ == "__main__":
    asyncio.run(main())
