from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from typing import Iterable
from urllib.parse import urldefrag, urljoin, urlparse

import aiohttp
from bs4 import BeautifulSoup

from app.blocking import compute_backoff_seconds, note_blocked_response
from app.config import ScraperConfig
from app.models import JobState, MediaFinding


HTML_CONTENT_TYPES = {
    "text/html",
    "application/xhtml+xml",
}

SCRIPT_URL_PATTERN = re.compile(r"(https?://[^\s\"'<>]+|/[A-Za-z0-9%_./\- ]+\.[A-Za-z0-9]{2,8})")
AGE_VERIFY_DESTINATION_PATTERN = re.compile(
    r'"destination":"(\\/[^"]+)"',
    flags=re.IGNORECASE,
)
META_REFRESH_URL_PATTERN = re.compile(r"url\s*=\s*(.+)$", flags=re.IGNORECASE)


@dataclass(slots=True)
class CrawlResults:
    media_urls: set[str]
    pdf_urls: set[str]


def normalize_url(raw_url: str) -> str:
    sanitized = raw_url.strip().replace(" ", "%20")
    no_fragment, _ = urldefrag(sanitized)
    parsed = urlparse(no_fragment)
    if parsed.netloc.lower().endswith("justice.gov") and parsed.scheme.lower() == "http":
        parsed = parsed._replace(scheme="https")
        return parsed.geturl()
    return no_fragment


def is_poisoned_url(url: str) -> bool:
    lower = url.lower()
    poison_tokens = ("serve_404", "$(", "${", "%24(", "%24%28")
    return any(token in lower for token in poison_tokens)


def infer_extension(url: str) -> str:
    path = urlparse(url).path.lower()
    if "." not in path.rsplit("/", maxsplit=1)[-1]:
        return ""
    return "." + path.rsplit(".", maxsplit=1)[-1]


def path_within_prefix(path: str, prefix: str | None) -> bool:
    if prefix is None:
        return True
    normalized_path = path if path.startswith("/") else f"/{path}"
    normalized_prefix = prefix if prefix.startswith("/") else f"/{prefix}"
    if normalized_prefix in {"", "/"}:
        return True
    trimmed = normalized_prefix.rstrip("/")
    return normalized_path == trimmed or normalized_path.startswith(f"{trimmed}/")


def extract_links(base_url: str, html: str) -> Iterable[str]:
    soup = BeautifulSoup(html, "html.parser")
    attr_pairs = [
        ("a", "href"),
        ("source", "src"),
        ("video", "src"),
        ("audio", "src"),
        ("img", "src"),
    ]
    for tag_name, attr in attr_pairs:
        for node in soup.find_all(tag_name):
            target = (node.get(attr) or "").strip()
            if not target:
                continue
            if target.startswith("mailto:") or target.startswith("javascript:"):
                continue
            absolute = normalize_url(urljoin(base_url, target))
            if absolute:
                yield absolute

    # Some DOJ pages expose file URLs inside inline script JSON, not anchor tags.
    for match in SCRIPT_URL_PATTERN.finditer(html):
        candidate = match.group(1)
        absolute = normalize_url(urljoin(base_url, candidate))
        if absolute:
            yield absolute


def extract_age_verify_destination(base_url: str, html: str) -> str | None:
    match = AGE_VERIFY_DESTINATION_PATTERN.search(html)
    if not match:
        return None
    raw_path = match.group(1).replace("\\/", "/")
    if not raw_path.startswith("/"):
        return None
    return normalize_url(urljoin(base_url, raw_path))


def extract_meta_refresh_redirect(base_url: str, html: str) -> str | None:
    soup = BeautifulSoup(html, "html.parser")
    refresh_meta = soup.find("meta", attrs={"http-equiv": re.compile(r"refresh", flags=re.IGNORECASE)})
    if refresh_meta is None:
        return None
    content = (refresh_meta.get("content") or "").strip()
    if not content:
        return None
    match = META_REFRESH_URL_PATTERN.search(content)
    if not match:
        return None
    target = match.group(1).strip().strip("'").strip('"')
    if not target:
        return None
    return normalize_url(urljoin(base_url, target))


class CrawlEngine:
    def __init__(self, config: ScraperConfig, state: JobState) -> None:
        self.config = config
        self.state = state
        self.start_url = normalize_url(config.start_url)
        parsed = urlparse(self.start_url)
        self.origin = f"{parsed.scheme}://{parsed.netloc}"
        self.allowed_netloc = parsed.netloc.lower()
        self.crawl_path_prefix = config.crawl_path_prefix
        self.file_path_prefix = config.file_path_prefix
        self.file_scope_url = (
            normalize_url(urljoin(self.origin, self.file_path_prefix.lstrip("/")))
            if self.file_path_prefix
            else None
        )

    async def run(self) -> CrawlResults:
        visited_pages: set[str] = set()
        queue: asyncio.Queue[tuple[str, int]] = asyncio.Queue()
        await queue.put((self.start_url, 0))

        media_urls: set[str] = set()
        pdf_urls: set[str] = set()
        seen_urls: set[str] = {self.start_url}
        if self.config.seed_file_scope_url and self.file_scope_url and self.file_scope_url not in seen_urls:
            seen_urls.add(self.file_scope_url)
            await queue.put((self.file_scope_url, 0))

        timeout = aiohttp.ClientTimeout(total=self.config.timeout_seconds)
        connector = aiohttp.TCPConnector(limit=max(20, self.config.concurrency * 4))

        async with aiohttp.ClientSession(
            timeout=timeout,
            connector=connector,
            headers=self.config.request_headers,
            cookies=self.config.request_cookies,
        ) as session:
            workers = [
                asyncio.create_task(
                    self._worker(
                        session=session,
                        queue=queue,
                        visited_pages=visited_pages,
                        seen_urls=seen_urls,
                        media_urls=media_urls,
                        pdf_urls=pdf_urls,
                    )
                )
                for _ in range(self.config.concurrency)
            ]
            try:
                await queue.join()
            finally:
                for worker in workers:
                    worker.cancel()
                await asyncio.gather(*workers, return_exceptions=True)

        return CrawlResults(media_urls=media_urls, pdf_urls=pdf_urls)

    async def _worker(
        self,
        session: aiohttp.ClientSession,
        queue: asyncio.Queue[tuple[str, int]],
        visited_pages: set[str],
        seen_urls: set[str],
        media_urls: set[str],
        pdf_urls: set[str],
    ) -> None:
        while True:
            url, depth = await queue.get()
            try:
                if is_poisoned_url(url):
                    self.state.record_link_attempt(
                        url=url,
                        stage="crawl_skipped_poison",
                    )
                    self.state.record_error(
                        stage="crawl_skipped_poison",
                        message="Skipped poisoned placeholder URL",
                        url=url,
                    )
                    continue
                if self.config.max_pages > 0 and len(visited_pages) >= self.config.max_pages:
                    continue
                if url in visited_pages:
                    continue
                visited_pages.add(url)
                self.state.metrics.pages_visited += 1

                try:
                    handled_successfully = False
                    max_attempts = self.config.block_retry_attempts
                    for attempt in range(1, max_attempts + 1):
                        self.state.record_link_attempt(
                            url=url,
                            stage="crawl_request",
                        )
                        async with session.get(url, allow_redirects=True) as response:
                            final_url = normalize_url(str(response.url))
                            if response.status in self.config.block_status_codes:
                                self.state.record_link_attempt(
                                    url=final_url,
                                    stage="crawl_http_response",
                                    source_url=url,
                                    status_code=response.status,
                                )
                                self.state.record_error(
                                    stage="crawl_http",
                                    message=f"HTTP {response.status}",
                                    url=final_url,
                                    status_code=response.status,
                                )
                                wait_seconds = 0.0
                                if attempt < max_attempts:
                                    wait_seconds = compute_backoff_seconds(
                                        attempt=attempt,
                                        initial_seconds=self.config.block_backoff_initial_seconds,
                                        max_seconds=self.config.block_backoff_max_seconds,
                                    )
                                note_blocked_response(
                                    state=self.state,
                                    stage="crawl_request",
                                    url=final_url,
                                    status_code=response.status,
                                    attempt=attempt,
                                    max_attempts=max_attempts,
                                    wait_seconds=wait_seconds,
                                )
                                if wait_seconds > 0:
                                    await asyncio.sleep(wait_seconds)
                                continue

                            if response.status >= 400:
                                self.state.record_link_attempt(
                                    url=final_url,
                                    stage="crawl_http_response",
                                    source_url=url,
                                    status_code=response.status,
                                )
                                self.state.record_error(
                                    stage="crawl_http",
                                    message=f"HTTP {response.status}",
                                    url=final_url,
                                    status_code=response.status,
                                )
                                break

                            self.state.clear_warning()
                            content_type = (response.headers.get("Content-Type") or "").lower()
                            if is_poisoned_url(final_url):
                                self.state.record_link_attempt(
                                    url=final_url,
                                    stage="crawl_skipped_poison",
                                )
                                self.state.record_error(
                                    stage="crawl_skipped_poison",
                                    message="Skipped poisoned placeholder URL",
                                    url=final_url,
                                )
                                break
                            final_path = urlparse(final_url).path
                            ext = infer_extension(final_url)
                            in_target_files = path_within_prefix(final_path, self.file_path_prefix)

                            if ext in self.config.media_extensions and in_target_files:
                                if final_url not in media_urls:
                                    media_urls.add(final_url)
                                    self.state.metrics.direct_media_found += 1
                                    self.state.record_finding(
                                        MediaFinding(
                                            url=final_url,
                                            file_name="",
                                            extension=ext,
                                            method="direct_link",
                                            source_url=url,
                                            source_pdf=None,
                                            status_code=response.status,
                                            confidence="high",
                                        )
                                    )
                                handled_successfully = True
                                break

                            if ext in self.config.pdf_extensions and in_target_files:
                                if final_url not in pdf_urls:
                                    pdf_urls.add(final_url)
                                    self.state.metrics.pdfs_found += 1
                                handled_successfully = True
                                break

                            if ext and in_target_files:
                                # Keep crawling logic aware of scoped files, but only
                                # persist findings for configured media extensions.
                                handled_successfully = True
                                break

                            if not any(item in content_type for item in HTML_CONTENT_TYPES):
                                handled_successfully = True
                                break

                            html = await response.text(errors="ignore")
                            age_destination = extract_age_verify_destination(base_url=final_url, html=html)
                            meta_refresh_destination = extract_meta_refresh_redirect(base_url=final_url, html=html)
                            link_candidates = list(extract_links(base_url=final_url, html=html))
                            if age_destination:
                                link_candidates.append(age_destination)
                            if meta_refresh_destination:
                                link_candidates.append(meta_refresh_destination)

                            for link in set(link_candidates):
                                self.state.metrics.links_seen += 1
                                self.state.record_link_attempt(
                                    url=link,
                                    stage="link_seen",
                                    source_url=final_url,
                                )
                                if is_poisoned_url(link):
                                    self.state.record_error(
                                        stage="link_skipped_poison",
                                        message="Skipped poisoned placeholder URL",
                                        url=link,
                                    )
                                    continue
                                parsed_link = urlparse(link)
                                if parsed_link.scheme.lower() not in {"http", "https"}:
                                    continue
                                if parsed_link.netloc.lower() != self.allowed_netloc:
                                    continue
                                link_path = parsed_link.path
                                in_crawl_scope = path_within_prefix(link_path, self.crawl_path_prefix)
                                in_target_files = path_within_prefix(link_path, self.file_path_prefix)

                                link_ext = infer_extension(link)

                                if link_ext in self.config.media_extensions and in_target_files:
                                    if link not in media_urls:
                                        media_urls.add(link)
                                        self.state.metrics.direct_media_found += 1
                                        self.state.record_finding(
                                            MediaFinding(
                                                url=link,
                                                file_name="",
                                                extension=link_ext,
                                                method="direct_link",
                                                source_url=final_url,
                                                source_pdf=None,
                                                status_code=None,
                                                confidence="high",
                                            )
                                        )
                                    continue

                                if link_ext in self.config.pdf_extensions and in_target_files:
                                    if link not in pdf_urls:
                                        pdf_urls.add(link)
                                        self.state.metrics.pdfs_found += 1
                                    continue

                                if not in_crawl_scope:
                                    continue
                                if depth + 1 > self.config.max_depth:
                                    continue
                                if link in seen_urls:
                                    continue
                                seen_urls.add(link)
                                await queue.put((link, depth + 1))
                            handled_successfully = True
                            break

                    if not handled_successfully:
                        continue

                except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
                    self.state.record_error(
                        stage="crawl_exception",
                        message=str(exc) or exc.__class__.__name__,
                        url=url,
                    )
                    await asyncio.sleep(0.5)
                    continue
            finally:
                queue.task_done()
