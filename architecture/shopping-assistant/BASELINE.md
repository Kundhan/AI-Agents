# shopping-assistant: baseline

**Status: Confirmed 2026-12-05.** Drawn from `docs/ARCHITECTURE.md` and
`docs/DESIGN.md`. This file and `baseline/` are frozen; change them only on an
explicit "rebaseline". If the project restarts with the in-store focus from
`docs/DESIGN.md`, treat that shift as a deviation or a rebaseline.

**Project state: paused since 2026-11-22.** Do not start new work unless the
owner says it has resumed. The restart condition is in `docs/DESIGN.md`
(an in-store validation test at real malls).

Diagram: [`baseline/architecture.drawio`](baseline/architecture.drawio) (frozen)
· current: [`architecture.drawio`](architecture.drawio)

## Original idea

A clothing deals assistant that is better than today's shopping tools and
reliable enough to trust: it finds the deal, says whether it really is a deal,
works inside the store as well as at home, and is on the shopper's side.
Every price, store and link comes from a tool; nothing is invented.

## Components

| Component | Role |
| --- | --- |
| Mobile web chat (Firebase Hosting) | Chat page; shares location when open |
| Firebase Auth | Google sign-in |
| Cloud Run API (FastAPI) | Verifies ID token, per-user caps, cache, photo uploads, calls the agent with an opaque user ID |
| Root agent on Agent Engine | ADK, Gemini Flash; one root `LlmAgent` |
| Deal search tool | Shopping search API (SerpApi) behind a `DealSource` interface |
| Web search agent | Separate agent with Google Search only, used as an `AgentTool` |
| Memory Bank + Sessions | Sizes, wishlist, closet; scoped by user ID |
| Cloud Storage | Closet photos |
| Secret Manager | API keys |
| Firestore | Per-user daily usage counters only |

## Principles that define this architecture

- Clothing only, US adults, mobile web (no native app, no walk-by alerts).
- Deal cards are drawn by the page from tool data; the model only comments.
- Tool-backed prices only; no commission in ranking.
- Degrade plainly when a source fails; never guess.

## Route

| # | Milestone | Gate | Status at baseline |
| --- | --- | --- | --- |
| 1 | Works for real | 10 real searches on a phone, every price and link correct | Built, not deployed end to end |
| 2 | Trustworthy answers | 50+ eval prompts, zero invented prices over 3 runs | Built; evals barely run live |
| 3 | Knows the shopper | Profile survives sessions, size flows into search, delete works | Not started |
| 4 | Better in the store | Tested at two malls; branch checks correct | Not started |
| 5 | Ready for the public | One-week soft launch, no invented prices, known cost per user | Not started |

## Related

This is the **public** repo. A private repo mirrors this architecture on
purpose. When a deviation is approved here, ask the owner whether to mirror it
there. Nothing from the private repo (names, IDs, contacts, unpublished plans)
is written into this repo.
