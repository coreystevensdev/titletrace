# TitleTrace

[![CI](https://github.com/coreystevensdev/titletrace/actions/workflows/ci.yml/badge.svg)](https://github.com/coreystevensdev/titletrace/actions/workflows/ci.yml)
![221 tests](https://img.shields.io/badge/tests-221-brightgreen)

TitleTrace researches property records for Pennsylvania and New Jersey addresses. A LangGraph workflow retrieves parcel data, runs five concurrent lookups and conditionally requests lien and tax details. Claude generates a structured report with missing-data indicators.

[Live demo](https://titletrace.coreystevens.dev/)

## Features

![TitleTrace after tracing a Wayne, PA address: the parcel panel, the five parallel lookups, the FEMA FIRM panel, the claims table, the drill-down branch that fired, and the prompt assembled from all of it](docs/demo.png)

The dashboard displays the parcel lookup, five concurrent data requests, conditional drill-down and assembled model prompt. Recorded responses are labeled separately from live results.

| Method | Path | What it does |
| --- | --- | --- |
| `POST` | `/api/trace` | The real trace, against the live vendors. Needs the vendor and model keys configured, and draws on the same monthly live-trace allowance as the demo route. Returns 429 with `Retry-After` past the per-IP hourly rate, and 503 with the reason when the monthly allowance is spent, since it has no recorded mode to fall back to. |
| `POST` | `/api/demo/trace` | The same trace behind the public page. Live when the keys are set, the model budget holds and the caller is under the hourly rate, recorded otherwise, and the response names which mode produced it. Being throttled degrades it to recorded rather than refusing, so the page keeps working. |
| `GET` | `/health` | Liveness only. Touches no vendor, no database and no model. |
| `GET` | `/` | The page above, served by the app rather than a CDN so it cannot drift from the route it calls. Kept out of the OpenAPI schema, so `/docs` lists the three JSON routes and not the HTML one. |

See [Demo and limitations](#demo-and-limitations).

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
    C5 -->|liens found| D1[fetch_lienholder_detail]
    C5 -->|tax delinquent| D2[fetch_tax_claim_detail]
    C5 -->|neither| E[synthesize_report]
    D1 & D2 --> E
    E --> Z
```

The synthesis node calls Claude once using a structured `submit_report` tool call. The prompt contains selected vendor fields, including addresses and owner and lienholder names, but excludes raw payloads and API credentials.

### Data source routing

| Coverage | Parcel + Owner | Tax | Liens | Zoning | Flood Zone |
|---|---|---|---|---|---|
| Philadelphia | OPA (free) | OPA (free) | ATTOM | ATTOM | FEMA NFHL, via OPA coordinates (unverified, see Known Limitations) |
| PA (non-Philly) | ATTOM | derived from ATTOM lien records | ATTOM | ATTOM | FEMA NFHL, via ATTOM coordinates |
| NJ | ATTOM | derived from ATTOM lien records | ATTOM | ATTOM | FEMA NFHL, via ATTOM coordinates |

## Tech Stack

| Layer | Technology | Why |
|---|---|---|
| Agent framework | LangGraph, pinned `>=1.0.10,<2` | Parallel Send API fans out across 5 data nodes concurrently; LangSmith traces every run |
| LLM | Claude via Anthropic SDK | Forced tool call (submit_report) guarantees structured output; prompt carries extracted fields, not raw vendor payloads or credentials |
| API | FastAPI + uvicorn | Async-native, Pydantic schema validation, auto-generated OpenAPI docs |
| HTTP | httpx.AsyncClient | Single shared connection pool across all 5 concurrent lookups; 30s timeout + exponential backoff on 429/503 |
| Data (Philadelphia) | OPA + OpenDataPhilly | Free Socrata endpoints, no key required; best parcel coverage for Philadelphia |
| Data (PA/NJ) | ATTOM Data API | Single vendor covering parcel, ownership, liens, encumbrances, and zoning across PA and NJ |
| Flood zone | FEMA NFHL ArcGIS REST | Public endpoint, no key, authoritative FIRM panel designation. Queried with the coordinates returned by whichever parcel lookup ran (ATTOM or OPA) |
| Tests | pytest + respx | respx intercepts httpx at the client level so all API calls are mocked without touching the network |
| Packaging | hatchling | PEP 517 build, `pip install -e .` for local dev |

## Getting Started

Requires `ANTHROPIC_API_KEY`. ATTOM coverage requires `ATTOM_API_KEY` (200 free calls/month at api.attomdata.com).

```bash
cp .env.example .env
# edit .env with your keys
docker compose up --build
```

Or run without Docker:

```bash
pip install -e ".[dev]"
uvicorn titletrace.api.main:app --reload
```

API: `POST /api/trace` with `{"address": "123 Main St, Philadelphia, PA 19103"}`

Full OpenAPI schema at `localhost:8000/docs` when running.

## Tests

```bash
pip install -e ".[dev]"
pytest -v
```

All 221 tests run without any API keys; CI runs with `-m "not integration"`. The `integration` marker is registered in `pyproject.toml` for future tests against live ATTOM data -- none are written yet:

```bash
INTEGRATION=true pytest -v -m integration
```

## Evaluation

The output evaluation uses five golden addresses and requires live API keys for successful parcel retrieval. The offline trajectory evaluation checks seven graph properties across three recorded addresses, including fan-out completeness, routing and conditional drill-down. It runs in CI and does not measure wall-clock concurrency.

```bash
python eval/eval.py
PYTHONPATH=src python -m eval.trajectory
```

## Demo and limitations

The demo uses live providers when configured and within budget; otherwise it labels recorded vendor responses and returns the assembled prompt instead of a fabricated model report. Philadelphia coordinate field assumptions have not been verified against a live response. Vendor quotas and per-worker throttling constrain live usage. The 221 reported tests use mocked transport; live ATTOM integration tests are not implemented.

## Further documentation

[Detailed engineering reference](README-engineering-reference.md)
