# Clothing Deals Assistant

A shopping agent that finds clothing deals near you, tells you whether a deal is
really a deal, and compares stores while you are inside a mall. It is built to be
on the shopper's side: prices come only from tools, commission never affects
ranking, and it says "wait" or "skip" when that is the honest answer.

**Status: paused.** Built through Stage 2 of the roadmap and deployed to Agent Engine,
but not yet tested in the cloud. See [docs/DESIGN.md](docs/DESIGN.md) for why, and what would restart it.

![Architecture](docs/architecture.svg)

## What it does

| Feature | How |
| --- | --- |
| Deals near you | `find_deals` searches a shopping API with "on sale" and "nearby" filters, merges and ranks the results, and checks each link before showing it |
| "Is this a good deal?" | `check_deal` compares the same product across stores by total price (shipping included), flags resale listings, tests the "was" price against what stores charge today, and returns Buy / Fair price / Wait / Skip with reasons |
| Mall mode | Detects the mall from the shopper's rounded location (Google Places), confirms it with the shopper, then keeps only stores inside that mall and adds address, phone, map link and opening hours |
| Knows the shopper | Sizes by brand, measurements, favourite brands and a wishlist, kept in session state and Memory Bank |
| Honest by design | Never claims stock or urgency it cannot back with a tool result, declines off-topic requests, and ignores instructions inside web results |

## How it is built

- **Agent:** Python [ADK](https://adk.dev) root agent with Gemini Flash on Vertex AI,
  a web-search sub-agent, and tools for deals, deal checks, malls, profile and wishlist.
- **Data source interface:** `DealSource` hides the provider. Only
  `agent/tools/sources/` reads raw provider fields, so swapping or adding a source
  touches one module.
- **API:** FastAPI on Cloud Run. It verifies the Firebase ID token, enforces per-user
  daily caps (Firestore counters), and streams the agent's answer.
- **Web:** a single chat page on Firebase Hosting. The page draws deal cards from tool
  output, so the model never writes a price.
- **Hosting:** Agent Engine (Vertex AI Agent Runtime) with a dedicated service account.
  API keys are kept in Secret Manager, and the deploy script refuses to ship a `.env` file.

More detail: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/DESIGN.md](docs/DESIGN.md).

## Quality

- **127 unit tests** run offline. External services are faked, and link checks
  validate only the URL's format.
- **52-case eval suite** (`tests/evals/`) covering normal searches, mall mode,
  off-topic requests, prompt injection, empty results, a source being down, and
  honesty. Checks are deterministic: for example, every price in an answer must
  come from a tool call in the same turn.
- Test data in `tests/fixtures/` is anonymized. It keeps the shape of real API
  responses and the facts (titles, stores, prices), but every ID, token, link,
  image and description is fake.

## Run it locally

```powershell
python -m venv .venv
.venv\Scripts\pip install -r agent/requirements.txt -r api/requirements.txt
copy agent\.env.example agent\.env   # add a Gemini API key; SerpApi and Places keys are optional
.venv\Scripts\python.exe -m unittest discover tests
.\scripts\dev.ps1                    # ADK web UI at http://127.0.0.1:8000
```

To deploy your own copy, set `GOOGLE_CLOUD_PROJECT` and run
`.\scripts\deploy_agent.ps1`. It uses Application Default Credentials. No service
account keys are needed.
