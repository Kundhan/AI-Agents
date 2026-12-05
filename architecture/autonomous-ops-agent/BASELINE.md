# autonomous-ops-agent: baseline

**Status: Confirmed 2026-12-05.** Drawn from the committed
`autonomous-ops-agent/README.md` (commit `ad9e039`), with the Wiz reviewer added
as optional at the owner's request. This file and `baseline/` are frozen;
change them only on an explicit "rebaseline".

Diagram: [`baseline/architecture.drawio`](baseline/architecture.drawio) (frozen)
· current: [`architecture.drawio`](architecture.drawio)

## Original idea

A multi-agent operations assistant for Google Cloud. It checks the health of
everything running in a project, works out the cause of incidents that are hard
to spot by hand, and proposes the fix as a **draft pull request that a person
approves**. Built with ADK and Gemini on Agent Platform.

## Components

| Component | Role | Boundary |
| --- | --- | --- |
| Ops agent (Agent Runtime) | Coordinator | Delegates to three in-process subagents |
| Monitor subagent | Metrics, logs, resource inventory, health checks, incident investigation | Read-only |
| Alerting subagent | Incident triage, paging check, alert gaps, draft policies | Read-only |
| Action subagent | Changes things | Only after a dry run and explicit human approval |
| GitHub reviewer (separate agent) | Finds the code, opens a draft PR (code fix or Cloud Run tuning) | Reached over **A2A** only |
| Firestore knowledge base | Runbooks, service-to-code map | Reached over **MCP** |
| Wiz reviewer (**optional**) | Checks proposed fixes for vulnerabilities | Separate agent over **A2A**; building it is on route, skipping it is not a gap |
| Agent Registry | Agent Cards for lookup | |
| Agent Gateway | Every handoff passes through it | Governance |
| Model Armor | Floor: screens gateway traffic | Governance |
| Principal Access Boundary | Ceiling: what the agents can reach | Governance |
| Architecture map (`architecture.yaml`) | Dependencies, flows, owners, runbooks, escalation; cascades reported as one incident | Data |

## Principles that define this architecture

- Subagents of the ops agent run in one process. A2A is used only between separate agents.
- Every handoff goes through one gateway.
- Fixes are draft PRs; a human approves before merge and deploy.
- Writes need a dry run and explicit approval.
- Local mode (recorded incidents) and live mode both stay supported.

## Route

| # | Milestone | Status at baseline |
| --- | --- | --- |
| 0 | Demo environment, fault switches, local mode, CI, security baseline | Done |
| 1a | Coordinator and monitor subagent; health check; six incidents recorded | Done |
| 1b | Alerting subagent: triage, policy review, missing alerts, drafts | Done |
| 1b+ | Architecture map: cascades, blast radius, owners, runbooks, escalation | Done |
| 1c–1d | Action subagent with approvals in ADK web UI; Firestore KB over MCP; guardrails and observability | **Next** (action subagent in progress, uncommitted) |
| 2 | Alert-to-agent incident flow; GitHub reviewer over A2A; draft PRs; Agent Registry; optional Wiz reviewer over A2A | Planned |
| 3 | Agent Gateway, Model Armor, Principal Access Boundary | Planned |
| 4 | Demo walkthrough and recorded runs | Planned |

## Related

This is the **public** repo. A private repo mirrors this architecture on
purpose. When a deviation is approved here, ask the owner whether to mirror it
there. Nothing from the private repo (names, IDs, contacts, unpublished plans)
is written into this repo.
