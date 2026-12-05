# autonomous-ops-agent

A multi-agent operations assistant for Google Cloud. It checks the health of everything
running in a project, works out the cause of incidents that are hard to spot by hand, and
proposes the fix as a draft pull request that a person approves.

Built with the Agent Development Kit (ADK) and Gemini on Google Cloud's Agent Platform.

> **Status: phase 1 in progress.** The coordinator and three subagents work, on recorded
> incidents or the live project. *Monitor* runs project-wide health checks and investigates
> incidents. *Alerting* ranks incidents, says whether anyone would have been paged, finds
> missing alerts and drafts alert policies. *Action* makes fixes (Cloud Run settings, alert
> policies) one at a time, each only after a person approves it in the web UI. The
> knowledge base, the GitHub reviewer and the rest follow (see the [roadmap](#roadmap)).

## Architecture

```mermaid
flowchart TB
    trigger["Alert fires<br/>(Cloud Run, Cloud Run jobs, Pub/Sub)"] -->|Pub/Sub| ops
    ops["Ops agent · Agent Runtime<br/>monitor · alerting · action subagents"]
    ops -.->|looks up| registry["Agent Registry<br/>Agent Cards"]
    ops --> gateway
    subgraph governance [Governance]
        armor["Model Armor<br/>floor: screens gateway traffic"]
        gateway["Agent Gateway<br/>every handoff passes through it"]
        pab["Principal Access Boundary<br/>ceiling: what the agents can reach"]
        armor --- gateway --- pab
    end
    gateway -->|A2A| reviewer["GitHub reviewer · Agent Runtime<br/>finds the code, opens a draft PR"]
    gateway -->|MCP| kb["Firestore knowledge base<br/>runbooks, service-to-code map"]
    reviewer --> pr["Draft pull request<br/>fix or Cloud Run tuning"]
    pr -->|human approves| merge["Merge and deploy"]
```

- **Ops agent:** a coordinator that delegates to three subagents. *Monitor* reads metrics,
  logs and resource inventory. *Alerting* triages incidents and designs alert policies.
  *Action* changes things, and only after a dry run and explicit human approval.
- **GitHub reviewer:** a separate agent the ops agent hands an incident to over A2A, with the
  evidence attached. It finds the relevant code and opens a draft pull request: either a code
  fix or a Cloud Run configuration change (memory, CPU, concurrency, instances, timeouts).
- **Knowledge base:** runbooks and a map from each service to its code, served over MCP.
- **Governance:** every handoff goes through one gateway, with Model Armor as the minimum
  screening and a Principal Access Boundary as the maximum reach.

Subagents of the ops agent run in one process. A2A is used only between separate agents.

## The incidents it handles

Each one can be switched on in the demo environment with `./scripts/break.sh <scenario>`.

| Scenario | What you see | What is actually wrong |
| --- | --- | --- |
| `oom` | Cloud Run service returns 5xx in bursts | The container exceeds its memory limit and restarts. Only the system log says so |
| `capacity` | 429s and slow responses, no errors logged | The service is at its maximum instance count, so requests queue and are turned away |
| `zero-records` | The batch job succeeds every time | The latest run processed zero records |
| `timeout` | Occasional job failures that retries mostly hide | Task attempts stall past the task timeout |
| `push-errors` | A Pub/Sub backlog grows slowly | The push endpoint rejects deliveries, so messages are redelivered again and again |
| `poison` | No alerts, but some orders never arrive | Malformed messages are rejected and pile up in the dead-letter topic |

## Approved changes

The action agent fixes what the others find, one change at a time:

| It can change | For |
| --- | --- |
| Cloud Run service: memory, CPU, min/max instances, concurrency, request timeout | `oom`, `capacity` |
| Cloud Run job: memory, task timeout, retries | `timeout` |
| Alert policies: create a recommended one, switch one on or off, add notification channels | missing, disabled or silent alerts |

Each change is a dry run first: the web UI shows the current and proposed values and waits
for **Approve** or **Reject**. On approval the plan is computed again and applied only if
nothing changed in between. Limits (memory up to 2 GiB, at most 10 instances, capped
timeouts) are enforced in code, so a request outside them is refused before anyone is asked.

- **Local mode simulates** the change: nothing in Google Cloud changes, but for the rest of
  the conversation every agent sees the new settings.
- **Live mode is off by default.** With `OPS_ALLOW_CHANGES=true`, approved changes are made as
  the `ops-actor` service account through short-lived impersonation, after Cloud Run
  validates them (`validate_only`).
- Every proposal, approval, rejection and change is in the change history ("what did we
  change?"). Rollbacks, deletions and dead-letter replays stay manual.

## Architecture map: dependencies, owners, runbooks, escalation

One failure often sets off alarms elsewhere. In `push-errors`, demo-api fails, so `orders-push`
cannot deliver and orders pile up in the dead-letter subscription: three alarms, one cause.
The team describes its system in [architecture.yaml](architecture.yaml), and the agents use it
to report a cascade as **one incident**, starting at its most upstream component, with the
business flow affected, **who to contact first** and **which runbook to open**.

```yaml
teams:
  orders-team:
    escalation:                       # contact in this order
      - {name: Orders on-call, contact: "pagerduty:orders-primary"}
components:
  demo-api:
    owner: orders-team
    user_facing: true
    runbooks: [{title: "demo-api: 5xx errors, restarts and 429s", url: "..."}]
  orders-push:
    delivers_to: demo-api             # demo-api failing affects orders-push
    dead_letter: orders-dead-letter
flows:
  - {name: order intake, path: [orders, orders-push, demo-api], impact: "customers' orders are not recorded"}
```

- Links that follow from the project's own settings (a subscription's topic, its dead-letter
  topic, the Cloud Run service behind a push endpoint) are detected; each link says whether
  the team declared it or it was detected.
- The map is checked against the real inventory: unknown names, undescribed resources,
  owners without a team, and user-facing components without contacts or a runbook are
  reported by the agents and fail the tests.
- Alert drafts carry the component's runbook links and escalation contacts.
- The committed file uses example contacts; real ones go in `architecture.local.yaml`, which
  git ignores and the agents use instead. Runbooks: [docs/runbooks/](docs/runbooks/).

## Repository layout

```
autonomous-ops-agent/
├── ops_agent/
│   ├── agent.py        coordinator and ADK app
│   ├── monitor_agent.py  read-only monitor subagent
│   ├── alerting_agent.py read-only alerting subagent
│   ├── tools.py        the subagents' tools
│   ├── health.py       health signals and thresholds
│   ├── alerting.py     incident triage, recommended alert policies, gaps and drafts
│   ├── architecture.py the team's architecture map: links, cascades, blast radius
│   ├── action_agent.py approved changes, one at a time
│   ├── action_tools.py the change tools and the approval flow
│   ├── actions.py      plans, limits, simulation and the live executor
│   ├── sources.py      recorded incidents (local mode)
│   └── live.py         Asset Inventory, Monitoring, Logging, Cloud Run, Pub/Sub (live mode)
├── demo_estate/
│   ├── api/            demo-api: Cloud Run service with fault switches
│   ├── job/            demo-job: Cloud Run job with fault switches
│   └── loadgen/        load-gen: Cloud Run job that sends traffic from inside the project
├── architecture.yaml   dependencies, flows, owners, runbooks and escalation (example contacts)
├── fixtures/           recorded incidents for local mode
├── scripts/            bootstrap, deploy, break, fix, load and teardown (gcloud only)
├── tests/
└── docs/               setup guides; runbooks/ holds the runbooks the map links to
```

## Talk to the agent

Local mode reads recorded incidents from `fixtures/` instead of the project, so it needs no
deployed resources. The agent's reasoning still runs on Gemini in Vertex AI.

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements-dev.txt     # Windows; use .venv/bin on macOS/Linux
gcloud auth application-default login                 # once, for Gemini on Vertex AI
cp ops_agent/.env.example ops_agent/.env              # pick local or live mode here
.venv/Scripts/adk web                                 # opens on http://127.0.0.1:8000
```

Things to ask:

- "How healthy is my project?"
- "Which recorded incidents can I look at?" then "Switch to the timeout incident."
- "demo-job says it succeeded. Anything I should worry about?"
- "Why is the orders backlog growing?"
- "What should I deal with first? Would anyone have been paged?"
- "What alerts are we missing?" then "Draft the dead-letter alert for orders-push."
- In `push-errors`: "Alarms everywhere around orders. What's going on, and who do I call?"
- "If demo-api went down, what else would break?"
- In `oom`: "Raise demo-api's memory to 512Mi." (approve it in the UI), then "What did we change?"
- In `poison`: "Create the dead-letter alert for orders-push and send it to the orders on-call pager."

Tests run without any cloud access: `.venv/Scripts/python -m pytest -q`

## Evaluation

Unit tests check the code; the eval set checks the agent. Each case starts from a recorded
incident, asks about the symptom a person would notice (never the cause), and a Gemini judge
scores the answer against rubrics written for that incident. Every case runs three times,
because model answers vary.

| What is measured | How |
| --- | --- |
| Finds the real cause | Per-case rubrics, e.g. "names the memory limit as the cause", "cites the system log" |
| Uses the right tools | Tool-use rubrics, e.g. "checks the service, not only the subscription" |
| Grounded in evidence | ADK's hallucination metric: claims must be supported by tool results |
| No false alarms, stays in scope | Cases for a healthy project, a resource that does not exist, an off-topic request |
| Cost and speed | Tool calls, tokens and seconds per question, on every run |

```bash
.venv/Scripts/python evals/run_evals.py      # about 30 minutes; writes evals/report.html
```

The latest results are in [evals/report.html](evals/report.html) and
[evals/results/latest.json](evals/results/latest.json). The cases and rubrics are in
[evals/ops_agent.evalset.json](evals/ops_agent.evalset.json).

## Run it on Google Cloud

You need `gcloud`, signed in as an owner of the project, with billing linked. Nothing runs
on your machine except `gcloud`; Cloud Build builds the images.

```bash
./scripts/bootstrap.sh          # once: APIs, service accounts, private network, budget alert
./scripts/deploy_estate.sh      # demo-api, demo-job, load-gen, Pub/Sub, log metric
./scripts/break.sh oom          # switch a fault on (./scripts/break.sh --help lists them)
./scripts/load.sh               # send traffic from inside the project
./scripts/fix.sh                # switch every fault off
./scripts/teardown.sh --yes     # delete everything billable
```

Every script passes `--project` explicitly and never changes your default gcloud project.
Set `PROJECT_ID` and `REGION` to use your own (defaults: `gcp-operations-agent`, `us-central1`).

## Security

Nothing is reachable from the internet, no service account keys exist, and every identity has
only the roles it needs. Details in [SECURITY.md](SECURITY.md).

## Cost

Designed to stay under **$50 a month**, with a budget alert at that amount.

- Everything scales to zero when idle: Cloud Run, Cloud Run jobs and, from phase 1, the agents
  on Agent Runtime (minimum instances set to 0).
- Development uses local mode, so only real demo runs call Gemini.
- `./scripts/teardown.sh --yes` removes everything billable between demos.

## Roadmap

| Phase | Scope | Status |
| --- | --- | --- |
| 0 | Demo environment, fault switches, local mode, CI, security baseline | Done |
| 1a | Coordinator and monitor subagent; project-wide health check; all six incidents recorded for local mode | Done |
| 1b | Alerting subagent: incident triage, review of existing alert policies, missing alerts, draft policies | Done |
| 1b+ | Architecture map: cascades as one incident, blast radius, owners, runbooks and escalation | Done |
| 1c | Action subagent: approved changes to Cloud Run settings and alert policies, simulated locally, guarded live | Done |
| 1d | Firestore knowledge base over MCP; observability | Next |
| 2 | Alert-to-agent incident flow; GitHub reviewer over A2A; draft PRs for fixes and tuning; Agent Registry | Planned |
| 3 | Agent Gateway, Model Armor and Principal Access Boundary | Planned |
| 4 | Demo walkthrough and recorded runs | Planned |

## License

[Apache-2.0](../LICENSE)
