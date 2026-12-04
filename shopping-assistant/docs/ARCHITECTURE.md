# Architecture

![Architecture diagram](architecture.svg)

The same diagram as text, so it can be read and edited without the image:

```mermaid
flowchart LR
    chat["Mobile web chat<br/>shares location when open"]
    fb["Firebase Hosting + Auth<br/>chat page, Google sign-in"]
    api["Cloud Run API (FastAPI)<br/>token check, caps, cache, photo uploads"]
    agent["Root agent on Agent Engine<br/>ADK with Gemini Flash"]
    deals["Deal search tool"]
    serp["Shopping search API<br/>(external)"]
    search["Web search agent<br/>Google Search tool only"]
    mem["Memory Bank + Sessions<br/>sizes, wishlist, closet"]
    gcs["Cloud Storage<br/>closet photos"]
    sm["Secret Manager"]

    fb -- serves page --> chat
    chat -- HTTPS + ID token --> api
    api -- verifies sign-in --> fb
    api -- query with opaque user ID --> agent
    api -- uploads --> gcs
    agent --> deals --> serp
    agent -- AgentTool --> search
    agent --> mem
    agent -- photo tagging --> gcs
    sm -. API key .-> deals
```

## Request path

1. The chat page (Firebase Hosting) signs the shopper in with Firebase Auth.
2. The page sends each message, the ID token and rounded location to the Cloud Run API.
3. Cloud Run verifies the token, checks the per-user caps, and calls the agent on
   Agent Engine with an opaque user ID.
4. The root agent recalls the shopper's profile from Memory Bank and reads the
   wishlist and closet from `user:` session state.
5. It calls the deal search tool (shopping search API) and the web search agent,
   merges and ranks the results, and returns deal cards.
6. At the end of the session, memory generation runs once for that user.
