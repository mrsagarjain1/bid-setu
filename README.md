# bid-setu | Road Construction Tenders: documents, brief, timeline and questions

An async Python 3.12 backend that collects active Indian government road-construction tenders, reads their PDF documents (with OCR for scans), and answers questions about them. It stores everything in MongoDB and serves a Tender247-style REST API through FastAPI for frontend UIs.

**Contents:** [Quick start](#quick-start) · [What it does](#what-it-does-today) · [How answers are kept honest](#how-the-answers-are-kept-honest) · [Architecture](#architecture) · [Folder structure](#folder-structure) · [Setup](#prerequisites-and-setup) · [Running](#running) · [API](#api-reference-apiv1) · [Data stored](#data-stored) · [Cost and speed](#cost-and-speed-measured) · [Verification status](#verification-status) · [Troubleshooting](#troubleshooting) · [Limits and next steps](#limits-to-know-about) · [Development](#development-linting-and-tests)

---

## Quick start

```powershell
cd <your bid-setu project folder>
uv sync                                   # 1. install
copy .env.example .env                    # 2. then fill in MONGODB_URI, ADMIN_API_KEY, AWS_BEARER_TOKEN_BEDROCK
uv run bid-setu-scrape --source nhidcl    # 3. collect tenders into MongoDB
uv run bid-setu-ingest --tender-id 2026_NHIDC_925785_1 --wait-index   # 4. read one tender and make its brief
uv run bid-setu-api --reload              # 5. start the API, then open http://127.0.0.1:8000/docs
```

Before step 3, check three things: your current IP address is on the Atlas **Network Access** list, Tesseract is installed (only needed for scanned pages), and `.env` has the Bedrock key (only needed for briefs and answers). Details are in [Setup](#prerequisites-and-setup).

---

## What it does today

- **Collects tenders** (NHIDCL live; PMGSY / NHAI / MoRTH adapters ready) with `asyncio`, `primp` and `selectolax`.
- **Reads the documents** of each tender: NIT, RFP, DCA, schedules and corrigenda. Drawings are listed but skipped. Scanned pages are read with Tesseract.
- **Writes a brief (AI Summary)** in three sizes: five lines for a card, one page for the detail view, and every section for the deep view.
- **Builds the corrigendum timeline**: the original dates, each corrigendum applied in order, conflicts between documents, and how many times and by how many days the bid due date moved.
- **Makes a deadline calendar** (`.ics`) that Google, Outlook and Apple Calendar can import. Each entry has a stable id and a version number that rises with every corrigendum, which calendar apps use to update an event instead of duplicating it when you import the file again (not tested in a real calendar app yet).
- **Answers questions** about one tender or many ("Ask the tender"). Every claim carries a quote that was found on a page of the document, with the document name and page number.
- **Fills the cards**: estimated cost, bid security (EMD) and RFP fee read from the documents are written onto the tender, and a card shows a "changed" badge when the dates or documents changed.

Collecting tenders keeps these guarantees from the first version:

- **Active-only queries:** `status=active` with `road_only=true` (the defaults) enforces `closing_at > now` at query time. Revised bid due dates from detail pages are merged while the original date and a `change_history` are kept.
- **Deterministic road classification:** separates road, highway, bridge, tunnel and consultancy tenders from non-road bids (for example office leases) and tags subcategory chips (`highway-construction`, `bridges-tunnels`, `widening-upgradation`, `resurfacing-repair`, `rural-road` and more).
- **Idempotent upserts and deduplicated snapshots:** a unique `(source, source_key)` index prevents duplicates and gives URL-safe ids (`tnd_<16hex>`). `raw_pages` stores HTML only when its SHA-256 changes.
- **Strict TLS and polite scraping:** `certifi` plus the Windows certificate store, so Indian government portals verify with `verify=True`. Maintenance pages and CAPTCHA gates are detected and the run stops safely without bypassing them.

---

## How the answers are kept honest

A language model reads long documents and can misread or invent. bid-setu does not show a fact until code has checked it.

1. **Every fact has a source**: the document, the PDF page and the exact words. The model must return them with the fact.
2. **The quote is looked up in the stored text of that page.** If the quote is on a neighbouring page, the page is corrected. If it cannot be found, the fact is dropped from the brief and from answers.
3. **The number or date must be inside its quote.** An amount of ₹35,67,51,000 is accepted only when those digits (or the same value in thousands, lakh or crore) appear in the quoted words. A date and a clock time are checked the same way. A corrigendum that changes a date is checked twice: the new date against its own quote, and the old date against a quote of its own (corrigenda often set the old and the new value in two table columns, far apart in the page text, so one quote cannot hold both). An old date that no quote shows is left out, and the change keeps its checked new date. A quote that joins lines which are not next to each other on the page is still rejected.
4. **The timeline is computed by code, not by the model.** The model only reads dates out of each document. Applying corrigenda in order, counting extensions, and spotting a corrigendum that quotes a different "current" date than the earlier documents are plain, repeatable code. Numbered corrigenda are applied by their number, so a letter whose issue date could not be read does not bring back an old date. A letter with no number is placed by its issue date; one with neither goes last, and any date mismatch it causes is flagged as a conflict.
5. **The brief text is written by code from verified facts.** No unchecked model prose reaches the five-line or one-page brief.
6. **Figures that contradict each other are not trusted.** If the bid security is a tiny or impossible share of the stated cost (outside 0.05% to 10%), the cost is marked unconfirmed and is not shown or written onto the card.
7. **Answers get a soft check too.** Numbers, dates and clock times in a claim are compared with its quotes, and a mismatch is flagged "check this figure or date against the quote". Ids such as `NH-244` or `2026_NHIDC_925785_1` are names, not figures, so their digits are not compared.
8. **Dates the documents do not state** (GeM bids keep them on the portal) are taken from the portal page, by day only, and the brief says so.
9. **A "check the portal" note** is added to the five-line brief whenever the documents disagree with each other or with the portal.

**What a quote check cannot do.** It proves the words are in the document, not that the model understood what a figure is for. One real case: a consultancy RFP printed the cost of the road works being supervised (₹4,989 crore) in a table, and the model reported it as the tender's cost. That fact passed the quote check; the share check above and a prompt rule now catch it. For any figure you rely on, open the quote and the page it points to.

**Warnings shown with a brief** (`watch_outs`, each with a `severity` of `warning` or `info`):

| Code | Meaning |
|---|---|
| `date_conflict` | A corrigendum quotes a different "current" date than the earlier documents |
| `portal_date_differs` | The portal's bid due day differs from the documents and corrigenda |
| `no_bid_due` | No bid due date could be confirmed |
| `bid_due_extended` | The bid due date moved (how many times, how many days) |
| `date_derived` | A date worked out from a rule such as "on the bid opening date" |
| `date_from_portal` | A date the documents do not state, taken from the portal page by day |
| `corrigenda_not_read` / `corrigendum_unreadable` | The corrigenda could not be read, so dates may be out of date |
| `pages_unread` | Scanned pages that were not read (OCR off, missing or over the page limit) |
| `document_cut` | Only the first pages of a very large document were used for the brief |
| `facts_left_out` | How many facts failed the quote check and were left out |
| `from_ocr` | Some facts come from OCR text, so check exact figures in the original |

Read the portal for the latest date before you rely on any date. Every calendar entry says so.

---

## Architecture

```mermaid
flowchart LR
    Portals["Govt portals\n(NHIDCL live)"]
    Scrape["Scraper\n(primp + parsers)"]
    DB[("MongoDB Atlas\ntenders, documents, pages,\nchunks, briefs, runs")]
    Ingest["Ingest (asyncio)\ndownload, read, OCR,\nclean, chunk"]
    Files[("data/documents\nPDF files")]
    Atlas["Atlas auto-embedding\nvector index (voyage-4)"]
    Brief["Brief service\n2 model calls + checks"]
    Ask["Ask service\nhybrid search + checks"]
    LLM["Kimi K3.1\non Amazon Bedrock"]
    API["FastAPI /api/v1"]

    Portals --> Scrape --> DB
    DB --> Ingest --> Files
    Ingest --> DB
    DB --> Atlas
    Ingest --> Brief --> LLM
    Brief --> DB
    API --> Ask --> LLM
    Ask --> DB
    Ask --> Atlas
    DB --> API
```

- **Hybrid search:** a meaning search (Atlas Vector Search, which makes the embeddings itself) and a keyword search (MongoDB text index) run together. The meaning search leads. The keyword search keeps 3 reserved places out of the 12 passages a question gets, so an exact term the meaning search misses can still reach the model. Plain rank fusion was tried first and scored below the meaning search alone on the real gold tender, so it was dropped (numbers in [Cost and speed](#cost-and-speed-measured)). If the vector index is not ready, keyword search alone still works.
- **Notice and corrigenda always included:** for a question about up to 5 tenders, the first 2 passages of each notice (NIT) and the latest 8 corrigenda of each tender (1 passage each) are added to the search results, up to 16 passages in all. The cost, the bid security and the dates sit in a short table in the NIT, and a corrigendum changes what the RFP says, and search can miss both. A question across many tenders does not get these extra passages.
- **asyncio throughout:** downloads, OCR processes, database calls and model calls are all async. PDF parsing runs on one worker thread (PyMuPDF is not thread-safe). A run reads several tenders at once and each tender's documents at once, limited by settings. If the event loop cannot start processes (uvicorn `--reload` on Windows), OCR falls back to a thread.
- **Model:** Kimi K3.1 on Amazon Bedrock through the OpenAI-compatible Chat Completions endpoint (the OpenAI Python SDK). It is called for the brief (two calls that run together: facts from the NIT and RFP, and date changes from the corrigenda) and for each question.
- **Politeness:** one shared download client spaces its requests by `SCRAPER_REQUEST_DELAY_SECONDS` even when several downloads run at once, and stops the whole run if a portal shows a CAPTCHA or maintenance page.

---

## Folder Structure

```text
bid-setu/
├── .env.example                       # Environment variable template (safe to commit)
├── .gitignore                         # .env and data/ are ignored
├── pyproject.toml                     # uv dependencies, CLI scripts, ruff and pytest config
├── uv.lock
├── README.md
├── src/bid_setu/
│   ├── app.py                         # FastAPI app factory, lifespan, CORS, error handlers
│   ├── main.py                        # ASGI entrypoint (`bid_setu.main:app`)
│   ├── bootstrap.py                   # builds repositories and services (API and CLI share it)
│   ├── cli.py                         # bid-setu-api, bid-setu-scrape, bid-setu-ingest
│   ├── core/
│   │   ├── config.py                  # Pydantic BaseSettings (`SecretStr` for secrets)
│   │   ├── exceptions.py              # Error hierarchy with stable codes and HTTP statuses
│   │   └── logging.py                 # Structured logging setup
│   ├── domain/
│   │   ├── models.py                  # Tender, TenderDocument, RawPage, ScrapeRun
│   │   ├── documents.py               # document records, pages, chunks, ingest runs, kind inference
│   │   ├── brief.py                   # facts, timeline, corrigenda, brief models
│   │   ├── formatting.py              # Indian rupee grouping, IST dates
│   │   └── classifier.py              # Road subcategory classifier & `build_text_for_ai()`
│   ├── db/
│   │   ├── client.py                  # PyMongo native `AsyncMongoClient` (`tz_aware=True`)
│   │   ├── indexes.py                 # Index setup, incl. the Atlas vector index and its readiness check
│   │   └── repositories/
│   │       ├── tenders.py             # Upserts that keep briefs and amounts, search, facets, stats, expiry
│   │       ├── documents.py           # document records and page text
│   │       ├── chunks.py              # chunk storage, keyword and vector search legs
│   │       ├── briefs.py              # stored briefs and ingest run records
│   │       ├── raw_pages.py           # Deduplicated HTML snapshot archive
│   │       └── runs.py                # Scrape audit trail
│   ├── scraper/
│   │   ├── http.py                    # `primp` async client, CA bundle, retries, block detection, PDF download
│   │   ├── base.py                    # `BaseScraper` ABC & `SourceDescriptor`
│   │   ├── registry.py                # Portal source registry
│   │   ├── runner.py                  # `ScrapeOrchestrator` (concurrent across sources)
│   │   └── sources/
│   │       ├── nhidcl/                # NHIDCL Drupal listing/detail parser & scraper (active)
│   │       └── gepnic/                # Shared GePNIC base for PMGSY, NHAI, MoRTH (plug-in ready)
│   ├── ingest/
│   │   ├── pdf.py                     # PyMuPDF reader, scanned-page test, page images
│   │   ├── ocr.py                     # Tesseract through an asyncio subprocess
│   │   ├── cleaning.py                # removes font noise, running headers and footers
│   │   ├── chunker.py                 # 500-word page-aware chunks with clause headings
│   │   └── service.py                 # the ingest pipeline and run bookkeeping
│   ├── llm/
│   │   ├── client.py                  # Bedrock client: JSON replies, retry, error mapping
│   │   └── prompts.py                 # versioned prompts
│   ├── brief/
│   │   ├── verify.py                  # quote, amount, date and time checks
│   │   ├── facts.py, schemas.py       # model output to checked facts
│   │   ├── timeline.py                # corrigenda applied in order, conflicts, extensions
│   │   ├── render.py                  # five-line and one-page brief, search text
│   │   ├── watchouts.py               # warnings, portal-only timeline
│   │   ├── calendar.py                # .ics file
│   │   └── service.py                 # makes and stores a brief, writes amounts back
│   ├── rag/
│   │   ├── retrieval.py               # hybrid search, the meaning-led merge
│   │   └── ask.py                     # question answering with verified citations
│   ├── services/
│   │   ├── tender_service.py          # Read/query orchestration
│   │   ├── scrape_service.py          # Per-source `asyncio.Lock` & admin scrape triggers
│   │   └── insights_service.py        # stored brief, timeline, calendar and document views
│   └── api/
│       ├── deps.py                    # FastAPI DI & constant-time `X-API-Key` check
│       ├── schemas/                   # common, tenders (cards, details, stats) and ai (brief, ask, ingest)
│       └── v1/
│           ├── router.py              # Mounts all routers under `/api/v1`
│           ├── health.py              # `GET /api/v1/health`
│           ├── tenders.py             # list and detail
│           ├── metadata.py            # `/filters`, `/categories`, `/stats`, `/sources`
│           ├── ai.py                  # brief, timeline, calendar, documents, ask, search
│           └── admin.py               # scrape triggers, run logs, expiry, document ingest
└── tests/
    ├── conftest.py                    # In-memory repository fakes & ASGI AsyncClient fixture
    ├── fakes.py                       # shared fakes: repositories, scripted model, download and OCR
    ├── gold.py, gold_docs.py          # the real gold tender's dates, page text and model replies
    ├── fixtures/                      # Real NHIDCL HTML snapshots for offline tests
    ├── unit/                          # parsers, verification, timeline, calendar, ingest, brief, ask, CLI
    └── api/                           # end-to-end API tests (v1 list/detail and the AI endpoints)
```

---

## Prerequisites and Setup

- **Python 3.12+** (managed by `uv`) and [`uv`](https://docs.astral.sh/uv/).
- **MongoDB Atlas** with Vector Search and Automated Embedding (the M0 free tier is enough to start). A local MongoDB should work for everything except the meaning search, which then falls back to keyword search (not tested here).
- **Atlas Network Access:** Atlas only accepts connections from IP addresses on its Network Access list. Add your current IP (Security, Network Access). Home and mobile IPs change, so add it again when the connection starts failing.
- **Tesseract OCR** for scanned pages. On Windows, install it to `C:\Program Files\Tesseract-OCR` (found automatically) or set `TESSERACT_CMD`. English (`eng`) is used. Without Tesseract, scanned pages are listed as unread and everything else still works.
- **A Bedrock API key** for Kimi K3.1 (Bedrock console, API keys, long-term key). Without it, documents are still read and searchable, but briefs and answers are switched off with a clear message.

### 1. Install
```powershell
cd <your bid-setu project folder>
uv sync
```
If you rename the project folder, run `uv sync` again: the virtual environment stores absolute paths.

### 2. Configure `.env`
Copy `.env.example` to `.env` and fill in your credentials. All variables are optional except `MONGODB_URI`.

| Variable | Default | Description |
|---|---|---|
| `MONGODB_URI` | required | MongoDB Atlas or local connection string |
| `MONGODB_DB` | `pnc` | Database name (not changed by the rename to bid-setu) |
| `ADMIN_API_KEY` | none | `X-API-Key` for admin, ask, search and make-brief endpoints. Without it those endpoints answer 401 |
| `APP_ENV` | `development` | `development`, `staging`, `production` or `test` |
| `LOG_LEVEL` | `INFO` | Logging verbosity |
| `API_HOST` / `API_PORT` | `127.0.0.1` / `8000` | Uvicorn bind address |
| `CORS_ORIGINS` | `http://localhost:3000,...` | Comma-separated allowed frontend origins |
| `AWS_BEARER_TOKEN_BEDROCK` | none | Bedrock API key (the name AWS SDKs read) |
| `AWS_REGION` | `us-east-1` | Region of the Bedrock endpoint |
| `BEDROCK_MODEL_ID` | `global.moonshotai.kimi-k3.1` | Model or inference profile id |
| `LLM_REASONING_EFFORT` | `low` | Effort for answers (`none`, `low`, `medium`, `high`, `xhigh`, `max`) |
| `LLM_EXTRACTION_REASONING_EFFORT` | `medium` | Effort for reading documents into a brief |
| `LLM_TIMEOUT_SECONDS` / `LLM_MAX_RETRIES` | `300` / `3` | Per-call timeout and automatic retries (rate limits, network) |
| `LLM_MAX_CONCURRENCY` | `4` | Model calls at the same time |
| `DATA_DIR` | `data` | Where downloaded PDFs are kept: `data/documents/<tender id>/<document id>.pdf`. A relative path is relative to the folder you run the command from |
| `INGEST_DOWNLOAD_CONCURRENCY` | `2` | Downloads at the same time |
| `INGEST_TENDER_CONCURRENCY` | `2` | Tenders read at the same time |
| `INGEST_MAX_DOCUMENT_MB` | `80` | Largest PDF that is downloaded |
| `INGEST_DOCUMENT_TIMEOUT_SECONDS` | `240` | Time allowed to download one PDF |
| `OCR_ENABLED` | `true` | Turn OCR off to skip scanned pages |
| `OCR_MAX_PAGES_PER_DOCUMENT` | `60` | Pages beyond this stay unread and are flagged |
| `OCR_CONCURRENCY` | `2` | Pages read by OCR at the same time |
| `OCR_DPI` / `OCR_TIMEOUT_SECONDS` | `300` / `120` | Page image resolution and time allowed per page |
| `TESSERACT_CMD` | auto | Path of `tesseract.exe` |
| `CHUNK_MAX_WORDS` / `CHUNK_OVERLAP_WORDS` | `500` / `100` | Chunk size and overlap |
| `RETRIEVAL_TOP_K` | `12` | Passages search finds for a question (the notice and corrigenda of a small scope are added on top) |
| `RETRIEVAL_KEYWORD_SLOTS` | `3` | How many of those places are kept for keyword hits (0 to 10) |
| `RETRIEVAL_NUM_CANDIDATES` | `150` | Candidates the vector search considers |
| `RETRIEVAL_MAX_SCOPE_TENDERS` | `200` | Most tenders one question may cover |
| `ASK_MAX_QUESTION_CHARS` | `1000` | Longest question accepted |
| `BRIEF_MAX_INPUT_TOKENS` | `220000` | Budget for the NIT and RFP text of one brief |
| `BRIEF_MAX_CORRIGENDUM_PAGES` | `6` | First pages of each corrigendum read for the brief |
| `SCRAPER_REQUEST_DELAY_SECONDS` | `1.5` | Minimum polite delay between requests per portal |
| `SCRAPER_TIMEOUT_SECONDS` | `25.0` | HTTP timeout for portal pages |
| `SCRAPER_MAX_PAGES_PER_SOURCE` | `20` | Pagination safety cap per run |
| `SCRAPER_FETCH_DETAILS` | `true` | Fetch individual tender detail pages for PDFs and revised dates |
| `SCRAPER_CA_CERT_FILE` | auto | Optional custom PEM CA bundle |

> **Security:** Never commit `.env`. Set a strong random `ADMIN_API_KEY` and rotate the MongoDB password and the Bedrock key if either was ever pasted anywhere. Ask, search, make-brief and ingest spend money, so call them from your own backend and keep the key out of browser code.

---

## Running

### Collect tenders and read their documents
```powershell
# 1. Collect NHIDCL tenders (listing and detail pages)
uv run bid-setu-scrape --source nhidcl

# 2. Read documents and make briefs for named tenders (ids or portal ids such as 2026_NHIDC_925785_1)
uv run bid-setu-ingest --tender-id 2026_NHIDC_925785_1 --wait-index

# 3. Or read the 10 active tenders that close soonest
uv run bid-setu-ingest --limit 10

# Read every active tender
uv run bid-setu-ingest --all

# Read documents only, no model cost
uv run bid-setu-ingest --limit 10 --no-brief

# Download, read and summarise again from scratch
uv run bid-setu-ingest --tender-id 2026_NHIDC_925785_1 --force

# Scrape, then read the 25 tenders closing soonest, in one command
uv run bid-setu-scrape --source nhidcl --ingest
uv run bid-setu-scrape --source nhidcl --ingest --ingest-limit 50 --no-brief
```

- **First run:** ingest creates the Atlas vector index. Atlas needs a minute or two before it can answer queries; `--wait-index` waits for it (up to 5 minutes).
- **Re-runs are cheap:** a run reads only what is new or changed. Documents already read are skipped, a document that failed is tried again on later runs (up to 4 attempts, then only with `--force`), and a brief is made again only when a document changed (a new corrigendum, for example) or the prompts, model or reading limits changed.
- **Options for `bid-setu-ingest`:** `--tender-id` (repeat for several), `--limit N`, `--all`, `--status active|all`, `--force`, `--no-brief`, `--wait-index`. You must give `--tender-id`, `--limit` or `--all`, so a first run cannot spend on hundreds of tenders by accident.
- **Exit codes:** `0` finished cleanly, `1` finished with failures or warnings (see the printed run summary), `2` bad arguments or an unknown tender, `3` the database cannot be reached.

To run on a schedule on Windows, create a Task Scheduler job in the project folder, for example every 6 hours: `uv run bid-setu-scrape --source all --ingest --ingest-limit 25`.

### Start the API
```powershell
# Development mode with auto-reload
uv run bid-setu-api --reload

# Production / custom host & port
uv run bid-setu-api --host 0.0.0.0 --port 8000
```
Interactive documentation: `http://127.0.0.1:8000/docs` (Swagger) and `/redoc`. The server starts even when the database is unreachable: `/api/v1/health` then answers 503 and data endpoints answer 503 `database_unavailable`.

### Web UI
A Next.js interface lives next to this project, in the `ui-bid-setu` folder (its own README has the steps). It calls this API through its own server, which adds `ADMIN_API_KEY` for the calls that need it. The key therefore never reaches the browser, and CORS does not come into play. It opens a document's PDF and the text of a page through `/tenders/{id}/documents/{doc_id}/file` and `/pages/{page_no}`.

---

## API Reference (`/api/v1`)

Anything that spends model tokens or embedding queries needs the `X-API-Key` header. Reading a stored brief, timeline, calendar or document list is public. A tender can be addressed by its id (`tnd_...`) or by its portal tender id (`2026_NHIDC_925785_1`).

| Method | Endpoint | Auth | Purpose |
|---|---|---|---|
| `GET` | `/health` | Public | Liveness and MongoDB ping (`200` or `503`) |
| `GET` | `/tenders` | Public | Paginated, filterable cards (value, EMD, `changed` badge, five-line summary) |
| `GET` | `/tenders/{id}` | Public | Full details, documents, history |
| `GET` | `/filters`, `/categories`, `/stats`, `/sources` | Public | UI facets, chips, KPIs, portal status |
| `GET` | `/tenders/{id}/documents` | Public | Each document and how far reading it has got (pages, OCR pages, unread pages, errors), and `file_available` when its PDF is stored on the server |
| `GET` | `/tenders/{id}/documents/{doc_id}/file` | Public | The stored PDF, shown inline, with byte ranges so a viewer can load one page at a time. `404` when the PDF is not stored (drawings, failed downloads) |
| `GET` | `/tenders/{id}/documents/{doc_id}/pages/{page_no}` | Public | The text read from one page (page numbers start at 1, as in a PDF viewer), with `from_ocr` and `unread` flags |
| `GET` | `/tenders/{id}/brief?size=five_line\|one_page\|full` | Public | The brief (default `one_page`). Only verified facts are returned unless `include_unverified=true` |
| `POST` | `/tenders/{id}/brief` | Key | Make or refresh the brief. Body `{"force": true}` makes it again even if nothing changed. Takes about a minute |
| `GET` | `/tenders/{id}/timeline` | Public | Dates with every corrigendum applied; from the portal page alone until a brief exists |
| `GET` | `/tenders/{id}/calendar.ics` | Public | Deadline calendar file (`404` when the tender has no dates at all) |
| `POST` | `/tenders/{id}/ask` | Key | Ask about one tender: `{"question": "..."}` |
| `POST` | `/ask` | Key | Ask across tenders: `{"question": "...", "tender_ids": [...]}` (empty means all) |
| `POST` | `/search` | Key | Passages that match a query (keyword and meaning search, no language model): `{"query": "...", "tender_ids": [...], "top_k": 10}` |
| `POST` | `/admin/ingest` | Key | Start reading documents in the background (`202`). Body: `tender_ids`, `limit` (default 10, max 200), `force`, `make_briefs`. Only one run at a time (`409` otherwise) |
| `GET` | `/admin/ingest/runs`, `/admin/ingest/runs/{run_id}` | Key | List and follow ingest runs |
| `POST` | `/admin/scrape/{source}` (`nhidcl`, `pmgsy`, `nhai`, `morth`) and `/admin/scrape/all` | Key | Trigger a scrape for one portal or all enabled portals |
| `GET` / `POST` | `/admin/runs` / `/admin/expire-stale` | Key | Audit log of scrape runs; flip past-due active tenders to expired |

### Query parameters on `GET /api/v1/tenders`
- `status`: `active` (default) | `expired` | `all`
- `road_only`: `true` (default) | `false`
- `q`: keyword search across title, tender ID, organization, state, city, matched keywords **and the text of the brief**
- `state`, `city`, `source` (`nhidcl` | `pmgsy` | `nhai` | `morth`), `subcategory`, `organization`
- `has_corrigendum`: `true` | `false`
- `value_min`, `value_max`: estimated bid value bounds in INR
- `closing_from`, `closing_to`: ISO 8601 date bounds
- `sort`: `latest_updated` (default) | `closing_soon` | `closing_latest` | `value_desc` | `value_asc`
- `page` (default `1`), `page_size` (default `50`, max `100`)

A value filter hides tenders that have no stated value. A tender gets one once its documents are read, so run ingest over the active tenders before you give users a size filter.

### Example requests (PowerShell)
```powershell
$key = @{ "X-API-Key" = "<your-admin-api-key>" }

# List active road tenders sorted by soonest closing date
Invoke-RestMethod "http://127.0.0.1:8000/api/v1/tenders?sort=closing_soon&page_size=20"

# Tenders whose brief mentions tunnels, worth at least Rs 100 crore
Invoke-RestMethod "http://127.0.0.1:8000/api/v1/tenders?q=tunnel&value_min=1000000000"

# Briefs in three sizes, the timeline, and the calendar file
Invoke-RestMethod "http://127.0.0.1:8000/api/v1/tenders/2026_NHIDC_925785_1/brief?size=five_line"
Invoke-RestMethod "http://127.0.0.1:8000/api/v1/tenders/2026_NHIDC_925785_1/timeline"
Invoke-WebRequest "http://127.0.0.1:8000/api/v1/tenders/2026_NHIDC_925785_1/calendar.ics" -OutFile deadlines.ics

# Ask a question (needs the key)
Invoke-RestMethod -Method Post -Headers $key -ContentType "application/json" `
  -Uri "http://127.0.0.1:8000/api/v1/tenders/2026_NHIDC_925785_1/ask" `
  -Body '{"question": "What is the bid security and when is it due?"}'

# Read documents in the background, then follow the run
$run = Invoke-RestMethod -Method Post -Headers $key -ContentType "application/json" `
  -Uri "http://127.0.0.1:8000/api/v1/admin/ingest" -Body '{"limit": 5}'
Invoke-RestMethod -Headers $key "http://127.0.0.1:8000/api/v1/admin/ingest/runs/$($run.run_id)"
```

### Sample `GET /api/v1/tenders` item
```json
{
  "id": "tnd_8966517c70118d95",
  "source": "nhidcl",
  "portal_tender_id": "2026_NHIDC_926968_1",
  "title": "Consultancy Services for Authority’s Engineer for supervision of Construction of road ... Frontier Highway (NH-913) projects in the state of Arunachal Pradesh.",
  "organization": "National Highways & Infrastructure Development Corporation Ltd. (NHIDCL)",
  "state": "Arunachal Pradesh",
  "location_display": "Arunachal Pradesh, India",
  "subcategories": [{ "slug": "highway-construction", "label": "Highway & Expressway Construction" }],
  "status": "active",
  "estimated_value_inr": null,
  "estimated_value_display": "Refer Docs",
  "emd_inr": 1000000.0,
  "emd_display": "₹ 10.00 Lakh",
  "amounts_from_documents": true,
  "closing_at": "2026-12-16T09:30:00Z",
  "closing_at_ist": "16-12-2026 15:00 IST",
  "days_left": 18,
  "has_corrigendum": true,
  "changed": true,
  "change_note": "Bid due date extended 2 times (41 days in all)",
  "document_count": 4,
  "source_url": "https://nhidcl.com/en/tender/...",
  "ai_summary": "Authority’s Engineer for Frontier Highway NH-913 ...\nBid security ₹10 lakh | RFP fee ₹5,000\n...",
  "brief_ready": true
}
```
The new card fields are `amounts_from_documents`, `changed`, `change_note`, `ai_summary` (the five-line brief) and `brief_ready`. For an "Open on the official site" button use `source_url`. The `estimated_value_inr` above is empty because the documents state no consultancy fee estimate, and bid-setu leaves a figure empty rather than guess.

### Brief response
`GET /tenders/{id}/brief` returns `status` (`ready`, `stale` when a document changed after the brief was made, or `not_ready` with a `message`), plus more fields as `size` grows. Fields that do not belong to the chosen size are left out.

| `size` | Fields |
|---|---|
| `five_line` | `five_line`, `generated_at`, `model`, `facts_total`, `facts_verified` |
| `one_page` | the above plus `one_page_markdown`, `watch_outs`, `timeline` |
| `full` | the above plus `full_markdown` (one page and the corrigenda section; a corrigendum change whose quote was not found on its page is named in a **Check** line and not shown), `facts` (cost, bid security, fee, periods, key dates, eligibility, terms, forms, notable items), `corrigenda` and `documents` |

Each fact has a `source` with `doc_label`, `page`, `quote`, `url`, `verified`, `verification` and `from_ocr`.

### Answer response (`POST .../ask`)
```json
{
  "found": true,
  "answer_markdown": "- The bid security is Rs. 35,67,51,000. [1]",
  "claims": [{ "text": "The bid security is Rs. 35,67,51,000.", "citations": [1], "needs_check": false, "check_notes": [] }],
  "citations": [{ "n": 1, "tender_id": "tnd_...", "doc_label": "RFP", "page": 50, "quote": "Bid Security (ref 1.2.4) Rs. 35,67,51,000", "url": "https://nhidcl.com/...", "verification": "ok" }],
  "not_found_note": null,
  "dropped_claims": 0,
  "vector_search_used": true,
  "passages": [ "...the passages the model was given, with `cited` set on the ones it used..." ],
  "usage": { "calls": 1, "prompt_tokens": 9000, "completion_tokens": 700, "reasoning_tokens": 300 }
}
```
- **Nothing can be confirmed:** `found` is `false`, `answer_markdown` says why, and nothing unverified is shown.
- **Only part of the question is answered:** `found` is `true`, the supported claims are shown, and `answer_markdown` ends with `_Not found in the documents: ..._`. The same text is in `not_found_note`. "What is the bid security and the toll rate for light vehicles?" gets the bid security and a note that the toll rate is not in the passages. When one tender in scope states no figure, the note says so (the GeM bid in the sample data leaves its EMD fields blank).
- **One tender in scope:** claims do not repeat the tender's name. When several tenders are in scope, each claim starts with the tender's name.
- **A question across all tenders only covers tenders whose documents were read.** Run `bid-setu-ingest` for the tenders you want covered.
- `verification` is `ok`, `ok_page_corrected` (the quote was on a neighbouring page) or `ok_fuzzy` (matched with a small OCR difference).

### Errors
Errors from the application use one shape: `{"error": {"code": "...", "message": "...", "details": {}}}`. Malformed request bodies use FastAPI's standard `422` format.

| Status | `code` | When |
|---|---|---|
| 401 | `unauthorized` | Missing or wrong `X-API-Key`, or `ADMIN_API_KEY` is not set on the server |
| 404 | `not_found` | Unknown tender or run, or a calendar with no dates |
| 409 | `conflict` | A scrape for that source, an ingest run, or a brief for that tender is already running |
| 422 | `validation_error` | A question is empty or too long, or the tender's documents are not read yet |
| 502 | `llm_error` | The model call failed or kept returning unusable output (a failed portal download is recorded on the document and the ingest run instead) |
| 503 | `llm_not_configured` | No Bedrock key is set |
| 503 | `database_unavailable` / `service_unavailable` / `scraper_blocked` | The database, search or a portal is not available |

---

## Data Stored

| Collection | Purpose | Key indexes |
|---|---|---|
| `tenders` | Tender records with `ai` brief fields and amounts read from the documents (`amounts_source: "brief"`) | Unique `(source, source_key)`, `(is_road_related, status, closing_at)`, `(is_road_related, status, portal_updated_at)`, `state`, `subcategories`, text index |
| `tender_documents` | One record per listed file: kind, status, pages, OCR and unread pages, file hash, attempts, error | `(tender_id, order_index)`, `status` |
| `tender_pages` | Cleaned text of every page, used to check quotes | Unique `(doc_id, page_no)`, `tender_id` |
| `tender_chunks` | Passages that are embedded and keyword searched | Atlas vector index `tender_chunks_vector` (`voyage-4`, filters `tender_id`, `doc_kind`); text index `idx_chunk_text` |
| `tender_briefs` | The stored brief of each tender | `generated_at` |
| `ingest_runs` | Audit trail of document ingest runs | Unique `run_id`, `started_at` |
| `raw_pages`, `scrape_runs` | Scraper snapshots and audit trail | `(source, url, fetched_at)`, `run_id` |

- **PDF files** are kept in `data/documents/<tender id>/<document id>.pdf` (ignored by git). A document is downloaded once and read again from disk when the reading rules change.
- **A scrape that updates a tender keeps its brief and its amounts.** A value the portal itself provides is never overwritten by a brief, and a stored amount is not recorded as a change in `change_history`.
- **A document taken off the portal** loses its pages, chunks and file at the next ingest. An empty listing (a failed detail fetch) never removes anything.
- **Document `status`** is `pending`, `chunked` (read and stored), `failed` (see `error` and `attempts`) or `skipped` (drawings). The portal sometimes lists a DCA, schedules or drawings file as "RFP"; the kind is corrected from the file name.

---

## Cost and Speed (measured)

Measured on nine real NHIDCL tenders on 29 Nov 2026 (works, BOT, consultancy, a GeM bid and a lease notice). Costs are worked out from token counts at Bedrock's global rate for Kimi K3.1 ($4 per million input, $20 per million output tokens, thinking tokens count as output). They are not taken from an AWS bill.

| | Result |
|---|---|
| Reading and briefing one tender | 35 to 147 seconds each; works tenders took 76 to 147 s, the 10-page lease notice 35 s |
| The gold tender on a real Atlas cluster | 125 seconds from the start of the run to a finished brief (8 documents, 445 chunks, 23 OCR pages; the two model calls took 10 s and 85 s). The very first run also waited about 78 s for the vector index. The model used 63,764 tokens in and 27,932 out, about $0.81 |
| Documents and chunks | 48 documents (46 read, 2 drawings files skipped) and about 3,700 chunks in total |
| OCR | about 0.5 to 1.5 seconds per page, two pages at a time. A 211-page scanned corrigendum was read to the 60-page limit and its other 110 pages were flagged unread |
| Brief cost | about $0.8 on average, from $0.24 (the 10-page notice) to $1.27 (the dearest tender; its first model reply was cut off and had to be repeated, which is why the output limit was raised) |
| Brief with `LLM_EXTRACTION_REASONING_EFFORT=low` | about $0.55 and faster (57 s against 89 s), but 90 of 92 facts passed the quote check against 93 of 93 at `medium`, in the one comparison made |
| Facts that passed the quote check | 692 of 696 in the nine first runs. The 4 that failed were left out and listed in the brief's warnings |
| A question | 3 to 7 seconds and about 5 cents (ten questions used about 90,000 input and 7,000 output tokens) |
| Embedding a tender | A works tender is about 190,000 to 315,000 tokens, about 25% more with chunk overlap. At the `voyage-4` price MongoDB published in Nov 2026 ($0.06 per million tokens) that is 2 to 3 cents, and the first 200 million tokens per organization are free. Check your Atlas billing for the real figure |

---

## Verification Status

As of 29 Nov 2026.

**Tested against real data, without a database (in-memory storage)**
- Fetching and parsing NHIDCL listing and detail pages, and downloading the PDFs from nhidcl.com with the project's own client (streaming to disk, size limit, web-page and 404 detection, parallel downloads spaced by the politeness delay).
- Reading nine real tenders: PDF text, OCR of scanned pages, cleaning, chunking.
- Briefs made by Kimi K3.1 for all nine, checked by hand against the gold tender (`2026_NHIDC_925785_1`): costs, security, fee, periods, the whole date chain (25 Oct to 10 Dec, three extensions, 46 days), the three conflicting dates in corrigendum 2, eligibility and joint-venture shares.

**Tested against a real Atlas cluster (MongoDB 8.0, database `pnc`, 29 Nov 2026)**
- The scrape-to-database path, including the update path that keeps the brief, the amounts, the change history and the documents (checked by forcing a changed content hash on one tender).
- Creating the `tender_chunks_vector` index with its `doc_kind` filter. It became queryable about 78 seconds after creation (`--wait-index`).
- Reading four tenders into Atlas: the gold tender (8 documents, 445 chunks, 23 OCR pages), a consultancy RFP (323 chunks), a GeM bid (80) and a lease notice (6). Every stored chunk is reachable through the meaning search (445, 323, 80 and 6 found). Five more tenders are in the database with their documents not read.
- The gold brief on Atlas: 103 of 103 facts passed the quote check, and the cost (₹3,567.51 crore), bid security (₹35.68 crore) and RFP fee (₹4.25 lakh) were written onto the tender.
- The API on a real port: tender cards, `q=` search inside briefs, `value_min`, the document list, the brief in three sizes, the timeline, the calendar file, `401` without a key, `404` for an unknown tender, search, and questions about one tender and about all of them. A second ingest run found every document unchanged and made no new brief.
- Questions across several tenders found the right tender (lease notice, records bid, consultancy bid security of ₹10,00,000). A question the documents cannot answer ("Who is the Prime Minister of India?") was refused, and a scoped search stayed inside its tender.
- **Search quality, measured.** 54 questions were made from the gold tender's verified facts, and each was scored on whether the passage holding the answer came back in the top results:

  | Search | Answer passage in top 10 | In top 12 |
  |---|---|---|
  | Keyword only | 57% | 61% |
  | Meaning only | 81% | 83% |
  | Both merged by plain rank fusion (the first design) | 78% | 80% |
  | Meaning-led merge with 3 keyword places (current, 12 passages) | n/a | 83% |

  The merge change is small: it matches the best result (83% in the top 12) where plain rank fusion gave 80%, and it keeps the keyword places for exact terms. The questions that still missed were mostly short-table facts such as the bid security, the EMD and the maintenance period. That is why the notice and the corrigenda are always added for a small scope: the passage with the answer to "What is the bid security amount?" was not in the top 10 of any search mode before that change, and the question now answers ₹35,67,51,000 with a citation to the NIT. This is one tender and 54 questions, so treat the percentages as a guide, not a guarantee.

**Not tested live**
- Portals other than NHIDCL (the GePNIC adapters are switched off).
- Importing the calendar file into Google, Outlook and Apple Calendar.
- A stored brief is not rewritten when the code that renders it changes. The gold brief was made before the five-line Eligibility line was improved, so it keeps the old wording until you run `bid-setu-ingest --tender-id 2026_NHIDC_925785_1 --force` (about $0.8).

---

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| `Cannot reach MongoDB ...` (exit code 3), or `SSL handshake failed ... TLSV1_ALERT_INTERNAL_ERROR` | Your IP is not on the Atlas **Network Access** list, or the free cluster is paused. Add your current IP, resume the cluster, and check `MONGODB_URI` |
| The CLI connects to `localhost:27017` | A `MONGODB_URI` variable is set in your shell and overrides `.env` (a test session can leave one). Run `Remove-Item Env:MONGODB_URI` |
| `503 llm_not_configured`, or "The language model is not configured" | Set `AWS_BEARER_TOKEN_BEDROCK` in `.env`. Documents are still read without it |
| `Bedrock rejected the key` / `denied access` | The key expired, or it has no access to the model in that Region. Make a new long-term key |
| Pages listed as unread | Tesseract is not installed or `OCR_ENABLED=false`, or the document has more scanned pages than `OCR_MAX_PAGES_PER_DOCUMENT` |
| Search or answers say `vector_search_used: false` | The Atlas vector index is still building (wait a minute or two, or use `--wait-index`), or the server is not Atlas. Keyword search still works |
| `422 ... Read its documents first` when making a brief | The tender has no readable NIT or RFP yet. Run `bid-setu-ingest` for it |
| A document shows `failed` with `HTTP 404` | The portal removed the file. It is retried on later runs (4 attempts), then only with `--force` |
| `409 conflict` on ingest | One ingest run is already in progress. Follow it with `GET /admin/ingest/runs` |
| Brief `status` is `stale` | A document was added or changed after the brief was made. `POST /tenders/{id}/brief` again |
| The scraper stops with a CAPTCHA or maintenance message | The portal is blocking automated access. bid-setu stops and does not bypass it; try again later |

---

## Limits to Know About

- **OCR is English only** (the Tesseract install here has `eng`). Hindi text in scans is not read. Pages beyond `OCR_MAX_PAGES_PER_DOCUMENT` stay unread and are flagged on the document and in the brief's warnings.
- **Only the first pages of each corrigendum are read for the brief** (`BRIEF_MAX_CORRIGENDUM_PAGES`), because the date changes are on the first pages. Use Ask to search the rest. A very large RFP is cut to `BRIEF_MAX_INPUT_TOKENS` and the brief says so.
- **The brief is a reading aid, not the tender.** A quote check proves the words are in the document, not that the model understood them. Open the quote for anything you rely on, and read the portal for the latest dates.
- **The model sees only the passages it is given:** the 12 that search finds and, for a question about up to 5 tenders, the notice and the latest corrigenda. A question about something search did not find gets a refusal or a partial answer with a "not found" note, not a guess. Search found the answer passage in the top 12 for 83% of the test questions, so rephrase the question or name the tender when an answer looks incomplete.
- **One portal is live.** NHIDCL works today. The GePNIC portals are registered but switched off, and ingest, briefs and questions will work for them once their scrapers are enabled.

### Not built yet
Bid/No-Bid scoring, annexure and bid drafting, WhatsApp and email alerts, price and competitor insights, pre-bid query drafting, and a LangChain agent on top. Most of them need the company's own credential data (contract values, completion certificates, turnover, net worth, ongoing works).

---

## Adding More Government Portals (PMGSY / NHAI / MoRTH)

`PMGSY` (`pmgsytenders.gov.in`), `NHAI` (`etenders.gov.in`) and `MoRTH` (`eprocure.gov.in`) are already registered in `src/bid_setu/scraper/registry.py` via `src/bid_setu/scraper/sources/gepnic/base.py`.

To enable a new portal:
1. Verify a public, non-CAPTCHA listing view on the portal (or obtain official feed access). Do **not** bypass CAPTCHAs or bot verification gates.
2. Save sample listing and detail HTML fixtures in `tests/fixtures/`.
3. Implement pure `selectolax.lexbor` parsers and unit tests matching `nhidcl/parser.py`.
4. Flip `enabled=True` on the portal's `SourceDescriptor`.

No changes are needed in the repositories, the ingest and brief services, or the API.

---

## Development, Linting and Tests

```powershell
# Format and lint
uv run ruff format src tests
uv run ruff check src tests

# Offline tests: no database, network or model needed
uv run pytest
```

- The suite has 326 tests. It builds its own PDFs (text and picture-of-text pages), so the reader, OCR, chunker and ingest pipeline run for real. OCR tests use Tesseract when it is installed and are skipped otherwise.
- The brief, timeline, calendar, ask and ingest services are tested with in-memory repositories and a scripted model (`tests/fakes.py`). `tests/gold.py` and `tests/gold_docs.py` hold the real gold tender's dates, page text and model replies, including the conflicting dates in corrigendum 2.
- Tests that need your Atlas cluster or the Bedrock key are not part of `pytest`; see [Verification status](#verification-status).
- `pyproject.toml` adds `tests/` to the Python path so tests can share `fakes.py`.
