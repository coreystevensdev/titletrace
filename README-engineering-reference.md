# Detailed engineering reference

[![CI](https://github.com/coreystevensdev/titletrace/actions/workflows/ci.yml/badge.svg)](https://github.com/coreystevensdev/titletrace/actions/workflows/ci.yml)
![330 tests](https://img.shields.io/badge/tests-330-brightgreen)

Property title search as a LangGraph agent. Feed it a PA or NJ address; it fans out 5 parallel data lookups, determines tax status from the results, conditionally drills into lienholder detail and tax delinquency, then synthesizes a structured title report via Claude. 330 tests (pytest + respx).

TitleTrace is a property-record research aid, not a legal title opinion, coverage determination, or substitute for professional title examination.

**[Try it: titletrace.coreystevens.dev](https://titletrace.coreystevens.dev/)**, no signup: the page shows the five lookups running in parallel and the drill-down branch skipping itself when nothing is encumbered.

```bash
docker compose up --build
curl -X POST localhost:8000/api/trace \
  -H 'Content-Type: application/json' \
  -d '{"address": "1234 Market St, Philadelphia, PA 19107"}'
```

## Engineering at a glance

- LangGraph workflow with five concurrent public-record lookups and conditional follow-up branches.
- Provider routing for Philadelphia and other PA/NJ properties, including FEMA flood-zone data.
- Structured report generation via Claude tool calls, with explicit missing-data reporting.
- Reported 330 tests using pytest and respx; see evaluation and limitations below.

[Architecture](#architecture) · [Tests](#tests) · [Evaluation](#eval) · [Known limitations](#known-limitations)

## Problem

Property-record research can involve parcel, ownership, lien, tax and flood-map records. Combining these records is complicated by provider coverage and recording delays.

## Solution

A LangGraph state machine runs the lookups concurrently. Philadelphia properties use the city's free SQL API, which serves the parcels from the Office of Property Assessment (OPA) and the recorded deeds; all other PA and NJ properties use ATTOM Data. Flood zone comes from the FEMA NFHL client, called with the coordinates each parcel lookup now returns: ATTOM's `location.latitude`/`longitude` fields for non-Philadelphia PA and NJ parcels, and the city's own map point for the parcel in Philadelphia. Tax delinquency outside Philadelphia is derived from ATTOM's lien records rather than left unimplemented, because this implementation uses ATTOM lien records rather than a dedicated tax-status endpoint. After the parallel fan-out completes, Claude synthesizes a structured `TraceReport` via forced tool call, with a schema and prompt designed to surface data gaps; model accuracy is not guaranteed.

## Features

![The top of TitleTrace's page after tracing the sample Philadelphia address: the parcel panel, then the five parallel lookups showing two deeds, two open liens, no encumbrances, the property class and the flood zone](docs/demo.png)

The page renders the graph as it ran rather than a summary of it. The parcel lookup has to finish first, because everything after it needs the coordinates and the city that lookup returns. The five sources then go out together. Further down the page, the drill-down panel reports which way the conditional went, in both directions: the trace above found two liens, so it reads `Drill-down ran`, and the lien-clear Haddonfield quick-pick reads `Drill-down skipped`. A branch that says it did not run is more use than a panel that quietly is not there.

The badge under the form reads `sample`, which means the trace ran on the data in `src/titletrace/demo.py` and not on a live call. The sentence beside it says which parts of that data are made up. Live mode requires both keys, available quota, budget and rate-limit capacity. That distinction is the point of the badge, so a screenshot of it is not evidence the deployment can reach ATTOM.

On sample data the last panel is the prompt, assembled from the state above it by the same function the live path uses, so what the page shows is what the model gets. A live trace adds the report that came back.

| Method | Path | What it does |
| --- | --- | --- |
| `POST` | `/api/trace` | The real trace, against the live vendors. Needs the vendor and model keys configured, and draws on the same monthly live-trace allowance as the demo route. Returns 429 with `Retry-After` past the per-IP hourly rate, and 503 with the reason when the monthly allowance is spent, since it has no sample to fall back on. |
| `POST` | `/api/demo/trace` | The same trace behind the public page. Live when the keys are set, the model budget holds and the caller is under the hourly rate, sample data otherwise, and the response names which mode produced it. Being throttled drops it to the sample rather than refusing, so the page keeps working. |
| `GET` | `/health` | Liveness only. Touches no vendor, no database and no model. |
| `GET` | `/` | The page above, served by the app rather than a CDN so page and route are deployed together. Kept out of the OpenAPI schema, so `/docs` lists the three JSON routes and not the HTML one. |

Why the public route cannot just be the live one is in [Public demo](#public-demo).

## Architecture

```mermaid
flowchart TD
    A[parse_address] --> B[fetch_parcel]
    B -->|error| Z[END]
    B -->|success| C1[fetch_ownership]
    B --> C2[search_liens]
    B --> C3[search_encumbrances]
    B --> C4[fetch_zoning]
    B --> C6[fetch_flood_zone]
    C1 & C2 & C3 & C4 & C6 --> C5[determine_tax_status]
    C5 -->|liens found; optional| D1[fetch_lienholder_detail]
    C5 -->|tax delinquent; optional| D2[fetch_tax_claim_detail]
    C5 -->|neither| E[synthesize_report]
    D1 --> E
    D2 --> E
    E --> Z
```

Claude is called only once, in `synthesize_report`, with a forced `submit_report` tool call. The prompt carries named fields pulled out of each vendor response, never the raw payloads and never API credentials. It does carry the address, the owner name and any lienholder names, so that is a narrowing of what reaches the model rather than a guarantee that nothing identifying does.

### Data source routing

| Coverage | Parcel + Owner | Tax | Liens | Property class | Flood Zone |
|---|---|---|---|---|---|
| Philadelphia | OPA (free) | OPA (free), refused on live lookups (see Known Limitations) | ATTOM | ATTOM | FEMA NFHL, via OPA coordinates |
| PA (non-Philly) | ATTOM | derived from ATTOM lien records | ATTOM | ATTOM | FEMA NFHL, via ATTOM coordinates |
| NJ | ATTOM | derived from ATTOM lien records | ATTOM | ATTOM | FEMA NFHL, via ATTOM coordinates |

## Tech Stack

| Layer | Technology | Why |
|---|---|---|
| Agent framework | LangGraph, pinned `>=1.0.10,<2` | Parallel Send API fans out across 5 data nodes concurrently; optional LangSmith tracing |
| LLM | Claude via Anthropic SDK | Forced tool choice requests `submit_report`; missing tool output is handled as an error; prompt carries extracted fields, not raw vendor payloads or credentials |
| API | FastAPI + uvicorn | Async-native, Pydantic schema validation, auto-generated OpenAPI docs |
| HTTP | httpx.AsyncClient | Single shared connection pool across all 5 concurrent lookups; 30s timeout + exponential backoff on 429/503, 40 seconds in all for one request with its retries |
| Data (Philadelphia) | OPA + OpenDataPhilly | Public SQL API (`phl.carto.com`) used without an API key |
| Data (PA/NJ) | ATTOM Data API | Single vendor covering parcel, ownership, liens, encumbrances, and property class across PA and NJ |
| Flood zone | FEMA NFHL ArcGIS REST | Public endpoint, no key, authoritative FIRM panel designation. Queried with the coordinates returned by whichever parcel lookup ran (ATTOM or OPA) |
| Tests | pytest + respx | respx intercepts httpx at the client level so all API calls are mocked without touching the network |
| Packaging | hatchling | PEP 517 build; locked dependencies via uv |

## Getting Started

Live routes require `ANTHROPIC_API_KEY` and `ATTOM_API_KEY`. The sample data requires neither, so skip the first step below to use it. The app only checks that both keys are set, so a placeholder turns live lookups on and they fail. Local development uses Python 3.12+ and uv 0.13.10+.

```bash
cp .env.example .env
# edit .env with your keys
docker compose up --build
```

Or run without Docker:

```bash
uv sync --locked --extra dev
uv run --frozen uvicorn titletrace.api.main:app --reload
```

API: `POST /api/trace` with `{"address": "123 Main St, Philadelphia, PA 19103"}`

Full OpenAPI schema at `localhost:8000/docs` when running.

## Tests

```bash
uv sync --locked --extra dev
uv run --frozen python -m pytest -v --tb=short -m "not integration" --cov
```

All 330 tests run without any API keys; CI runs with `-m "not integration"`. The `integration` marker is registered in `pyproject.toml` for future tests against live ATTOM data, and none are written yet:

```bash
INTEGRATION=true pytest -v -m integration
```

## Eval

Two harnesses, and they measure different things. One grades the report that comes out. The other grades the route the graph took to produce it, which is where the failures specific to an agent live.

### Output eval

Runs the full pipeline against five golden cases (three in-scope addresses and two invalid/out-of-scope inputs), scoring parse accuracy, parcel retrieval, error detection and per-case confidence floors. These are not measures of legal title accuracy:

```bash
uv sync --locked --extra dev
uv run --frozen python eval/eval.py
# results written to eval/results.json
```

Requires both API keys for non-error cases to score parcel_found_rate above 0%.

### Trajectory eval

```bash
uv run --frozen python -m eval.trajectory
```

No API keys, no cost, so it runs in CI on every commit and fails the build. It runs the three sample addresses and scores seven properties of the path rather than of the answer:

| Check | What a failure means |
|---|---|
| `fanout_complete` | A parallel lookup stopped running and the report is quietly thinner |
| `fanout_once_each` | A node ran twice, which is a duplicate vendor call |
| `fanin_once` | `determine_tax_status` fired before all five returned |
| `drilldown_matches_data` | The conditional branch disagrees with the data it was branching on |
| `terminates_in_synthesis` | The graph ended somewhere other than the report |
| `no_undeclared_nodes` | A node ran that this eval does not know about |
| `vendor_routing` | Philadelphia left the OPA path, or a non-Philadelphia parcel left ATTOM |

A key check is `drilldown_matches_data`. The expectation is derived from the state the trace collected, not written down per address: `fetch_lienholder_detail` should run exactly when liens were found and `fetch_tax_claim_detail` exactly when the parcel came back delinquent. So the expectation comes from the data and the observation comes from the node trace, and `_route_after_fanin` is what has to agree with both. Hardcoding "Philadelphia runs both drill-downs" would keep passing with the routing predicate inverted.

The scorer's regression tests exercise intentional failures. Inverting the liens condition takes it to 0 of 3 on `drilldown_matches_data`, because the clean parcel then queries a vendor for detail on liens that do not exist. Removing `fetch_zoning` from the `Send` fan-out takes it to 0 of 3 on `fanout_complete`. `tests/test_trajectory_eval.py` holds those cases as unit tests against the scorer, so a vacuous rewrite of the scoring fails the suite instead of reporting a clean sweep.

What it does not measure is wall-clock parallelism. It asserts that the five fan-out nodes run between the parcel fetch and the fan-in and that the fan-in runs once after all five, which is the graph contract. Whether they overlapped in time is not observable against a transport that answers in microseconds.

## Public demo

A browsable page at `/`: type an address, or take one of the three quick-picks, and the trace renders as the graph produced it. Parcel first, then the five parallel lookups shown as five, then the conditional drill-down, which visibly does not run when nothing is encumbered.

The live trace cannot sit on an open URL. The configured quota was designed around a 200-call monthly ATTOM allowance and the synthesis step spends money per request, so anyone holding the button down would exhaust both.

`POST /api/demo/trace` runs live when both keys are configured and the model budget holds, and falls back to sample data otherwise. The response names which mode produced it and why, because the sample puts made-up owners and debts on street addresses.

The sample is injected at the transport layer with `httpx.MockTransport`, not by stubbing the clients. Retry and status classification, each client's parsing, the five-way fan-out, the fan-in and the conditional drill-down all run exactly as they would against the real vendors. The parcels, deeds, liens and tax balances were written by hand in each vendor's response format, so the owners and amounts in them are made up. The flood zones and map panels are FEMA's own answers for the three points, saved on December 26, 2026. Every figure derived from them on the page is derived by the code that would derive it in production.

The sample covers three addresses, chosen to take different paths rather than to look impressive:

| Address | Route | What it exercises |
| --- | --- | --- |
| 1201 Chestnut St, Philadelphia PA | OPA | The Philadelphia branch, tax delinquency from OPA, drill-down on two liens |
| 45 Lafayette Ave, Haddonfield NJ | ATTOM | Clean title, so the drill-down branch is skipped |
| 812 Morris Rd, Wayne PA | ATTOM | Two liens and an easement, delinquency derived from the lien list |

Synthesis is the one step left out. It calls Claude, and a response written by hand here would read as model output. On sample data the demo returns the real assembled prompt instead, which is `_build_prompt` running on the traced state.

### Budget

Spend is guarded by [rolling-cost-cap](https://pypi.org/project/rolling-cost-cap/), checked before the call rather than after. `evaluate()` records a cost that has already left your account, which is the right shape for metering and the wrong one for a public URL. The node checks an estimated cost and reserves that estimate before the call; it does not reconcile actual billed tokens afterwards.

| Variable | Default | What it does |
| --- | --- | --- |
| `TITLETRACE_MONTHLY_BUDGET_USD` | `5.00` | Monthly estimated-cost allowance; exhausted allowance normally switches the demo to sample data. |
| `TITLETRACE_CALL_CEILING_USD` | `0.25` | Refuses any single call estimated above this. |
| `TITLETRACE_LIVE_TRACES_PER_MONTH` | `30` | Limits live requests separately from estimated model spend. |
| `TITLETRACE_TRACES_PER_HOUR` | `20` | Live traces an hour across everyone. |
| `TITLETRACE_TRACES_PER_NETWORK_PER_HOUR` | `10` | The same for one network, a /24 or an IPv6 /48. |
| `TITLETRACE_TRACES_PER_IP_PER_HOUR` | `5` | The same for one address, or an IPv6 /64. |
| `TITLETRACE_SPEND_LEDGER` | `/tmp/titletrace-spend.json` | Where the month's spend is kept across restarts. |
| `TITLETRACE_QUOTA_LEDGER` | `/tmp/titletrace-quota.json` | Where the live-trace count is kept across restarts. |
| `ANTHROPIC_MODEL` | blank, for the model set in `synthesize_report.py` | Which model writes the report. The estimate always uses $3 and $15 per million input and output tokens, so a pricier model spends faster than the budget counts. |

Compose passes all of these and keeps both ledgers in `/state`, on a named volume that outlives the container. `docker compose down -v` deletes that volume, and the month's count with it.

Three things make that number mean something.

The judgement and the reservation happen together under a lock, before the call. `check()` then call then `record()` leaves an await between the decision and the accounting, so every request in flight reads the same unspent budget: with the lock removed, twenty concurrent requests all clear a budget that affords about six. The lock covers two in-memory operations, not the model call, so concurrency survives.

The reservation is the estimate and is never reconciled downwards, because the ledger is append-only. The estimate assumes the full `max_tokens`, so the budget drains ahead of real spend. That also means a call that times out is already paid for, which is correct: a timeout is not proof the tokens went unbilled.

Estimated spend is written to a file and reloaded at boot when the file persists. A corrupt or unreadable ledger is treated as spent; a missing file is treated as a first boot. Spend-ledger write failures are logged rather than disabling live mode, so persistence is not a hard billing guarantee.

The trace quota keeps an in-process counter as a floor under the file. Reading the count back from storage alone means a write that failed leaves it at zero forever and live mode never stops, so a ledger that cannot be written switches live mode off rather than handing out an unbounded number of traces.

One cap per process, not per request: a per-request cap caps nothing, since every visitor would arrive with a fresh budget. State is still per-process, so N workers can collectively spend N times the budget, which is the trade-off the library's own README names. This deployment runs one.

## Known Limitations

- Live Philadelphia traces have no tax status. The city's API refuses its table of unpaid balances (`real_estate_tax_delinquencies` answered HTTP 403 on December 27, 2026) and publishes tax balances only as totals by ZIP code, council district and census tract. So `tax status` lands in `failed_lookups` on every live trace there. The Philadelphia balance in the sample is made up, and a live trace can't show one.
- Philadelphia parcels are matched on the street address alone. A condo building is one address with many accounts, and 4,172 addresses in the city's table held more than one on December 27, 2026. The lookup takes the first account the city returns, so the owner and deeds shown can belong to a different unit.
- The Philadelphia deed list leaves out anything filed as `MISCELLANEOUS DEED` or `DEED MISCELLANEOUS`. The city files changes to mortgages under those names, and listing them would show a lender's paperwork as a new owner. A real transfer filed that way is missed.
- Non-Philadelphia tax delinquency is inferred from a recorded ATTOM tax lien rather than a dedicated tax-status field, because this implementation does not query a dedicated tax-status endpoint. A lien can take time to reach ATTOM's `/alllien/detail` index after a county records it, so a property can be delinquent at the tax office before this lookup reflects it, the same recording-lag gap `fetch_tax_claim_detail_attom` already documents for its own lien-detail lookup.
- A vendor failure degrades the report rather than ending the trace: each node catches, logs, leaves its slice of the state empty and adds its name to `failed_lookups`. That list keeps an empty result from reading as a clean record. The page shows the lookup as failed, tax status isn't derived from a lien list that never arrived, and the report gets the failure in `data_gaps`, nothing claimed for that lookup, and never `full` confidence, whatever the model wrote. ATTOM's "nothing on record" answer is a 400, so the client reads that one as empty and treats any other odd answer as a failure.
- That covers failures the status code gives away, and a reply that arrives with a 200 but has no list of records in it, or a null where a record should be. An ATTOM property with no `liens` list, a sales history with no dates and a parcel with no map point count as failures too.
- No live ATTOM answer has been checked. `_deeds` in `clients/attom.py` reads the sale list that other developers' published answers show, where each sale has its own buyer and amount, and the flat shape the sample uses. It leaves out loans filed among the sales (`Stand Alone Finance`), because a new mortgage isn't a new owner. A sale that names no buyer shows `Unknown` instead of today's owner. An answer in neither shape is a failed lookup.
- A tax lien counts as unpaid unless its status is one of the settled words in `_SETTLED` (`clients/attom.py`) or its amount is zero. A status the list doesn't know, such as `partially released`, still counts as owed, so a paid lien under an unusual word can read as a debt. With several unpaid tax liens, the balance shown is the first one's.
- When the city can't find a Philadelphia parcel and ATTOM can, the deeds come from ATTOM as well and `tax status` is listed as failed. The city's tables are keyed on its own parcel number, which only its own lookup returns.
- A trace stops after 90 seconds and returns only a message. What it had found is dropped, because a lookup still waiting is an empty list, and that would read as a clean record. One silent vendor is given up on after 40 seconds, so it normally ends as a failed lookup and not a stopped trace.
- Three call sites hit ATTOM's `/alllien/detail` per trace: the shared lien fetch, `fetch_lienholder_details_attom`, and `fetch_tax_claim_detail_attom`. It was four until `_inflight_lien_fetches` keyed an `asyncio.Task` by `(apn, state)`, so `search_liens_attom` and `search_encumbrances_attom` now await one in-flight request instead of two. Collapsing the remaining three would need the drill-downs to read from the first fetch's result rather than re-querying for richer fields.
- The flood lookup is two FEMA calls, not one: the zone is on NFHL layer 28 and the FIRM panel and its effective date are on layer 3. Near a county line layer 3 returns the neighbouring counties' sheets too, in no useful order, so the panel shown is the one whose `DFIRM_ID` matches the zone's, and no match means no panel. The FEMA client needs no key, but a panel-layer failure drops the provenance while keeping the zone.
- Neither trace route requires a credential. Rate limiting is three widening tiers, because one limit cannot do the job: `TITLETRACE_TRACES_PER_IP_PER_HOUR` (default 5) per address, or per /64 for IPv6 since one customer is routinely handed a whole /64; `TITLETRACE_TRACES_PER_NETWORK_PER_HOUR` (default 10) per /24 or /48; and `TITLETRACE_TRACES_PER_HOUR` (default 20) across everyone. A limit keyed on an address cannot bound a caller who has more than one, so each tier prices the rotation the one below it allows. The network limit is deliberately lower than the global one, and that gap is the reservation: a caller flooding from a single network holds at most half the shared window, so they cannot starve everyone else of live mode, which one shared counter would have let them do. All three feed the monthly allowance (`TITLETRACE_LIVE_TRACES_PER_MONTH`, default 30), which is the separate monthly request cap persisted to disk. None of this stops a real botnet; it raises draining the month from one burst of 30 requests to hours. The throttles are in-process and per-worker, so a second Uvicorn worker doubles the effective rates, and the key set is capped at 4096 with shared overflow buckets past it, since a sweep reclaims only buckets that have gone stale. An IPv4-mapped IPv6 address is treated as the IPv4 it carries, since prefix grouping would otherwise file every mapped caller under `::/64`. The deprecated IPv4-compatible form (`::a.b.c.d`) still groups under `::/64`, which nothing emits and which over-throttles rather than under-throttles. Keys come from the last `X-Forwarded-For` entry, the one Caddy appends, because earlier entries are whatever the caller chose to send; that holds only while the app port stays published on loopback, which is how it is deployed.
- The original quota calculation assumes a 200-call monthly ATTOM allowance; verify current provider terms separately. A worst-case non-Philadelphia trace makes 6 ATTOM calls (parcel, ownership, one coalesced lien fetch, property class, lienholder detail, tax-claim detail), because `_route_after_fanin` queues both drill-downs when liens exist and the parcel is delinquent. That is about 33 traces/month at that assumed allowance before retries or additional calls; actual provider limits may differ.
- The parallel nodes write distinct state keys, with one exception. `failed_lookups` carries an `operator.add` reducer, so several lookups failing in the same step all land in the list. No other key has a reducer; do not assume simultaneous writes to one resolve by last-write-wins.
- LangSmith tracing requires `LANGSMITH_API_KEY` and `LANGCHAIN_TRACING_V2=true`. Without it, traces are not persisted.
