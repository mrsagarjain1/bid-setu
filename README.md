# PNC Bidding AI — Road Construction Tenders Backend

An async Python 3.12 backend for collecting active Indian government road-construction tenders (`asyncio` + `primp` + `selectolax`), normalizing and storing them in MongoDB (`pymongo` native async), and serving a Tender247-style REST API via FastAPI for frontend UIs and downstream LangChain AI workflows.

---

## Architecture

```mermaid
flowchart LR
    Portals["Govt Portals\n(NHIDCL live; PMGSY / NHAI / MoRTH ready)"]
    HTTP["PoliteHttpClient\n(primp + TLS verify + rate limit + block detection)"]
    Parser["Pure HTML Parsers\n(selectolax.lexbor)"]
    Classifier["Road Classifier & AI Text Builder"]
    DB[("MongoDB Atlas\ntenders | raw_pages | scrape_runs")]
    API["FastAPI /api/v1\n(List, Detail, Filters, Categories, Stats, Admin)"]
    UI["Frontend UI (Next.js / React)"]
    AI["LangChain Pipeline (Future)\nPDF extraction, summaries, Vector Search"]

    Portals --> HTTP --> Parser --> Classifier --> DB
    DB --> API --> UI
    DB --> AI
```

### Key Capabilities
- **Active-only guarantees & corrigendum handling:** Default queries (`status=active`, `road_only=true`) enforce `closing_at > now` at query time. Revised Bid Due Dates from detail pages are merged cleanly while preserving original dates and recording `change_history`.
- **Deterministic road classification:** Automatically separates road/highway/bridge/tunnel/consultancy tenders from non-road administrative bids (e.g., office leases) and tags subcategory chips (`highway-construction`, `bridges-tunnels`, `widening-upgradation`, `resurfacing-repair`, `rural-road`, etc.).
- **Idempotent upserts & deduplicated raw snapshots:** Unique `(source, source_key)` index prevents duplicates across runs and generates URL-safe tender IDs (`tnd_<16hex>`). `raw_pages` stores HTML only when its SHA-256 changes.
- **Strict TLS verification & polite scraping:** Combines `certifi` with the Windows OS certificate store (`ROOT`/`CA`) so Indian government portals verify with `verify=True`. Detects maintenance pages and CAPTCHA gates and stops safely without bypassing them.
- **LangChain & Atlas Vector Search ready:** Every tender document carries `text_for_ai`, direct official government PDF URLs (`NIT`, `RFP`, `DCA`, `Schedules`, `Corrigendum`), and a reserved `ai` sub-document (`summary`, `embedding`, `embedding_model`, `processed_at`).

---

## Folder Structure

```text
pnc-bidding-ai/
├── .env.example                       # Environment variable template (safe to commit)
├── .gitignore
├── pyproject.toml                     # uv dependencies, CLI scripts, ruff & pytest config
├── uv.lock
├── README.md
├── src/pnc_bidding/
│   ├── app.py                         # FastAPI app factory, lifespan, CORS, error handlers
│   ├── main.py                        # ASGI entrypoint (`pnc_bidding.main:app`)
│   ├── cli.py                         # CLI entrypoints (`pnc-api`, `pnc-scrape`)
│   ├── core/
│   │   ├── config.py                  # Pydantic BaseSettings (`SecretStr` for secrets)
│   │   ├── exceptions.py              # Domain/HTTP error hierarchy (`AppError`, `ScraperBlockedError`)
│   │   └── logging.py                 # Structured logging setup
│   ├── domain/
│   │   ├── models.py                  # Canonical Tender, TenderDocument, RawPage, ScrapeRun models
│   │   └── classifier.py              # Road subcategory classifier & `build_text_for_ai()`
│   ├── db/
│   │   ├── client.py                  # PyMongo native `AsyncMongoClient` (`tz_aware=True`)
│   │   ├── indexes.py                 # Idempotent index setup on all 3 collections
│   │   └── repositories/
│   │       ├── tenders.py             # Upserts with diff tracking, search, facets, stats, expiry
│   │       ├── raw_pages.py           # Deduplicated HTML snapshot archive
│   │       └── runs.py                # Scrape audit trail
│   ├── scraper/
│   │   ├── http.py                    # `primp` async client, CA bundle, tenacity retries, block detection
│   │   ├── base.py                    # `BaseScraper` ABC & `SourceDescriptor`
│   │   ├── registry.py                # Portal source registry
│   │   ├── runner.py                  # `ScrapeOrchestrator` (concurrent across sources)
│   │   └── sources/
│   │       ├── nhidcl/                # NHIDCL Drupal listing/detail parser & scraper (active)
│   │       └── gepnic/                # Shared GePNIC base for PMGSY, NHAI, MoRTH (plug-in ready)
│   ├── services/
│   │   ├── tender_service.py          # Read/query orchestration
│   │   └── scrape_service.py          # Per-source `asyncio.Lock` & admin scrape triggers
│   └── api/
│       ├── deps.py                    # FastAPI DI & constant-time `X-API-Key` check
│       ├── schemas/
│       │   ├── common.py              # `PaginatedResponse[T]`, `ErrorResponse`, `HealthResponse`
│       │   └── tenders.py             # Card, detail, facets, category chips, stats, admin schemas
│       └── v1/
│           ├── router.py              # Mounts all routers under `/api/v1`
│           ├── health.py              # `GET /api/v1/health`
│           ├── tenders.py             # `GET /api/v1/tenders`, `GET /api/v1/tenders/{id}`
│           ├── metadata.py            # `/filters`, `/categories`, `/stats`, `/sources`
│           └── admin.py               # Protected `/admin/scrape/*`, `/admin/runs`, `/admin/expire-stale`
└── tests/
    ├── conftest.py                    # In-memory repository fakes & ASGI AsyncClient fixture
    ├── fixtures/                      # Real NHIDCL HTML snapshots for offline tests
    ├── unit/                          # Parser, classifier, and block-detection tests
    └── api/                           # End-to-end API v1 tests
```

---

## Prerequisites & Setup

- **Python:** 3.12+ (managed automatically by `uv`)
- **Package manager:** [`uv`](https://docs.astral.sh/uv/)
- **Database:** MongoDB Atlas (M0 free tier works well) or local MongoDB 7+

### 1. Install dependencies
```powershell
cd C:\Users\user\Documents\ai\pnc-bidding-ai
uv sync
```

### 2. Configure `.env`
Copy `.env.example` to `.env` and fill in your credentials:

| Variable | Required | Default | Description |
|---|---|---|---|
| `MONGODB_URI` | Yes | — | MongoDB Atlas or local connection string |
| `MONGODB_DB` | No | `pnc` | Target database name |
| `ADMIN_API_KEY` | Yes (for admin) | `None` | Required `X-API-Key` header for `/api/v1/admin/*` |
| `APP_ENV` | No | `development` | `development`, `staging`, `production`, or `test` |
| `LOG_LEVEL` | No | `INFO` | Logging verbosity |
| `API_HOST` / `API_PORT` | No | `127.0.0.1` / `8000` | Uvicorn bind address |
| `CORS_ORIGINS` | No | `http://localhost:3000,...` | Comma-separated allowed frontend origins |
| `SCRAPER_REQUEST_DELAY_SECONDS` | No | `1.5` | Minimum polite delay between requests per portal |
| `SCRAPER_TIMEOUT_SECONDS` | No | `25.0` | HTTP request timeout |
| `SCRAPER_MAX_PAGES_PER_SOURCE` | No | `20` | Pagination safety cap per run |
| `SCRAPER_FETCH_DETAILS` | No | `true` | Fetch individual tender detail pages for PDFs & revised dates |
| `SCRAPER_CA_CERT_FILE` | No | *(auto)* | Optional custom PEM CA bundle override |

> **Security:** Never commit `.env`. Rotate your MongoDB password and set a strong random `ADMIN_API_KEY` before deploying outside local development.

---

## Running the Backend

### Run the Scraper (CLI)
```powershell
# Scrape NHIDCL current tenders (listing + detail pages) into MongoDB
uv run pnc-scrape --source nhidcl

# Scrape all enabled sources concurrently
uv run pnc-scrape --source all

# Fast listing-only pass (skip detail PDFs)
uv run pnc-scrape --source nhidcl --no-details
```

To run periodically on Windows, create a Windows Task Scheduler job pointing to `uv run pnc-scrape --source all` in the project directory (for example every 6 hours).

### Start the FastAPI Server
```powershell
# Development mode with auto-reload
uv run pnc-api --reload

# Production / custom host & port
uv run pnc-api --host 0.0.0.0 --port 8000
```

Interactive documentation is served automatically at:
- **Swagger UI:** `http://127.0.0.1:8000/docs`
- **ReDoc:** `http://127.0.0.1:8000/redoc`

---

## API Reference (`/api/v1`)

### Endpoints Overview

| Method | Endpoint | Auth | Purpose |
|---|---|---|---|
| `GET` | `/api/v1/health` | Public | Liveness + MongoDB ping (`200` or `503`) |
| `GET` | `/api/v1/tenders` | Public | Paginated, filterable tender listing cards |
| `GET` | `/api/v1/tenders/{tender_id}` | Public | Full tender details, official PDF links, dates, history, `text_for_ai` |
| `GET` | `/api/v1/filters` | Public | Dynamic sidebar facets (states, cities, sources, orgs, subcategories, bounds) |
| `GET` | `/api/v1/categories` | Public | Road subcategory chips with live tender counts |
| `GET` | `/api/v1/stats` | Public | Dashboard header KPIs (`active_tenders`, `closing_today`, `closing_within_7_days`, `updated_today`) |
| `GET` | `/api/v1/sources` | Public | Registered portals, enabled flags, and latest scrape run status |
| `POST` | `/api/v1/admin/scrape/{source}` | `X-API-Key` | Trigger scrape for `nhidcl`, `pmgsy`, `nhai`, `morth`, or `all` |
| `GET` | `/api/v1/admin/runs` | `X-API-Key` | Audit log of recent scrape runs |
| `POST` | `/api/v1/admin/expire-stale` | `X-API-Key` | Flip past-due `active` tenders to `expired` |

### Query Parameters on `GET /api/v1/tenders`
- `status`: `active` (default) | `expired` | `all`
- `road_only`: `true` (default) | `false`
- `q`: keyword search across title, tender ID, organization, state, city, and matched keywords
- `state`, `city`, `source` (`nhidcl` | `pmgsy` | `nhai` | `morth`), `subcategory`, `organization`
- `has_corrigendum`: `true` | `false`
- `value_min`, `value_max`: estimated bid value bounds in INR
- `closing_from`, `closing_to`: ISO 8601 date bounds
- `sort`: `latest_updated` (default) | `closing_soon` | `closing_latest` | `value_desc` | `value_asc`
- `page` (default `1`), `page_size` (default `50`, max `100`)

### Example Requests (PowerShell)

```powershell
# List active road tenders sorted by soonest closing date
Invoke-RestMethod "http://127.0.0.1:8000/api/v1/tenders?sort=closing_soon&page_size=20"

# Filter by state and subcategory chip
Invoke-RestMethod "http://127.0.0.1:8000/api/v1/tenders?state=Arunachal+Pradesh&subcategory=highway-construction"

# Fetch UI filter facets and dashboard stats
Invoke-RestMethod "http://127.0.0.1:8000/api/v1/filters"
Invoke-RestMethod "http://127.0.0.1:8000/api/v1/stats"

# Trigger an on-demand NHIDCL scrape (admin)
Invoke-RestMethod -Method Post `
  -Uri "http://127.0.0.1:8000/api/v1/admin/scrape/nhidcl" `
  -Headers @{ "X-API-Key" = "<your-admin-api-key>" }
```

### Sample `GET /api/v1/tenders` Item Shape
```json
{
  "id": "tnd_8966517c70118d95",
  "source": "nhidcl",
  "portal_tender_id": "2026_NHIDC_926968_1",
  "title": "Consultancy Services for Authority’s Engineer for supervision of Construction of road ... Frontier Highway (NH-913) projects in the state of Arunachal Pradesh.",
  "organization": "National Highways & Infrastructure Development Corporation Ltd. (NHIDCL)",
  "state": "Arunachal Pradesh",
  "city": null,
  "location_display": "Arunachal Pradesh, India",
  "category": "road_construction",
  "subcategories": [
    { "slug": "highway-construction", "label": "Highway & Expressway Construction" },
    { "slug": "road-construction", "label": "New Road Construction" },
    { "slug": "consultancy-supervision", "label": "Authority's Engineer, DPR & Supervision" }
  ],
  "is_road_related": true,
  "status": "active",
  "estimated_value_inr": null,
  "estimated_value_display": "Refer Docs",
  "emd_inr": null,
  "emd_display": "Refer Docs",
  "closing_at": "2026-12-16T09:30:00Z",
  "closing_at_ist": "16-12-2026 15:00 IST",
  "days_left": 18,
  "updated_at_ist": "29-11-2026",
  "updated_today": true,
  "has_corrigendum": true,
  "document_count": 4,
  "source_url": "https://nhidcl.com/en/tender/..."
}
```

---

## MongoDB Collections

| Collection | Purpose | Key Indexes |
|---|---|---|
| `tenders` | Normalized tender records, PDFs, dates, change history, `text_for_ai`, `ai` fields | Unique `(source, source_key)`, `(is_road_related, status, closing_at)`, `(is_road_related, status, portal_updated_at)`, `state`, `subcategories`, text index |
| `raw_pages` | SHA-256 deduplicated raw HTML snapshots for offline re-parsing | `(source, url, fetched_at)`, `run_id` |
| `scrape_runs` | Per-run audit trail (counts, status, maintenance/CAPTCHA block reasons) | Unique `run_id`, `(source, started_at)` |

---

## Adding More Government Portals (PMGSY / NHAI / MoRTH)

`PMGSY` (`pmgsytenders.gov.in`), `NHAI` (`etenders.gov.in`), and `MoRTH` (`eprocure.gov.in`) are already registered in `src/pnc_bidding/scraper/registry.py` via `src/pnc_bidding/scraper/sources/gepnic/base.py`.

To enable a new portal:
1. Verify a public, non-CAPTCHA listing view on the portal (or obtain official feed access). Do **not** bypass CAPTCHAs or bot verification gates.
2. Save sample listing/detail HTML fixtures in `tests/fixtures/`.
3. Implement pure `selectolax.lexbor` parsers and unit tests matching `nhidcl/parser.py`.
4. Flip `enabled=True` on the portal's `SourceDescriptor`.

No changes are required in MongoDB repositories, `ScrapeOrchestrator`, or FastAPI endpoints.

---

## Future LangChain Integration Blueprint

The schema is designed so AI runs as an independent background worker reading from MongoDB:
1. **PDF Financial & Eligibility Extraction:** Download `documents` (`nit`, `rfp`, `corrigendum`), extract Estimated Cost, EMD, Document Fee, and eligibility criteria with LangChain, and write them back to `estimated_value_inr`, `emd_inr`, and `ai.summary`.
2. **Semantic Search (Atlas Vector Search):** Embed `text_for_ai` into `ai.embedding` (recording `ai.embedding_model`), create an Atlas Vector Search index on `tenders.ai.embedding`, and expose `POST /api/v1/ai/search`.
3. **Bid / No-Bid Scoring:** Compare a company capability profile against each tender's `text_for_ai` + extracted NIT/RFP eligibility criteria.

---

## Development, Linting & Tests

```powershell
# Format and lint
uv run ruff format src tests
uv run ruff check src tests

# Run full unit + FastAPI ASGI test suite (offline, no DB required)
uv run pytest
```
