# DOJScanner

FastAPI-based crawler and dashboard for discovering media files in DOJ document dumps, using direct link discovery, DOJ multimedia search results, and PDF-based hint probing.

## Purpose

This project is designed to:

- Crawl a DOJ page subtree (for example `https://www.justice.gov/epstein` -> `/epstein/`).
- Discover media/archive file links (video/audio/images/zips and other configured extensions).
- Mine PDFs for same-name and text-hinted media candidates.
- Download selected extensions (default: `.wav`, `.mp4`).
- Provide live operational visibility with job status, metrics, recent links, and errors.

## Core Functionality

- Domain-normalized crawling for `justice.gov` with poisoned URL filtering.
- Optional DOJ `/multimedia-search` ingestion with query pagination.
- Findings/output lists are restricted to configured `media_extensions`; non-media links (including PDFs) are used internally for discovery/probing only.
- PDF analysis:
  - Same-basename probing (for example `example.pdf` -> `example.mp4`).
  - Filename hint extraction from PDF text, then scoped probing.
- Automatic block handling:
  - Detects `403/429/503`.
  - Exponential cooldown + retry.
  - Surfaces explicit warning state in dashboard.
- Cookie support:
  - Manual cookie header.
  - Netscape cookie file import.
  - Optional browser cookie auto-import (Edge/Chrome/Firefox via `browser-cookie3`).
- Job controls:
  - Start job.
  - Stop/cancel running job.
- Output artifacts for collaboration/replay:
  - Full findings and attempts.
  - Target-extension-only link exports (useful when downloads fail).

## How It Works (Pipeline)

1. Build runtime config from request defaults + user overrides.
2. Load cookies (manual/file/browser import as configured).
3. Crawl in-scope pages and discover direct links.
4. Query DOJ multimedia search endpoint (optional).
5. Analyze discovered PDFs for additional media candidates.
6. Download configured target extensions (optional).
7. Persist outputs under `outputs/<job_id>/`.

## Repository Layout

```text
.
|-- app/
|   |-- server.py            # FastAPI routes and static mount
|   |-- orchestrator.py      # Job lifecycle and output writing
|   |-- crawler.py           # HTML crawl/link extraction
|   |-- search_discovery.py  # DOJ multimedia search ingestion
|   |-- pdf_analyzer.py      # PDF text extraction and candidate probing
|   |-- downloader.py        # Media download pass
|   |-- blocking.py          # Backoff/retry helpers for blocked sessions
|   |-- models.py            # Request/response models and job state
|   |-- config.py            # Defaults and runtime config dataclass
|   |-- cli.py               # DOJScanner CLI entrypoint
|   `-- static/index.html    # Dashboard UI
|-- main.py                  # ASGI entrypoint
|-- pyproject.toml           # Package metadata + CLI scripts
|-- requirements.txt
`-- CONTRIBUTING.md
```

## Quick Start

### 1. Install

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e .
```

### 2. Run (CLI)

```powershell
DOJScanner
```

Open:

`http://127.0.0.1:8000`

Optional CLI flags:

```powershell
DOJScanner --host 127.0.0.1 --port 8000 --reload --open-browser
```

Alternative run command (without installing editable package):

```powershell
uvicorn main:app --reload --port 8000
```

## Dashboard Controls

| Control | Default | Description |
|---|---|---|
| Start URL | `https://www.justice.gov/epstein` | Crawl root and origin for discovery. |
| Media Extensions | `mp4,mov,mp3,jpeg,jpg,png,m4a,wav,avi,webm,zip` | Extensions considered as media/file findings. |
| Download Extensions | `wav,mp4` | Only these extensions are downloaded. |
| Search Queries | `EFTA` | Terms sent to DOJ multimedia search endpoint. |
| Use DOJ Multimedia Search Endpoint | enabled | Toggles `/multimedia-search` ingestion. |
| Search Page Limit | `0` | `0` means no per-query page cap. |
| Max Depth | `3` | Crawl depth from start URL. |
| Max Pages | `0` | `0` means unlimited crawl pages. |
| Concurrency | `2` | Crawl worker count. |
| Cookie Header | empty | Manual cookie override for blocked sessions. |
| Cookie File Path | empty | Netscape cookie file path. |
| Auto Import Browser Cookies | enabled | Attempts cookie import from local Edge/Chrome/Firefox profiles. |
| User Agent | empty | Overrides default browser-like UA string. |

Default scope behavior:

- Scope is derived from start URL path.
- `https://www.justice.gov/epstein` defaults to `/epstein/`.
- No forced `/files/` scope is applied unless explicitly passed via API (`file_scope_prefix`).

## API

### Endpoints

- `POST /api/jobs/start` - start crawl job.
- `POST /api/jobs/{job_id}/stop` - cancel running job.
- `GET /api/jobs/{job_id}` - live snapshot (status, metrics, warnings, recents).
- `GET /api/jobs/{job_id}/results` - full findings payload.
- `GET /api/jobs/{job_id}/attempted-links` - full unique attempted links.

### Example Start Payload

```json
{
  "start_url": "https://www.justice.gov/epstein",
  "use_multimedia_search": true,
  "search_queries": ["EFTA"],
  "search_page_limit": 0,
  "media_extensions": ["mp4", "mov", "mp3", "jpeg", "jpg", "png", "m4a", "wav", "avi", "webm", "zip"],
  "download_found_files": true,
  "download_extensions": ["wav", "mp4"],
  "download_concurrency": 3,
  "block_retry_attempts": 5,
  "block_backoff_initial_seconds": 2.0,
  "block_backoff_max_seconds": 45.0,
  "auto_browser_cookies": true,
  "cookie_file_path": "C:\\\\Users\\\\you\\\\Downloads\\\\cookies.txt",
  "cookie_header": "justiceGovAgeVerified=true; bm_sv=...",
  "user_agent": "Mozilla/5.0 ...",
  "max_depth": 3,
  "max_pages": 0,
  "concurrency": 2,
  "probe_concurrency": 6,
  "timeout_seconds": 20,
  "max_pdf_bytes": 25000000,
  "max_pdf_hints": 200,
  "file_scope_prefix": null
}
```

## Job Status and Metrics

Statuses:

- `queued`
- `running`
- `cancelling`
- `completed`
- `failed`
- `cancelled`

Notable metrics:

- Crawl/search volume:
  - `pages_visited`
  - `links_seen`
  - `links_attempted`
  - `unique_links_attempted`
  - `search_pages_requested`
  - `search_items_seen`
- Discovery/probing:
  - `pdfs_found`
  - `pdfs_processed`
  - `probes_attempted`
  - `candidates_found`
  - `findings_from_search`
  - `findings_from_crawl`
  - `findings_from_pdf_probe`
- Downloads:
  - `download_attempted`
  - `download_completed`
  - `download_failed`
  - `downloaded_bytes`
- Blocking visibility:
  - `blocked_responses`
  - `block_retries`
  - `block_wait_seconds`

## Output Artifacts

All outputs are written to `outputs/<job_id>/`.

| File | Purpose |
|---|---|
| `results.json` | Full run summary, findings, metrics, recent errors. |
| `results.csv` | Findings table export. |
| `attempted_links.txt` | Unique links attempted/seen across crawl/search/probe/download. |
| `desired_extension_links.txt` | Unique URLs for configured download extensions only. |
| `desired_extension_links.csv` | Metadata rows for configured download extensions only. |
| `downloads/...` | Downloaded files by URL path (if download enabled and requests succeed). |

## Operational Troubleshooting

### Repeated `403` while browser still works

- Keep `Auto Import Browser Cookies` enabled.
- If warning says no matching browser cookies were found, provide:
  - `Cookie File Path` from your active browser session export, or
  - `Cookie Header` copied from a successful browser request.
- Reduce request pressure:
  - lower `Concurrency`,
  - lower `probe_concurrency`,
  - reduce search query breadth.

### Very low link volume (for example 1-2 links only)

- Check warning banner and `recent_errors` for blocked-session events.
- Confirm `use_multimedia_search` is enabled.
- Confirm query list is not empty.
- Verify scope expectations from start URL path.

### Findings exist but nothing downloaded

- Check `download_extensions` includes intended targets.
- Inspect `desired_extension_links.txt` for extracted targets.
- Review `download_*` metrics and recent `download_http` / `download_exception` errors.

## Responsible Use

- Respect target site terms, legal constraints, and rate limits.
- Do not use this tool to bypass access controls unlawfully.
- Redact sensitive cookie values in any shared logs or issue reports.

## Contributing

See `CONTRIBUTING.md` for setup, PR checklist, and validation expectations.
