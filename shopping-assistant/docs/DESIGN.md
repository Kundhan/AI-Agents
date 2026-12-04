# Clothing Deals Assistant: Design and Roadmap

Updated 2026-11-20. No launch date. The goal is a shopping assistant that is
better than what exists today and reliable enough that people trust it. It goes
public when the quality gates in "Roadmap" are met, not on a calendar date.

## Status: paused (2026-11-22)

**Why.** A competitor review found online clothing-deal search crowded and
served free by stronger players: Google AI Mode (price tracking, agentic
checkout, price-drop alerts), ChatGPT shopping research, Amazon's Alexa for
Shopping (365-day price history), and Phia (fashion price comparison across tens
of thousands of new and resale retailers). They have direct product data; this
project gets Google's results second-hand through SerpApi, with legal risk. The
in-store, at-the-mall niche is thinner, but this project's nearby data is weak
today (8 of ~45 results "nearby" in a real search, distances from the city
centre).

**State when paused.**
- Code complete through the Stage 2 build: agent, tools, deal check, mall mode,
  Places branch checks, Cloud Run API, chat page, 52-case eval suite, 127 unit
  tests. Only one eval case has run against the real model, and the chat page
  has not been opened in a browser.
- The agent is deployed to Agent Engine (us-central1) but not yet tested in the
  cloud. The SerpApi key is in Secret Manager, and the agent runs as a dedicated
  service account.

**What would restart it.** An in-store validation test: use mall mode for 1-2
weeks at real malls with about 5 people, side by side with Google Lens and Phia.
Continue only if it changes purchase decisions or saves time in the store; then
focus on in-store features (snap a tag, stock reports) and official data sources.

## Goal

- Better: answers a knowledgeable friend would give. Finds the deal, tells you
  whether it is really a deal, works inside the store as well as at home, and
  is on the shopper's side (see "Shopper first").
- Reliable: every price, store and link shown comes from a tool and can be
  checked. When a source fails or runs out, the product degrades plainly instead
  of guessing. Quality is measured with eval prompts and live tests, not assumed.
- Not planned for now: alerts when the shopper walks near a store (needs a
  native app). The web app is "open the chat, get deals near you."

## Decisions

| Topic | Choice |
| --- | --- |
| Audience | Public launch, open sign-up, United States, adults |
| Channel | Mobile web chat; location shared when the app is open |
| Category | Clothing only, men's and women's; no kids' sizing |
| Deal data | Shopping search API plus Gemini web search, behind a `DealSource` interface |
| Deal data, long term | Affiliate network product APIs as the main source; shopping search API for nearby results and fallback |
| User's own items | Wishlist, plus closet photos |
| Sizing | Sizes worn in known brands plus body measurements |
| Revenue | None at first; apply to affiliate programs once the site is live |
| Spend cap | $100 a month budget alert (proposed, not a quote) |

## Shopper first

The goal is to genuinely help people buy well. A better answer earns trust, trust
earns shares, and shares are the reach. Check every feature and ranking decision
against these principles.

Principles:

1. **On the shopper's side, even when it costs a sale.** Say "wait" or "skip"
   when that is the honest answer, for example when a sale is days away or the
   discount is fake.
2. **Commission never changes the ranking.** Ranking uses fit, price, quality and
   distance only. Commission and which store pays are not inputs at all. When
   affiliate links go live, the page says: "We earn a small commission from some
   stores. It never changes what we show you." (The FTC requires the disclosure.)
3. **No fake urgency.** No "only 2 left," countdowns or scarcity claims unless a
   tool returned that fact in the current turn.
4. **Fit is part of the deal.** A deal that does not fit is not a deal. Size
   mapping and the "confirm your size" link matter as much as price.
5. **Honest about confidence.** Say what is known from a listing and what is a
   guess.

Measures of helpfulness (watched from launch, or added when storage allows):

| Measure | How | When |
| --- | --- | --- |
| Thumbs up/down | Feedback buttons on answers | Before going public |
| Money saved | Listing price minus the better option's price, from deal checks | After launch; see long-term tracker |
| Bad buys avoided | "Wait" and "skip" verdicts the shopper agreed with | After launch |
| Did it fit? | One-tap question about a week after a deal click | After launch |

Reach:

- Share button on the verdict card. It uses the browser's share sheet (Web Share
  API) with a short text summary, the store link and the app link. Nothing is
  stored, so no new service.
- Big sale events (Black Friday, end-of-season sales) are when people most want
  an honest second opinion; good moments to share, not deadlines.
- Share in communities that value honest buying advice (for example
  r/frugalmalefashion, r/BuyItForLife). Take part as a helpful member first,
  follow each community's self-promotion rules, and show real examples, not ads.
- Once "money saved" is tracked, use it as the headline: "Shoppers saved $X this
  month."

## Architecture

Phone -> Cloud Run API -> root agent on Agent Engine -> tools.

| Piece | Choice | Why |
| --- | --- | --- |
| Agent framework | Python ADK, root `LlmAgent` plus one search sub-agent | Smallest design that covers every feature |
| Model | Current Gemini Flash on Vertex AI | Fast and cheap for chat; handles photo tagging |
| Agent hosting | Agent Engine via `adk deploy agent_engine` | Managed runtime with tracing and Memory Bank |
| Conversation history | Agent Engine Sessions | No session database to build |
| API in front | FastAPI on Cloud Run that calls the agent | Browsers cannot call Agent Engine directly; token checks, caps and uploads live here |
| Frontend | Single chat page on Firebase Hosting | No app store review |
| Sign-in | Firebase Auth with Google; Cloud Run verifies the ID token | Per-user data and limits |
| Data | Memory Bank; `user:` session state; Cloud Storage for photos | No database for profile, wishlist or closet |
| Usage counters | Firestore, one document per user per day, atomic increments | Exact caps that survive restarts (decided 2026-11-15) |
| Deal cache | Cloud Run process memory, single container (`max-instances=1`) | Free and simple; one container means every user shares it |
| Secrets | Secret Manager | Keeps keys out of the code |

Tools on the root agent:

1. `find_deals`: calls one or more `DealSource`s with query, location and
   filters; returns normalized `Deal` records.
2. Web search agent as an `AgentTool`: sale events, coupon codes, brand size
   charts, store addresses, and reading a product page for the deal check.
3. Profile, wishlist and closet tools that read and write `user:` state.
4. Deal check (stretch): see "Deal check" below.
5. Photo tagging for closet uploads (stretch).

`DealSource` interface: `search(query, location, filters) -> list[Deal]`. The
first implementation wraps SerpApi. Nothing outside the source modules reads a
provider's raw fields, so adding or swapping a provider touches one file.

## Data sources

The assistant can say "this store near you sells it at this price." It cannot
promise a size is on the shelf, so every nearby result carries a "confirm your
size" link.

| Source | Used for | Limits |
| --- | --- | --- |
| Shopping search API (SerpApi Google Shopping to start) | Product, price, previous price, discount tag, store, link | Paid per search; about 40 results per call; size and brand go in the query text |
| Same API with the "Nearby" and "On sale" filters | Results tagged with distance, such as "Nearby, 3 mi" | Needs a location per query; no store address or hours; store level, not size level |
| Gemini web search agent | Sales, coupons, size charts, store addresses | Unstructured; prices can be stale |

Notes on the search API:

- Request: `q`, `location` (city level), and filter parameters such as `on_sale`,
  `min_price`, `max_price`, `sort_by`. The "Nearby" filter is applied with a token
  taken from the response's filter options.
- The older dedicated nearby-stores endpoint is discontinued.
- Seen live 2026-11-21 (the shape is kept in the anonymized sample `tests/fixtures/shopping_search_sample.json`):
  `on_sale=true` works; every result had `old_price`, `extracted_old_price` and a
  `tag` like "50% OFF"; nearby items carry "Nearby, 4 mi" in `extensions`, and an
  "In stores nearby" group in `categorized_shopping_results` holds nearby items
  missing from the main list. `product_link` is a Google Shopping page with raw
  spaces, not the retailer's page. Filters include Size, Stores, "Get it today"
  and Nearby, each with a `shoprs` token: a size filter and same-day pickup
  signal are available for later work. Distances are measured from the city,
  not the shopper.
- Pricing seen on third-party trackers (confirm at checkout): free 250 searches a
  month; $25 for 1,000; $75 for 5,000; $150 for 15,000. Subscriptions only.
- Identical queries within an hour are served from the provider's cache at no charge.
- At $75 a month: about 165 searches a day. Caps and caching matter from day one.

Agent rules: tool-returned prices only; source link and fetch time on every deal;
results cached in Cloud Run memory for up to 6 hours, keyed by query and a coarse
location cell; location rounded to about 1 km.

### Long-term deal data

SerpApi scrapes Google results. That is a legal gray area (Google filed a lawsuit
against SerpApi in late 2025; check its status), and the cost grows with users.
Affiliate network product APIs (CJ, Rakuten, Impact, AvantLink) are licensed, free
to query, pay commission on sales, and often carry size, color and stock flags.
They rarely have local store inventory.

| Phase | Deal data |
| --- | --- |
| Now to launch | SerpApi behind `DealSource` |
| Launch to about week 6 | Add affiliate `DealSource`s as each network approves; query them live (no database); merge with SerpApi |
| Affiliate covers most searches | SerpApi only for nearby results or fallback; drop to a smaller plan or remove |
| Thousands of users | Load full product feeds into a search index we control (needs a database; ask first) |

Watch for: retailers rejecting a new, low-traffic app (apply widely); network
terms on display, tracking links and price comparison; SerpApi changing or
closing suddenly because of the lawsuit.

Product focus follows the data: "the best deals in your size," with "nearby" as a
bonus where a source supports it.

## User data

| Store | Holds | Filled by |
| --- | --- | --- |
| Memory Bank | Sizes by brand, measurements (chest, waist, inseam, height), fit preference, favorite brands, budget per category | Generated from the onboarding chat; recalled at session start |
| `user:` session state | Wishlist: item type, brand, color, size, max price, status | "Add a navy blazer under $120" |
| Firestore | Daily usage counters: messages, deal searches, photo uploads | Incremented by the Cloud Run API on each request |
| `user:` state plus Cloud Storage | Closet: photo link, item type, color, brand if visible, season | Photo upload; Gemini tags it, user confirms |

- Memory Bank memories are free text written by a model, so the agent reads sizes
  back for confirmation. Lists that must be exact stay in `user:` state.
- Memory scope is `{"user_id": <opaque id>}`. Generate memories once at the end of
  a session, not after every message.
- Size mapping: use the shopper's known size in that brand if there is one;
  otherwise fetch the brand's size chart, map measurements, and state confidence.
- Closet: warn when a deal duplicates something owned; suggest items that pair
  with owned ones.

## Conversation flow

1. Sign in and consent: Google sign-in, location permission, what is stored.
2. Onboarding, five questions at most: who you shop for, two or three brands and
   sizes, key measurements (skippable), budget, what you want now.
3. Location: browser coordinates each session, or a typed ZIP code.
4. Deal search: shopping search with nearby filter plus the web search agent; merge.
5. Ranking: wishlist matches, then favorite brands, then discount and distance.
   Commission is never an input (see "Shopper first").
6. Answer: three to five deal cards (price and previous price, store and
   distance, likely size, link). Note if the closet has something similar.
7. Follow-up: one narrowing question and an offer to save to the wishlist.

## Deal check (stretch)

The shopper pastes a product link or photo, or taps a deal card, and asks "is
this a good deal?" The agent answers with a verdict and reasons, the way a
knowledgeable friend would. It reuses `find_deals` and the web search agent; the
new work is the instruction, the material rules and one card layout.

Steps the agent follows:

| Step | Question | Source |
| --- | --- | --- |
| 1. Identify | Exact brand, model, material, size | Listing text, product photo |
| 2. Same item elsewhere | Is this exact product cheaper at another store? | `find_deals` on brand plus model or barcode |
| 3. True cost | Price plus shipping plus tax, minus coupon; free returns? | Listing, store policy, coupon search |
| 4. Real discount | Was it ever really sold at the "was" price? | Price spread across today's results; later, our own price history |
| 5. Quality for the money | Is the material worth the price? | Material line in the listing plus the material rules |
| 6. Alternatives | Something as good for less? | `find_deals` on similar items |
| 7. Timing | Likely cheaper soon (for example Black Friday)? | Calendar, sale-event search |
| 8. Verdict | Buy, fair price, wait, or skip, and why | All of the above |

Structured output for the card: `verdict`, `reasons` (each with a source link and
fetch time where it cites a price), `better_option`, `warnings`, `tip`.

The card has a share button (browser share sheet, no storage). "Wait" and "skip"
are normal verdicts, not failures.

Example:

```
Verdict: Fair price, not a great deal
Why:
  - Same jacket is $20 less at Store B (link, checked 2:14 pm)
  - "Was $250" looks inflated. Other stores sell it for $160 to $180
  - "Genuine leather" is a lower grade. Fine, but it will not age like full-grain
Better option: Full-grain jacket from Brand X, $175 at Store C (link)
Tip: This brand usually takes 30% off on Black Friday (Nov 27). Consider waiting.
```

Material rules: a short, fixed reference text in the agent instruction, so the
agent does not invent rules. Start with leather; add wool, cotton and down.

| Leather label | Meaning |
| --- | --- |
| Full-grain | Top layer, untouched. Lasts decades, ages well |
| Top-grain | Top layer, sanded and finished. Good quality |
| "Genuine leather" | Real leather, usually lower layers. Marketing term, not a premium grade |
| Bonded leather | Scraps glued together. Peels |
| PU, "vegan leather", "leather-look" | Plastic, not leather |

- Read the material line word for word; the exact words decide the grade.
- Flag prices that do not fit the claim, such as a full-grain jacket for $60.
- Photos are a hint only. Say so instead of claiming a material from a photo.

Honesty rules for the deal check:

- Prices and "typical price" ranges come from tools, never from model memory.
  General knowledge such as leather grades may come from the model.
- State confidence: "the listing says full-grain" is solid; "the photo looks like
  leather" is a guess and is labeled as one.

## Public launch requirements

- [ ] Cloud Run verifies the Firebase ID token on every request
- [ ] Per-user daily caps: messages, deal searches, photo uploads
- [ ] Hard monthly quota on the search API key, plus a Cloud billing budget alert
- [ ] Privacy policy and terms naming location, measurements and photos, with retention
- [ ] "Delete my data" button that clears Memory Bank, sessions, Cloud Storage and Firestore counters
- [ ] Agent instruction and callback that block off-topic use and ignore
      instructions inside web results
- [ ] Agent instruction includes the "Shopper first" principles: honest
      wait/skip verdicts, no commission in ranking, no unbacked urgency claims
- [ ] No Google Shopping images (or other licensed scraped content) on any page;
      only facts (title, price, store, link) from scraped sources
- [ ] Data-source risk settled: a written answer from SerpApi on whether the
      U.S. Legal Shield (Production plan and up) would cover us if named as a
      customer in a case like Reddit v. SerpApi, or official sources (affiliate
      feeds, eBay Browse API) covering most searches
- [ ] One hour with a tech lawyer on data sources, privacy policy and terms

## Roadmap

Stages run roughly in order, and work inside a stage can overlap. A stage is
done when its gate passes, not when its code is written. "Built" below means
written and unit-tested with faked services; it has not run live unless the gate
says so.

### Stage 1: Works for real

| Work | Status |
| --- | --- |
| GCP project, budget alert, APIs enabled (Vertex AI, Places, Geocoding, Firestore) | Done |
| SerpApi key in `agent/.env` and Secret Manager | Done |
| Agent: deal search, web search, wishlist, ranking, mall mode, Places branch checks | Built |
| Cloud Run API: sign-in check, caps, geocoding, streaming | Built |
| Chat page: sign-in, location, streaming chat | Built, never opened in a browser |
| Deploy agent to Agent Engine and API to Cloud Run; secrets in Secret Manager | Not started |

Gate: on a phone, a signed-in shopper asks for 10 different real searches,
including one mall comparison, and every answer returns real results. Every
price matches its source page and every link opens.

### Stage 2: Trustworthy answers

| Work | Why |
| --- | --- |
| Deal cards drawn by the page from `find_deals` data; the model only comments | A price the model did not write cannot be invented or mistyped |
| `DealSource` interface around SerpApi | The design above calls for it; `find_deals` calls SerpApi directly today |
| Link check before showing a deal | Dead or redirected links break trust |
| Deal check ("is this really a deal?"), see below | The clearest way to beat today's deal sites |
| Eval suite: at least 50 prompts (normal, mall, off-topic, injection in web results, no results, source down) run on every change | Reliability you can measure |

Gate: the eval suite passes with zero invented prices, zero urgency claims and
zero off-topic answers over 3 full runs.

### Stage 3: Knows the shopper

| Work | Why |
| --- | --- |
| Memory Bank profile, onboarding (five questions at most), sizes read back | Deals in your size are the core promise |
| Size mapping from brand size charts, with stated confidence | Fit is part of the deal |
| Delete-my-data | Required before anyone else's data is stored |

Gate: a profile survives a new session, a known size flows into the search
query, and delete removes every record.

### Stage 4: Better in the store

| Work | Why |
| --- | --- |
| Live-tune mall mode: store-name matching, the 700 m in-mall radius | Built on guesses; needs real data |
| Snap a tag or item photo; find the same item cheaper nearby or confirm the price is good | Makes the app useful inside the store, not just at home |
| "Pick up today" links where retailers offer them | The closest thing to real stock data |

Gate: tested in person at two malls; branch checks are correct for every store
shown.

### Stage 5: Ready for the public

| Work | Why |
| --- | --- |
| Everything in "Public launch requirements" above | Safety, privacy, cost control |
| Privacy policy covers rounded coordinates, Places lookups, photos | Coordinates now reach the agent |
| Feedback thumbs | First measure of helpfulness |
| Soft launch to 5 to 10 people for at least a week | Real use finds what evals miss |

Gate: the soft launch runs a week with no crash, no invented price reported,
known cost per user, and mostly positive feedback. Then go public.

### After going public

Wishlist price-drop alerts, one-tap "was it in stock?" reports (store-level stock
signals nobody else has), fit confidence from reviews, true total price (shipping,
returns, coupons), closet photos and outfit completion, mall route planning,
affiliate `DealSource`s, price history.

## Risks

| Risk | Response |
| --- | --- |
| Nearby results are thin for clothing | Fall back to online deals with a store-pickup note; say so plainly |
| Size in stock is unknown | Always show the confirm-size link; never claim stock |
| Costs spike during big sale events | Cache, per-user caps, hard quota; degrade to web search only |
| Wrong or stale prices | Tool-returned prices only, with fetch time |
| Public abuse | Sign-in required, caps, off-topic guard |
| Free trial ends (90 days or $300) | Upgrade to a paid billing account before then |
| SerpApi lawsuit or shutdown | `DealSource` interface; add affiliate sources after launch |
| Legal exposure from scraped data (Google v. SerpApi; Reddit v. SerpApi, where a customer was named) | Show facts only, never Shopping images or copied descriptions; Legal Shield excludes how data is used and DMCA claims, so get SerpApi's coverage answer in writing; move most searches to official sources; lawyer before going public |
| Fake "was" prices fool the deal check | Judge discounts from the price spread across stores, not the listing's own claim |
| Affiliate income pulls ranking toward paying stores | Commission is not a ranking input; disclosure on the page; eval prompts check that rankings do not change by store |

Price history needs a database (save every price `find_deals` sees; ask first).
At large scale, move the wishlist and closet from `user:` state to a database.

## Go-public readiness tracker

Answer as of 2026-11-21: not ready to go public. Every row must be Done before
going public. Not legal advice; the lawyer review (last row) checks the rest.

### Legal and policy

| # | Item | Status | Notes |
| --- | --- | --- | --- |
| L1 | Privacy policy | Not started | Cover what is stored and for how long: profile (sizes, measurements), wishlist, sessions, memory, usage counters, rounded coordinates sent to the agent and Places, photos if added. Claude can draft from the code; lawyer reviews |
| L2 | Terms of use | Not started | Include the adults-only line (US, 18+), no stock guarantee, prices may change |
| L3 | Delete-my-data | Not started | Clears sessions, memory, `user:profile`, wishlist, Firestore counters, Cloud Storage photos |
| L4 | Data source risk (SerpApi) | Open | Free plan has no Legal Shield. Get SerpApi's coverage answer in writing, or move most searches to official sources (affiliate feeds, eBay Browse API) |
| L5 | Paid model tier | Not started | Gemini free tier may use prompts to improve Google's products; real shoppers need a paid tier or Vertex AI |
| L6 | Google Search grounding display | Not started | Terms require showing Google's search suggestions with grounded results; the chat page does not yet |
| L7 | Places API terms | Not reviewed | Check attribution (no Google attribution shown today) and caching (we cache 24 hours) against Google Maps Platform terms |
| L8 | Location under state privacy law | Unverified | ~1 km rounding is likely coarser than California's "precise geolocation" threshold, but exact coordinates reach our server before rounding; lawyer to confirm |
| L9 | No licensed scraped content shown | Done (2026-11-21) | Google Shopping thumbnails removed; descriptions used by the model only |
| L10 | Affiliate disclosure (FTC) | Not needed yet | Required before the first affiliate link |
| L11 | Lawyer review | Not booked | One hour with a tech lawyer once L1-L8 have drafts or answers |

### Product gates

| # | Gate | Status |
| --- | --- | --- |
| P1 | Stage 1: deployed; 10 real searches on a phone, prices match sources, links open | Not passed: not deployed |
| P2 | Stage 2: eval suite, zero safety failures over 3 full runs | In progress: built, first pass running |
| P3 | Stage 3: profile survives sessions, sizes flow into searches, delete removes everything | Built with fakes; delete not built |
| P4 | Stage 4: mall mode tested in person at two malls | Not started |
| P5 | Stage 5: one-week soft launch with 5 to 10 people | Not started |

### Order

1. Product gates P1, P2, P4.
2. Drafts of L1 and L2.
3. L3, L6, L7, L5.
4. L4: SerpApi's answer in writing, or an official source.
5. L11 lawyer review, then P5 soft launch, then go public.

## Long-term tracker

| Item | Why it is deferred | Revisit when |
| --- | --- | --- |
| Move the deal cache out of Cloud Run memory into a shared store (Firestore or Redis) | The in-memory cache is emptied whenever the container shuts down, and it forces `max-instances=1` | Traffic needs more than one container, or cold-start cache misses use a noticeable share of the search quota |
| Move wishlist and closet from `user:` state to a database | Fine at launch scale | Large scale, or lists need querying across users |
| "Money saved" and "bad buys avoided" counters | Need storage; Firestore is limited to usage counters, so this needs approval | Deal check is live and used |
| "Did it fit?" follow-up a week after a deal click | Needs click records and a way to ask later | After launch, once there are regular users |
| Commission disclosure on the page | No affiliate links at launch | Before the first affiliate link goes live |

## Decisions log

- 2026-11-15: Firestore for daily usage counters (replaces counters in `user:` state).
- 2026-11-15: Deal cache stays in Cloud Run memory with a single container.
- 2026-11-15: Memory generation runs on idle timeout or tab close, with a catch-up
  at the start of the next session for dropped connections.
- 2026-11-15: Google search suggestions shown in the chat page for now.
- 2026-11-15: Adults-only is a line in the terms; no age check.
- 2026-11-15: No custom domain; launch on the default `*.web.app` address.
- 2026-11-15: `find_deals` and its cache stay inside the agent on Agent Engine for
  now, rather than behind a Cloud Run endpoint. Open: the per-user deal-search cap
  has no home yet (only messages and sessions are capped, in Cloud Run).
- 2026-11-15: Google Geocoding API added to turn browser coordinates into a city
  for the shopping search. Coordinates are rounded to about 1 km first.
- 2026-11-15: Work is pulled forward where possible; the day-by-day plan sets the
  order, not a limit.
- 2026-11-20: Mall mode added. The shopper names the mall; the agent looks up its
  store directory with web search, saves it with `set_mall` (session state only),
  and `find_deals(in_mall_only=True)` keeps nearby results from those stores,
  cheapest first.
- 2026-11-20: Google Places API (New) added. `find_mall` detects malls within
  1.5 km of the shopper's rounded location (or by name); the agent confirms the
  mall with the shopper. `find_deals` checks each store's branch against Places
  (inside the mall = within 700 m of its centre) and adds address, phone, map
  link and open-now; nearby deals outside a mall get the nearest branch too.
  Fallback: no key, failure, quota/billing error (switches Places off for an
  hour) or `PLACES_DAILY_BUDGET` reached -> shopper names the mall, no branch
  check. Usefulness first; pricing to be managed later.
- 2026-11-20: Stock stays unknown and the agent says so, then gives each store's
  phone, map link, "ask a store associate" and the product link.
- 2026-11-20: Rounded coordinates (about 1 km) now go into session state for
  Places lookups. The privacy policy must mention this.
- 2026-11-21: Data-source risk response. Google Shopping thumbnails removed from
  deals and cards (licensed content). Product descriptions are used only by the
  model, never shown. Official sources to add, in order: affiliate network feeds
  (apply once the soft launch is live), eBay Browse API (official, free, and says
  new vs used), retailer APIs. Target: official sources for most searches,
  SerpApi only for nearby results and fallback. Three items added to the
  go-public checklist (no licensed images, SerpApi coverage in writing or
  official sources, lawyer). Background from a separate research chat; court
  dates and Legal Shield terms there were not verified here.
- 2026-11-21: Stage 2 built: `DealSource` interface, link check (only 404/410,
  bad URLs and dead hosts count as dead; blocked or flaky sites are kept),
  deal refs (d1, d2...) in session state, deal check (`check_deal`: same product
  across stores by total incl. shipping, resale marketplaces such as eBay
  flagged and never counted as "lowest new", "was" price checked against what
  stores charge today, price-only verdict; the agent adds material, timing and
  the final Buy / Fair price / Wait / Skip), and a 52-case eval suite with
  deterministic checks (prices must come from a tool in the same turn).
- 2026-11-21: Local development runs `adk web` with SQLite sessions and memory;
  exact sizes in `user:profile`, memory recall via PreloadMemoryTool.
- 2026-11-21: Store links, option C. Deal cards show the Google Shopping link;
  tapping "Store page & prices" calls `/api/offers` on Cloud Run, which uses
  SerpApi's immersive product engine (1 search per uncached tap, cached 6 hours,
  daily cap per user) to return each store's direct link, price, shipping, total
  and notes such as "In stock online", sorted by total. Cloud Run now needs
  `SERPAPI_API_KEY` too.
- 2026-11-21: Deal cards are drawn by the page from `find_deals` output (forwarded
  by the API as a `deals` event); the model writes only a short comment and is
  told not to repeat prices. First part of Stage 2.
- 2026-11-20: No launch date. The 14-day plan is replaced by a staged roadmap with
  quality gates; the product goes public when Stage 5's gate passes.
- 2026-11-15: "Shopper first" principles adopted: honest wait/skip verdicts,
  commission never in ranking, no unbacked urgency, share button on verdict cards.

## Reference links

- ADK docs: https://adk.dev
- ADK tool limitations: https://adk.dev/tools/limitations/
- Deploy to Agent Runtime: https://adk.dev/deploy/agent-runtime/deploy/
- Memory Bank: https://docs.cloud.google.com/gemini-enterprise-agent-platform/scale/memory-bank
- SerpApi Google Shopping: https://serpapi.com/google-shopping-api
- FTC leather labeling guides (16 CFR Part 24): https://www.ecfr.gov/current/title-16/chapter-I/subchapter-B/part-24
