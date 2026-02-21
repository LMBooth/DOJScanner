from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from typing import Iterable
from urllib.parse import quote, urlencode, urlparse

import aiohttp

from app.blocking import compute_backoff_seconds, note_blocked_response
from app.config import ScraperConfig
from app.crawler import (
    extract_meta_refresh_redirect,
    infer_extension,
    is_poisoned_url,
    normalize_url,
    path_within_prefix,
)
from app.models import JobState, MediaFinding


PAGE_SIZE = 10


@dataclass(slots=True)
class SearchDiscoveryResult:
    media_urls: set[str]
    pdf_urls: set[str]


def unique_nonempty(values: Iterable[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in values:
        value = raw.strip()
        if not value:
            continue
        lowered = value.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        cleaned.append(value)
    return cleaned


def default_search_queries(config: ScraperConfig) -> list[str]:
    if config.search_queries:
        return unique_nonempty(config.search_queries)
    # Broad, high-yield default query for Epstein naming patterns.
    return ["EFTA"]


async def prime_search_session(
    session: aiohttp.ClientSession,
    state: JobState,
    config: ScraperConfig,
) -> None:
    url = normalize_url(config.start_url)
    for _ in range(2):
        primed_successfully = False
        max_attempts = config.block_retry_attempts
        for attempt in range(1, max_attempts + 1):
            state.record_link_attempt(
                url=url,
                stage="search_prime_request",
            )
            try:
                async with session.get(url, allow_redirects=True) as response:
                    final_url = normalize_url(str(response.url))
                    if response.status in config.block_status_codes:
                        wait_seconds = 0.0
                        if attempt < max_attempts:
                            wait_seconds = compute_backoff_seconds(
                                attempt=attempt,
                                initial_seconds=config.block_backoff_initial_seconds,
                                max_seconds=config.block_backoff_max_seconds,
                            )
                        note_blocked_response(
                            state=state,
                            stage="search_prime_request",
                            url=final_url,
                            status_code=response.status,
                            attempt=attempt,
                            max_attempts=max_attempts,
                            wait_seconds=wait_seconds,
                        )
                        if wait_seconds > 0:
                            await asyncio.sleep(wait_seconds)
                            continue
                        return

                    if response.status >= 400:
                        state.record_error(
                            stage="search_prime_http",
                            message=f"HTTP {response.status}",
                            url=final_url,
                            status_code=response.status,
                        )
                        return

                    state.clear_warning()
                    content_type = (response.headers.get("Content-Type") or "").lower()
                    if "text/html" not in content_type and "application/xhtml+xml" not in content_type:
                        return
                    html = await response.text(errors="ignore")
                    next_url = extract_meta_refresh_redirect(base_url=final_url, html=html)
                    if not next_url or next_url == url:
                        return
                    url = next_url
                    primed_successfully = True
                    break
            except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                state.record_error(
                    stage="search_prime_exception",
                    message=str(exc) or exc.__class__.__name__,
                    url=url,
                )
                return
        if not primed_successfully:
            return


async def discover_from_multimedia_search(
    state: JobState,
    config: ScraperConfig,
) -> SearchDiscoveryResult:
    media_urls: set[str] = set()
    pdf_urls: set[str] = set()

    if not config.use_multimedia_search:
        return SearchDiscoveryResult(media_urls=media_urls, pdf_urls=pdf_urls)

    parsed = urlparse(config.start_url)
    base = f"{parsed.scheme}://{parsed.netloc}"
    endpoint = f"{base}/multimedia-search"
    queries = default_search_queries(config)
    if not queries:
        return SearchDiscoveryResult(media_urls=media_urls, pdf_urls=pdf_urls)

    timeout = aiohttp.ClientTimeout(total=config.timeout_seconds)
    connector = aiohttp.TCPConnector(limit=max(10, config.concurrency * 2))
    async with aiohttp.ClientSession(
        timeout=timeout,
        connector=connector,
        headers=config.request_headers,
        cookies=config.request_cookies,
    ) as session:
        await prime_search_session(session=session, state=state, config=config)
        for query in queries:
            state.metrics.search_queries_run += 1
            page = 1
            total_pages = 1
            while page <= total_pages:
                if config.search_page_limit > 0 and page > config.search_page_limit:
                    break
                url = f"{endpoint}?{urlencode({'keys': query, 'page': page})}"
                page_completed = False
                max_attempts = config.block_retry_attempts
                for attempt in range(1, max_attempts + 1):
                    state.metrics.search_pages_requested += 1
                    state.record_link_attempt(
                        url=url,
                        stage="search_endpoint_request",
                    )
                    try:
                        async with session.get(
                            url,
                            headers={
                                "Accept": "application/json,text/plain,*/*",
                                "Referer": config.start_url,
                                "X-Requested-With": "XMLHttpRequest",
                                "X-Queueit-Ajaxpageurl": quote(config.start_url, safe=""),
                            },
                            allow_redirects=True,
                        ) as response:
                            final_url = normalize_url(str(response.url))
                            if response.status in config.block_status_codes:
                                state.record_error(
                                    stage="search_endpoint_http",
                                    message=f"HTTP {response.status} for query={query} page={page}",
                                    url=final_url,
                                    status_code=response.status,
                                )
                                wait_seconds = 0.0
                                if attempt < max_attempts:
                                    wait_seconds = compute_backoff_seconds(
                                        attempt=attempt,
                                        initial_seconds=config.block_backoff_initial_seconds,
                                        max_seconds=config.block_backoff_max_seconds,
                                    )
                                note_blocked_response(
                                    state=state,
                                    stage=f"search_endpoint query={query} page={page}",
                                    url=final_url,
                                    status_code=response.status,
                                    attempt=attempt,
                                    max_attempts=max_attempts,
                                    wait_seconds=wait_seconds,
                                )
                                if wait_seconds > 0:
                                    await asyncio.sleep(wait_seconds)
                                    continue
                                break

                            if response.status >= 400:
                                state.record_error(
                                    stage="search_endpoint_http",
                                    message=f"HTTP {response.status} for query={query} page={page}",
                                    url=final_url,
                                    status_code=response.status,
                                )
                                break

                            state.clear_warning()
                            payload = await response.json(content_type=None)
                            if bool(payload.get("countdown")):
                                cooldown_seconds = min(60.0, config.block_backoff_max_seconds)
                                state.metrics.block_wait_seconds += cooldown_seconds
                                state.set_warning(
                                    (
                                        "DOJ endpoint requested a cooldown window. "
                                        f"Waiting {cooldown_seconds:.1f}s before retry."
                                    ),
                                    level="warn",
                                )
                                state.record_error(
                                    stage="search_endpoint_countdown",
                                    message=f"Search cooldown for query={query} page={page}",
                                    url=final_url,
                                    status_code=response.status,
                                )
                                if attempt < max_attempts:
                                    await asyncio.sleep(cooldown_seconds)
                                    continue
                                break

                            hits_obj = payload.get("hits") or {}
                            items = hits_obj.get("hits") or []
                            state.metrics.search_items_seen += len(items)
                            total_value = (hits_obj.get("total") or {}).get("value") or 0
                            total_pages = max(1, math.ceil(total_value / PAGE_SIZE))

                            for item in items:
                                source = item.get("_source") or {}
                                origin_uri = source.get("ORIGIN_FILE_URI")
                                if not origin_uri:
                                    continue
                                link = normalize_url(str(origin_uri))
                                state.record_link_attempt(
                                    url=link,
                                    stage="search_result_link",
                                    source_url=url,
                                )
                                if is_poisoned_url(link):
                                    state.record_error(
                                        stage="search_skipped_poison",
                                        message="Skipped poisoned placeholder URL",
                                        url=link,
                                    )
                                    continue
                                parsed_link = urlparse(link)
                                if parsed_link.netloc.lower() != parsed.netloc.lower():
                                    continue
                                if not path_within_prefix(parsed_link.path, config.file_path_prefix):
                                    continue

                                ext = infer_extension(link)
                                if not ext:
                                    continue

                                file_name = source.get("ORIGIN_FILE_NAME") or ""
                                method = "search_endpoint"
                                confidence = "high"
                                if ext in config.pdf_extensions:
                                    if link not in pdf_urls:
                                        pdf_urls.add(link)
                                        state.metrics.pdfs_found += 1
                                if ext in config.media_extensions:
                                    if link not in media_urls:
                                        media_urls.add(link)
                                        state.metrics.direct_media_found += 1
                                    state.record_finding(
                                        MediaFinding(
                                            url=link,
                                            file_name=str(file_name),
                                            extension=ext,
                                            method=method,
                                            source_url=url,
                                            source_pdf=None,
                                            status_code=response.status,
                                            confidence=confidence,
                                        )
                                    )
                            page += 1
                            page_completed = True
                            break
                    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
                        state.record_error(
                            stage="search_endpoint_exception",
                            message=str(exc) or exc.__class__.__name__,
                            url=url,
                        )
                        await asyncio.sleep(0.75)
                        break

                if not page_completed:
                    break

    return SearchDiscoveryResult(media_urls=media_urls, pdf_urls=pdf_urls)
