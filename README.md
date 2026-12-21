# TitleTrace

[![CI](https://github.com/coreystevensdev/titletrace/actions/workflows/ci.yml/badge.svg)](https://github.com/coreystevensdev/titletrace/actions/workflows/ci.yml)
![221 tests](https://img.shields.io/badge/tests-221-brightgreen)

TitleTrace is a property-record research assistant for Pennsylvania and New Jersey. A LangGraph agent retrieves parcel data, runs five concurrent lookups, conditionally investigates liens and tax claims, and requests a structured report from Claude.

**[Try the demo](https://titletrace.coreystevens.dev/)** · [Engineering reference](README-engineering-reference.md)

![Recorded TitleTrace dashboard showing parcel information, parallel lookups, flood-zone details, conditional follow-up and the assembled model prompt](docs/demo.png)

## Highlights

- Five-way parallel fan-out for ownership, liens, encumbrances, zoning and flood-zone data.
- Provider routing through Philadelphia OPA, ATTOM and FEMA NFHL.
- Conditional follow-up based on lien and tax findings.
- Structured Claude report with missing-data indicators, using selected fields rather than raw provider payloads or credentials.
- Recorded demo mode, estimated model-cost reservations and monthly live-trace quotas.
- 221 tests (pytest + respx), a 100% combined coverage gate and offline trajectory evaluation.

## Architecture

```mermaid
flowchart TD
    A[Parse address] --> B[Fetch parcel]
    B -->|Error| Z[End]
    B --> C[Five parallel lookups]
    C --> D[Determine tax status]
    D -->|Liens found| E[Fetch lienholder detail]
    D -->|Tax delinquent| F[Fetch tax claim detail]
    D -->|Neither| G[Synthesize report]
    E --> G
    F --> G
    G --> Z
```

Both follow-up branches can run when the data warrants it. The synthesis node requests Claude's `submit_report` tool and validates the result with Pydantic. Recorded mode substitutes transport fixtures and skips the model call, showing the actual assembled prompt instead.

| Area | Parcel and owner | Tax status | Other lookups |
| --- | --- | --- | --- |
| Philadelphia | OPA | OPA | ATTOM and FEMA |
| Other PA and NJ | ATTOM | Inferred from ATTOM tax liens | ATTOM and FEMA |

**Stack:** Python, LangGraph, Anthropic SDK, FastAPI, Pydantic, httpx, Docker, uv, pytest, respx and optional LangSmith tracing.

## Run locally

Python 3.12+ and uv 0.13.10+ are required for local development. Copy `.env.example` to `.env` for Docker; supply `ATTOM_API_KEY` and `ANTHROPIC_API_KEY` for live requests. Recorded mode needs no keys.

```bash
cp .env.example .env
docker compose up --build
```

Without Docker, export the keys in your shell for live mode, then run:

```bash
uv sync --locked --extra dev
uv run --frozen uvicorn titletrace.api.main:app --reload
```

Open [localhost:8000](http://localhost:8000/) or [OpenAPI docs](http://localhost:8000/docs).

| Route | Purpose |
| --- | --- |
| `POST /api/trace` | Live trace; accepts JSON with an `address` string |
| `POST /api/demo/trace` | Live or recorded trace with explicit mode and reason |
| `GET /health` | Liveness check |

## Testing and evaluation

```bash
uv sync --locked --extra dev
uv run --frozen python -m pytest -v --tb=short -m "not integration" --cov
uv run --frozen python -m eval.trajectory
```

All 221 tests run without any API keys. CI checks lint, tests, the combined statement-and-branch coverage gate, trajectory evaluation, and README test-count consistency.

The offline trajectory harness scores seven workflow properties across three recorded addresses, including fan-out completeness, provider routing and conditional follow-up. It checks graph execution, not elapsed-time concurrency. A separate output harness covers five golden cases; it requires live keys for successful in-scope retrieval and is not a measure of legal title accuracy.

## Demo and limitations

- Recorded mode covers three sample addresses and returns no fabricated model report.
- The live routes share an estimated model-cost allowance (default $5/month) and a 30-trace monthly quota. Layered hourly throttles prevent draining the allowance in one burst of 30 requests under the default single-process configuration.
- Philadelphia's OPA coordinate field assumptions remain unverified against a live response. Outside Philadelphia, tax status is inferred from lien records and may miss delinquency that has not appeared in the provider index.
- Live ATTOM integration tests are not implemented. Model responses may be incomplete or incorrect; this is a research aid, not a certified title search.

See the [engineering reference](README-engineering-reference.md) for detailed provider routing, failure handling, rate limits, cost accounting, evaluation and test evidence.
