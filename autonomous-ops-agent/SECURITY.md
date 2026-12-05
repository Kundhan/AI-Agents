# Security rules

This project runs agents that can read telemetry and propose changes in a Google Cloud
project. These rules apply to every phase. A change that breaks one is a bug.

## Nothing is reachable from the internet

- `demo-api` uses **internal ingress**: Google's front end refuses requests from the internet
  before they reach the service. Only Pub/Sub push in the same project and the `load-gen` job
  (over the private `ops-demo` network) can call it, and each must also present an ID token
  for an identity that holds `roles/run.invoker` on that service.
- Cloud Run jobs have no endpoint at all.
- The private network has no public IPs and no inbound firewall rules.
- Agents on Agent Runtime are called through Google Cloud IAM only.
- The ADK web UI used for approvals runs on `127.0.0.1` on the operator's machine.

## No keys

- **No service account keys are ever created.** Scripts run as the signed-in operator
  (`gcloud` user credentials). Workloads use their attached service account through the
  metadata server, and the ops agent writes through short-lived impersonation of `ops-actor`.
- **The only secret is the GitHub App private key.** It lives in Secret Manager, is read at
  run time by the reviewer agent's service account only, and is exchanged for a GitHub token
  that expires after an hour and works on this repository only. See
  [docs/github-app-setup.md](docs/github-app-setup.md).
- `.gitignore` blocks `.env`, `*.pem` and key files.

## Least privilege

| Identity | Can do |
| --- | --- |
| `demo-api`, `demo-job`, `load-gen` | Write their own logs |
| `pubsub-pusher` | Invoke `demo-api` |
| `load-gen` | Invoke `demo-api` |
| `ops-reader` | Read metrics, logs, assets, Cloud Run, Pub/Sub and Firestore |
| `ops-actor` | Deploy new Cloud Run revisions that run as the demo identities, and create or update alert policies, only after a human approves the change. Only the signed-in operator can impersonate it (Token Creator on this account alone) |
| GitHub App | Read and write contents and pull requests on this repository; no workflow or admin access. `main` requires a reviewed pull request, so the app cannot merge |

## Changes need a human, and stay within bounds

The action agent's guardrails are code, not prompt instructions (`ops_agent/actions.py`):

- Every change pauses for approval in the ADK web UI, with the current and proposed values.
  On approval the plan is computed again; if anything changed since it was shown, nothing
  is applied.
- One change per approval, only on resources in the inventory, within fixed bounds (memory
  up to 2 GiB, at most 10 instances, timeouts and retries capped). Out-of-bounds requests are
  refused before anyone is asked.
- Local mode only simulates changes. Live mode refuses every change unless
  `OPS_ALLOW_CHANGES=true`, and then writes as `ops-actor` through impersonation that
  expires after 15 minutes. Cloud Run changes are validated first (`validate_only`).
- Every proposal, approval, rejection and change is recorded in the change history.
- No rollbacks, deletions, IAM changes or dead-letter replays: those stay manual.

## Public repository

- No project credentials, tokens or personal data are committed.
- The project ID and service account names appear in the scripts. They are identifiers, not
  credentials; IAM decides what anyone can do with them.
- Recommended GitHub settings: secret scanning with push protection, and Dependabot alerts.
