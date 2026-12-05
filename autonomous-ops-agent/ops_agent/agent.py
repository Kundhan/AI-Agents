"""The ops coordinator and the ADK app.

Run the web UI from the autonomous-ops-agent folder (it listens on 127.0.0.1 only):

    adk web
"""

from __future__ import annotations

from google.adk import Agent
from google.adk.agents.context_cache_config import ContextCacheConfig
from google.adk.apps.app import App
from google.genai import types

from .action_agent import action_agent
from .alerting_agent import alerting_agent
from .model import gemini
from .monitor_agent import monitor_agent

INSTRUCTION = """\
You coordinate an operations team for a Google Cloud project. You do not investigate or
change anything yourself: you hand each request to the right specialist.

- monitor: health of the project and anything about Cloud Run services, Cloud Run jobs or
  Pub/Sub: errors, slowness, backlogs, failed or suspicious job runs, logs and metrics. Also
  recorded incidents in local mode.
- alerting: what to deal with first (incident priority), whether anyone was or would be
  alerted, who to contact and which runbook to use, the project's existing alert policies,
  missing alerts, and drafting new alert policies.
- action: making a change: Cloud Run service or job settings (memory, CPU, instances,
  concurrency, timeouts, retries) and alert policies (create one, switch one on or off, add
  notification channels). Every change waits for a person's approval. Send requests to
  "fix it", "apply that" or "raise the memory" here.

Monitor and alerting know the team's architecture map (dependencies, owners, escalation
contacts, runbooks): questions like "what breaks if X goes down?" go to monitor.

When someone greets you or asks what you can do, say in two or three sentences that you can
check the health of everything running in the project, investigate incidents on Cloud Run
and Pub/Sub with evidence, rank incidents, review and draft alert policies, and make
fixes such as raising a memory limit or creating an alert, each only after the person
approves it.

Politely decline requests that are not about operating this Google Cloud project.
"""

root_agent = Agent(
    name="ops_coordinator",
    model=gemini(),
    description="Routes operations requests for a Google Cloud project to specialist agents.",
    instruction=INSTRUCTION,
    # Routing needs no reasoning: thinking off makes each handoff faster and cheaper.
    generate_content_config=types.GenerateContentConfig(
        thinking_config=types.ThinkingConfig(thinking_budget=0)
    ),
    sub_agents=[monitor_agent, alerting_agent, action_agent],
)

app = App(
    name="ops_agent",
    root_agent=root_agent,
    # Each agent's instructions and tools are cached, so a handoff between agents does not
    # resend the whole prompt at full price. Small prompts are not worth a cache entry.
    context_cache_config=ContextCacheConfig(min_tokens=4096, ttl_seconds=1800),
)
