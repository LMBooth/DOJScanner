from __future__ import annotations

import asyncio
import csv
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse
from typing import Dict

from app.config import DEFAULT_REQUEST_COOKIES, DEFAULT_REQUEST_HEADERS, ScraperConfig
from app.crawler import CrawlEngine
from app.downloader import download_media_findings
from app.models import JobState, StartJobRequest
from app.pdf_analyzer import analyze_pdfs
from app.search_discovery import discover_from_multimedia_search


class JobRegistry:
    def __init__(self) -> None:
        self.jobs: Dict[str, JobState] = {}
        self.tasks: Dict[str, asyncio.Task[None]] = {}

    def create_job(self, request: StartJobRequest) -> JobState:
        job_id = uuid.uuid4().hex[:12]
        state = JobState(job_id=job_id, start_url=str(request.start_url))
        self.jobs[job_id] = state
        config = build_config(request)
        task = asyncio.create_task(run_job(state=state, config=config))
        task.add_done_callback(lambda done_task, jid=job_id: self._on_task_done(jid, done_task))
        self.tasks[job_id] = task
        return state

    def get(self, job_id: str) -> JobState | None:
        return self.jobs.get(job_id)

    def cancel_job(self, job_id: str) -> JobState | None:
        state = self.jobs.get(job_id)
        if state is None:
            return None
        if state.status in {"completed", "failed", "cancelled"}:
            return state

        state.mark_cancelling()
        state.record_link_attempt(
            url=state.start_url,
            stage="job_cancel_request",
            status_code=499,
        )

        task = self.tasks.get(job_id)
        if task and not task.done():
            task.cancel()
        else:
            state.mark_cancelled(output_dir=state.output_dir)
        return state

    def _on_task_done(self, job_id: str, task: asyncio.Task[None]) -> None:
        self.tasks.pop(job_id, None)
        state = self.jobs.get(job_id)
        if state is None:
            return
        if task.cancelled() and state.status != "cancelled":
            state.mark_cancelled(output_dir=state.output_dir)


def build_config(request: StartJobRequest) -> ScraperConfig:
    default_config = ScraperConfig(start_url=str(request.start_url))

    media_exts = request.media_extensions or []
    cleaned = {f".{ext.strip().lstrip('.').lower()}" for ext in media_exts if ext.strip()}
    if not cleaned:
        cleaned = default_config.media_extensions

    download_exts = request.download_extensions or []
    cleaned_download_exts = {f".{ext.strip().lstrip('.').lower()}" for ext in download_exts if ext.strip()}
    if not cleaned_download_exts:
        cleaned_download_exts = default_config.download_extensions

    start_url = str(request.start_url)
    crawl_path_prefix = derive_crawl_path_prefix(start_url)
    file_path_prefix = derive_file_path_prefix(
        start_url=start_url,
        crawl_path_prefix=crawl_path_prefix,
        explicit_prefix=request.file_scope_prefix,
    )
    request_headers = dict(DEFAULT_REQUEST_HEADERS)
    if request.user_agent and request.user_agent.strip():
        request_headers["User-Agent"] = request.user_agent.strip()
    request_cookies = dict(DEFAULT_REQUEST_COOKIES)
    if request.cookie_header and request.cookie_header.strip():
        request_cookies.update(parse_cookie_header(request.cookie_header))

    return ScraperConfig(
        start_url=start_url,
        crawl_path_prefix=crawl_path_prefix,
        file_path_prefix=file_path_prefix,
        cookie_file_path=(request.cookie_file_path or "").strip() or None,
        auto_browser_cookies=request.auto_browser_cookies,
        request_headers=request_headers,
        request_cookies=request_cookies,
        use_multimedia_search=request.use_multimedia_search,
        search_queries=request.search_queries or [],
        search_page_limit=request.search_page_limit,
        download_found_files=request.download_found_files,
        download_extensions=cleaned_download_exts,
        download_concurrency=request.download_concurrency,
        block_retry_attempts=request.block_retry_attempts,
        block_backoff_initial_seconds=request.block_backoff_initial_seconds,
        block_backoff_max_seconds=request.block_backoff_max_seconds,
        max_depth=request.max_depth,
        max_pages=request.max_pages,
        timeout_seconds=request.timeout_seconds,
        concurrency=request.concurrency,
        probe_concurrency=request.probe_concurrency,
        max_pdf_bytes=request.max_pdf_bytes,
        max_pdf_hints=request.max_pdf_hints,
        media_extensions=cleaned,
    )


def derive_crawl_path_prefix(start_url: str) -> str:
    path = urlparse(start_url).path or "/"
    if path == "/":
        return "/"
    leaf = PurePosixPath(path).name
    if "." in leaf:
        parent = str(PurePosixPath(path).parent)
        return "/" if parent in {"", "."} else f"{parent.rstrip('/')}/"
    return f"{path.rstrip('/')}/"


def derive_file_path_prefix(start_url: str, crawl_path_prefix: str, explicit_prefix: str | None) -> str | None:
    if explicit_prefix:
        return sanitize_scope_prefix(explicit_prefix)
    if crawl_path_prefix == "/":
        return None
    # Default to the same subtree as the crawl root (e.g. /epstein/),
    # instead of forcing /files/.
    return crawl_path_prefix


def sanitize_scope_prefix(prefix: str) -> str:
    parsed = urlparse(prefix)
    path = parsed.path if parsed.scheme and parsed.netloc else prefix
    if not path:
        return "/"
    normalized = path if path.startswith("/") else f"/{path}"
    return f"{normalized.rstrip('/')}/"


def parse_cookie_header(cookie_header: str) -> dict[str, str]:
    cookies: dict[str, str] = {}
    for part in cookie_header.split(";"):
        token = part.strip()
        if not token or "=" not in token:
            continue
        name, value = token.split("=", maxsplit=1)
        name = name.strip()
        value = value.strip()
        if not name:
            continue
        cookies[name] = value
    return cookies


def domain_matches(hostname: str, cookie_domain: str) -> bool:
    normalized_host = hostname.lower().lstrip(".")
    normalized_cookie_domain = cookie_domain.lower().lstrip(".")
    return normalized_host == normalized_cookie_domain or normalized_host.endswith(f".{normalized_cookie_domain}")


def parse_netscape_cookie_file(cookie_file_path: str, start_url: str) -> dict[str, str]:
    path = Path(cookie_file_path).expanduser()
    if not path.exists():
        raise FileNotFoundError(f"Cookie file not found: {path}")
    if not path.is_file():
        raise ValueError(f"Cookie file path is not a file: {path}")

    parsed_start = urlparse(start_url)
    hostname = parsed_start.netloc.lower()
    now_epoch = int(datetime.now(timezone.utc).timestamp())
    cookies: dict[str, str] = {}

    try:
        raw_text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        raw_text = path.read_text(encoding="latin-1")

    for raw_line in raw_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#") and not line.startswith("#HttpOnly_"):
            continue

        if line.startswith("#HttpOnly_"):
            line = line.removeprefix("#HttpOnly_")

        parts = line.split("\t", maxsplit=6)
        if len(parts) < 7:
            continue

        domain, _include_subdomains, _path, _secure, expires, name, value = parts
        domain = domain.strip()
        name = name.strip()
        if not domain or not name:
            continue
        if not domain_matches(hostname, domain):
            continue

        expires = expires.strip()
        if expires:
            try:
                expires_epoch = int(expires)
                if expires_epoch > 0 and expires_epoch < now_epoch:
                    continue
            except ValueError:
                pass

        cookies[name] = value.strip()

    return cookies


def load_browser_cookies(start_url: str) -> tuple[dict[str, str], list[str]]:
    try:
        import browser_cookie3  # type: ignore[import-not-found]
    except Exception as exc:  # pragma: no cover - optional dependency
        raise RuntimeError(
            "browser-cookie3 package is not installed; run `pip install browser-cookie3` or provide cookie file/header"
        ) from exc

    parsed = urlparse(start_url)
    hostname = (parsed.hostname or parsed.netloc or "").lower().strip()
    if not hostname:
        return {}, []

    loaders = [
        ("edge", getattr(browser_cookie3, "edge", None)),
        ("chrome", getattr(browser_cookie3, "chrome", None)),
        ("firefox", getattr(browser_cookie3, "firefox", None)),
    ]

    cookies: dict[str, str] = {}
    sources: list[str] = []
    for source_name, loader in loaders:
        if loader is None:
            continue
        try:
            jar = loader(domain_name=hostname)
        except Exception:
            continue
        added_from_source = 0
        for cookie in jar:
            domain = str(getattr(cookie, "domain", "") or "").strip()
            name = str(getattr(cookie, "name", "") or "").strip()
            if not domain or not name:
                continue
            if not domain_matches(hostname, domain):
                continue
            if name in cookies:
                continue
            cookies[name] = str(getattr(cookie, "value", "") or "")
            added_from_source += 1
        if added_from_source > 0:
            sources.append(source_name)

    return cookies, sources


async def run_job(state: JobState, config: ScraperConfig) -> None:
    output_dir: Path | None = None
    state.mark_started()
    try:
        output_dir = Path("outputs") / state.job_id
        output_dir.mkdir(parents=True, exist_ok=True)

        if config.cookie_file_path:
            try:
                loaded_cookies = parse_netscape_cookie_file(
                    cookie_file_path=config.cookie_file_path,
                    start_url=config.start_url,
                )
                for cookie_name, cookie_value in loaded_cookies.items():
                    config.request_cookies.setdefault(cookie_name, cookie_value)
                if loaded_cookies:
                    state.record_link_attempt(
                        url=config.cookie_file_path,
                        stage="cookie_file_loaded",
                        status_code=len(loaded_cookies),
                    )
                else:
                    state.record_error(
                        stage="cookie_file_no_match",
                        message="Cookie file loaded but no cookies matched the start URL domain",
                        url=config.cookie_file_path,
                    )
            except Exception as exc:
                state.record_error(
                    stage="cookie_file_load_exception",
                    message=str(exc) or exc.__class__.__name__,
                    url=config.cookie_file_path,
                )

        if config.auto_browser_cookies:
            try:
                loaded_browser_cookies, cookie_sources = load_browser_cookies(config.start_url)
                for cookie_name, cookie_value in loaded_browser_cookies.items():
                    config.request_cookies.setdefault(cookie_name, cookie_value)
                state.record_link_attempt(
                    url=config.start_url,
                    stage="browser_cookie_loaded" if loaded_browser_cookies else "browser_cookie_no_match",
                    source_url=",".join(cookie_sources) if cookie_sources else None,
                    status_code=len(loaded_browser_cookies),
                )
                if not loaded_browser_cookies:
                    state.set_warning(
                        "No matching justice.gov browser cookies were found. Add Cookie File Path or Cookie Header from your active browser session.",
                        level="warn",
                    )
            except Exception as exc:
                state.record_error(
                    stage="browser_cookie_load_exception",
                    message=str(exc) or exc.__class__.__name__,
                    url=config.start_url,
                )
                state.set_warning(
                    "Could not import browser cookies. Add Cookie File Path or Cookie Header from your working browser session.",
                    level="warn",
                )

        crawl_engine = CrawlEngine(config=config, state=state)
        crawl_results = await crawl_engine.run()
        search_results = await discover_from_multimedia_search(
            state=state,
            config=config,
        )
        merged_pdfs = set(crawl_results.pdf_urls)
        merged_pdfs.update(search_results.pdf_urls)
        await analyze_pdfs(
            state=state,
            config=config,
            pdf_urls=sorted(merged_pdfs),
        )
        await download_media_findings(
            state=state,
            config=config,
            output_dir=output_dir,
        )
        output_dir = write_outputs(
            state,
            output_dir=output_dir,
            desired_extensions=config.download_extensions,
        )
        state.mark_finished(output_dir=str(output_dir))
    except asyncio.CancelledError:
        try:
            output_dir = write_outputs(
                state,
                output_dir=output_dir,
                desired_extensions=config.download_extensions,
            )
        except Exception as exc:
            state.record_error(
                stage="job_cancel_write_exception",
                message=str(exc) or exc.__class__.__name__,
                url=state.start_url,
            )
        state.record_link_attempt(
            url=state.start_url,
            stage="job_cancelled",
            status_code=499,
        )
        state.mark_cancelled(output_dir=str(output_dir) if output_dir else None)
        raise
    except Exception as exc:
        state.record_error(
            stage="job_exception",
            message=str(exc) or exc.__class__.__name__,
            url=state.start_url,
        )
        state.mark_failed(str(exc))


def write_outputs(
    state: JobState,
    output_dir: Path | None = None,
    desired_extensions: set[str] | None = None,
) -> Path:
    if output_dir is None:
        output_dir = Path("outputs") / state.job_id
        output_dir.mkdir(parents=True, exist_ok=True)

    findings = [item.to_dict() for item in state.findings]
    normalized_desired_exts = {ext.lower() for ext in (desired_extensions or set()) if ext}
    desired_findings = [
        item for item in findings if str(item.get("extension") or "").lower() in normalized_desired_exts
    ]
    desired_urls: list[str] = []
    seen_desired_urls: set[str] = set()
    for item in desired_findings:
        url = str(item.get("url") or "")
        if not url or url in seen_desired_urls:
            continue
        seen_desired_urls.add(url)
        desired_urls.append(url)

    attempted_links = state.get_attempted_links()
    with (output_dir / "results.json").open("w", encoding="utf-8") as file:
        json.dump(
            {
                "job_id": state.job_id,
                "start_url": state.start_url,
                "metrics": state.metrics.to_dict(),
                "count": len(findings),
                "findings": findings,
                "desired_extensions": sorted(normalized_desired_exts),
                "desired_extension_links_count": len(desired_urls),
                "attempted_links_count": len(attempted_links),
                "recent_errors": [item.to_dict() for item in state.recent_errors],
            },
            file,
            indent=2,
        )

    with (output_dir / "results.csv").open("w", encoding="utf-8", newline="") as file:
        if findings:
            fieldnames = list(findings[0].keys())
        else:
            fieldnames = [
                "url",
                "file_name",
                "extension",
                "method",
                "source_url",
                "source_pdf",
                "status_code",
                "confidence",
                "discovered_at",
                "dump_path",
            ]
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(findings)

    with (output_dir / "attempted_links.txt").open("w", encoding="utf-8") as file:
        for url in attempted_links:
            file.write(url)
            file.write("\n")

    desired_csv_fields = [
        "url",
        "file_name",
        "extension",
        "method",
        "source_url",
        "source_pdf",
        "status_code",
        "confidence",
        "download_status",
        "download_path",
        "download_bytes",
        "downloaded_at",
        "discovered_at",
        "dump_path",
    ]
    with (output_dir / "desired_extension_links.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=desired_csv_fields)
        writer.writeheader()
        writer.writerows(desired_findings)

    with (output_dir / "desired_extension_links.txt").open("w", encoding="utf-8") as file:
        for url in desired_urls:
            file.write(url)
            file.write("\n")

    return output_dir
