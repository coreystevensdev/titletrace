# TitleTrace

[![CI](https://github.com/coreystevensdev/titletrace/actions/workflows/ci.yml/badge.svg)](https://github.com/coreystevensdev/titletrace/actions/workflows/ci.yml)
![330 tests](https://img.shields.io/badge/tests-330-brightgreen)

Give TitleTrace a Pennsylvania or New Jersey address and it gathers the property's public records in one place: who owns it, who has a claim on it and whether it is in a flood zone.

**[Try the live demo](https://titletrace.coreystevens.dev/)**

Built with Python, LangGraph, FastAPI, Claude, Pydantic and httpx.

![TitleTrace's result for a sample Philadelphia address. The owner and lot details come first, then five lookups side by side: two deeds, two open liens, no other claims, the property class and the flood zone.](docs/demo.png)

> [!NOTE]
> The demo uses sample data for three addresses, so the owners and debts it shows are made up. It stops before the report and shows what Claude would be sent. TitleTrace is a research aid, not a title search or legal advice.

## Problem

Before a property changes hands, someone has to check who owns it and which debts are tied to it. Deeds, liens (debts secured by the property), taxes and flood maps come from different places. When one of them doesn't answer, the blank is easy to mistake for good news.

## Solution

TitleTrace finds the property, then runs five lookups at the same time. When it finds a lien or an unpaid tax, it goes back for the details. Claude then writes the findings up as a report. A lookup that returns an error is listed as failed, not left blank.

## Evaluation

A believable report can still come from the wrong steps, so the steps are tested on their own. Code picks them, not Claude. Every commit runs three sample addresses through [seven checks](eval/trajectory.py). These three matter most:

| Check | Result | What it tells you |
| --- | ---: | --- |
| All five lookups ran | 3 of 3 | None of the five was skipped |
| Follow-ups match the findings | 3 of 3 | It digs further only when there is a lien or an unpaid tax |
| Right source for the address | 3 of 3 | Philadelphia's owner, deeds and taxes come from the city. Elsewhere they come from ATTOM, a property-data service |

This checks the steps, not the writing. A second set checks the end result, but it needs live keys and has no published results yet.

## Architecture

```mermaid
---
config:
  flowchart:
    wrappingWidth: 280
---
flowchart TB
    P["Find the property"] -->|not found| X["Stop, no report"]
    P --> L["Look up deeds, liens, other claims,<br/>property class and flood zone at once"]
    L --> T["Work out tax status"]
    T -->|lien or unpaid tax| F["Get the details"]
    T -->|neither| R["Claude writes the report"]
    F --> R
```

Claude is sent selected fields, including the address and the names of owners and lienholders. It never sees raw vendor replies or API keys.

## Tech stack

| Layer | Technology | Why |
| --- | --- | --- |
| Workflow | LangGraph | Runs the five lookups together, then picks the next step from what they found |
| Property data | Philadelphia OPA, ATTOM | The city's records are free. ATTOM covers the gaps and the rest of both states |
| Flood zones | FEMA flood maps | The official source, with no key needed |
| Report | Claude | Fills in set fields through a tool call, so nothing is picked out of prose |
| Requests | httpx | One shared connection pool, with a retry when a service is busy |
| Spending limit | [rolling-cost-cap](https://pypi.org/project/rolling-cost-cap/) | Refuses a model call once the month's $5 allowance is used |

## Getting started

```bash
git clone https://github.com/coreystevensdev/titletrace.git
cd titletrace
docker compose up --build   # then open http://localhost:8000
```

The sample addresses need no API keys. For live lookups, copy `.env.example` to `.env` and add ATTOM and Anthropic keys.

## Testing

All 330 tests run without any API keys, because stand-ins replace every outside service. CI requires 100% statement and branch coverage.

```bash
uv sync --locked --extra dev
uv run --frozen python -m pytest -m "not integration" --cov   # 330 tests (pytest + respx)
uv run --frozen python -m eval.trajectory                     # the route checks above
```

## Known limitations

- Live lookups list Philadelphia's property taxes as failed, because the city shares balances only as area totals.
- A Philadelphia condo building shows one unit's owner, because its units share a street address.
- Outside Philadelphia, unpaid tax is worked out from recorded liens, so a recent debt can be missed.
- ATTOM's sales and lien formats come from published examples, not a live answer, so a live lookup may be listed as failed.
- Hourly limits stop one burst of 30 requests from using up the month's 30 live traces, but a second server process would double those limits.

[The full list](README-engineering-reference.md#known-limitations) also covers rate limits and tracing.

## Documentation

- [Engineering reference](README-engineering-reference.md): data sources, routes, spending limits and both evaluations

## License

[MIT](LICENSE)
