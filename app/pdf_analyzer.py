from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from io import BytesIO
from pathlib import PurePosixPath
from typing import Iterable, Sequence
from urllib.parse import unquote, urljoin, urlparse

import aiohttp
from pypdf import PdfReader

from app.config import ScraperConfig
from app.models import JobState, MediaFinding


HINT_PATTERN_TEMPLATE = r"([A-Za-z0-9_\- ./]{3,200}\.(?:{exts}))"
BLOCK_STATUS_CODES = {403, 429, 503}


@dataclass(slots=True)
class PdfAnalysisResult:
    tested_candidates: int
    found_candidates: int


def infer_extension(url: str) -> str:
    path = urlparse(url).path.lower()
    if "." not in path.rsplit("/", maxsplit=1)[-1]:
        return ""
    return "." + path.rsplit(".", maxsplit=1)[-1]


def normalize_target_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.netloc.lower().endswith("justice.gov") and parsed.scheme.lower() == "http":
        parsed = parsed._replace(scheme="https")
        return parsed.geturl()
    return url


def is_poisoned_url(url: str) -> bool:
    lower = url.lower()
    poison_tokens = ("serve_404", "$(", "${", "%24(", "%24%28")
    return any(token in lower for token in poison_tokens)


def build_basename_candidates(pdf_url: str, media_exts: Sequence[str]) -> list[str]:
    parsed = urlparse(pdf_url)
    filename = PurePosixPath(parsed.path).name
    if "." not in filename:
        return []
    stem = filename.rsplit(".", maxsplit=1)[0]
    base_path = str(PurePosixPath(parsed.path).parent)
    scheme = "https" if parsed.netloc.lower().endswith("justice.gov") else parsed.scheme
    root = f"{scheme}://{parsed.netloc}{base_path.rstrip('/')}/"
    return [normalize_target_url(urljoin(root, f"{stem}{ext}")) for ext in media_exts]


def extract_filename_hints(text: str, media_exts: Sequence[str], limit: int) -> list[str]:
    cleaned_exts = [item.lstrip(".").lower() for item in media_exts]
    pattern = re.compile(HINT_PATTERN_TEMPLATE.format(exts="|".join(sorted(set(cleaned_exts)))), re.IGNORECASE)
    found: list[str] = []
    seen: set[str] = set()
    for match in pattern.finditer(text):
        value = match.group(1).strip().strip('"').strip("'").replace("\\", "/")
        if "/" in value:
            value = value.rsplit("/", maxsplit=1)[-1]
        value = unquote(value)
        if value.lower() in seen:
            continue
        seen.add(value.lower())
        found.append(value)
        if len(found) >= limit:
            break
    return found


def hint_candidates_for_pdf(pdf_url: str, hint_name: str) -> Iterable[str]:
    parsed = urlparse(pdf_url)
    full_path = PurePosixPath(parsed.path)
    current = full_path.parent
    # Search same folder first, then parents up to 3 levels.
    for _ in range(4):
        scheme = "https" if parsed.netloc.lower().endswith("justice.gov") else parsed.scheme
        root = f"{scheme}://{parsed.netloc}{str(current).rstrip('/')}/"
        yield normalize_target_url(urljoin(root, hint_name))
        if str(current) == "/":
            break
        current = current.parent


async def extract_pdf_text(
    session: aiohttp.ClientSession,
    state: JobState,
    pdf_url: str,
    max_pdf_bytes: int,
) -> str:
    state.record_link_attempt(
        url=pdf_url,
        stage="pdf_fetch_request",
    )
    if is_poisoned_url(pdf_url):
        state.record_error(
            stage="pdf_fetch_skipped_poison",
            message="Skipped poisoned placeholder URL",
            url=pdf_url,
        )
        return ""

    async with session.get(pdf_url, allow_redirects=True) as response:
        if response.status >= 400:
            state.record_error(
                stage="pdf_fetch_http",
                message=f"HTTP {response.status}",
                url=pdf_url,
                status_code=response.status,
            )
            return ""
        data = await response.content.read(max_pdf_bytes + 1)
        if len(data) > max_pdf_bytes:
            state.record_error(
                stage="pdf_fetch_skipped",
                message=f"PDF exceeded max bytes ({max_pdf_bytes})",
                url=pdf_url,
            )
            return ""
        try:
            reader = PdfReader(BytesIO(data))
            page_text: list[str] = []
            for page in reader.pages:
                text = page.extract_text() or ""
                page_text.append(text)
            return "\n".join(page_text)
        except Exception as exc:
            state.record_error(
                stage="pdf_parse_exception",
                message=str(exc) or exc.__class__.__name__,
                url=pdf_url,
            )
            return ""


async def probe_url(
    session: aiohttp.ClientSession,
    candidate_url: str,
) -> tuple[bool, int | None]:
    try:
        async with session.head(candidate_url, allow_redirects=True) as response:
            if response.status < 400:
                return True, response.status
    except (aiohttp.ClientError, asyncio.TimeoutError):
        pass

    try:
        async with session.get(candidate_url, allow_redirects=True) as response:
            if response.status < 400:
                return True, response.status
            return False, response.status
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return False, None


async def analyze_pdfs(
    state: JobState,
    config: ScraperConfig,
    pdf_urls: Sequence[str],
) -> PdfAnalysisResult:
    tested_candidates = 0
    found_candidates = 0
    timeout = aiohttp.ClientTimeout(total=config.timeout_seconds)
    connector = aiohttp.TCPConnector(limit=max(20, config.probe_concurrency * 2))
    sem = asyncio.Semaphore(config.probe_concurrency)

    async with aiohttp.ClientSession(
        timeout=timeout,
        connector=connector,
        headers=config.request_headers,
        cookies=config.request_cookies,
    ) as session:
        for pdf_url in pdf_urls:
            state.metrics.pdfs_processed += 1
            normalized_pdf_url = normalize_target_url(pdf_url)
            if is_poisoned_url(normalized_pdf_url):
                state.record_error(
                    stage="pdf_skipped_poison",
                    message="Skipped poisoned placeholder URL",
                    url=normalized_pdf_url,
                )
                continue

            candidates: set[str] = set(build_basename_candidates(normalized_pdf_url, sorted(config.media_extensions)))

            pdf_text = await extract_pdf_text(
                session=session,
                state=state,
                pdf_url=normalized_pdf_url,
                max_pdf_bytes=config.max_pdf_bytes,
            )
            if pdf_text:
                hint_names = extract_filename_hints(
                    text=pdf_text,
                    media_exts=sorted(config.media_extensions),
                    limit=config.max_pdf_hints,
                )
                for hint_name in hint_names:
                    for candidate in hint_candidates_for_pdf(normalized_pdf_url, hint_name):
                        candidates.add(candidate)

            candidate_tasks = [
                asyncio.create_task(
                    _probe_and_record(
                        sem=sem,
                        session=session,
                        state=state,
                        candidate_url=candidate_url,
                        source_pdf=normalized_pdf_url,
                    )
                )
                for candidate_url in candidates
            ]

            if not candidate_tasks:
                continue

            for result in await asyncio.gather(*candidate_tasks):
                tested_candidates += 1
                state.metrics.probes_attempted += 1
                if result:
                    found_candidates += 1
                    state.metrics.candidates_found += 1

    return PdfAnalysisResult(
        tested_candidates=tested_candidates,
        found_candidates=found_candidates,
    )


async def _probe_and_record(
    sem: asyncio.Semaphore,
    session: aiohttp.ClientSession,
    state: JobState,
    candidate_url: str,
    source_pdf: str,
) -> bool:
    normalized_candidate_url = normalize_target_url(candidate_url)
    state.record_link_attempt(
        url=normalized_candidate_url,
        stage="probe_request",
        source_url=source_pdf,
    )
    if is_poisoned_url(normalized_candidate_url):
        state.record_error(
            stage="probe_skipped_poison",
            message="Skipped poisoned placeholder URL",
            url=normalized_candidate_url,
        )
        return False

    async with sem:
        exists, status_code = await probe_url(session=session, candidate_url=normalized_candidate_url)
    if not exists:
        if status_code in BLOCK_STATUS_CODES:
            state.record_error(
                stage="probe_http",
                message=f"Probe HTTP {status_code}",
                url=normalized_candidate_url,
                status_code=status_code,
            )
            await asyncio.sleep(0.75)
        return False

    ext = infer_extension(normalized_candidate_url)
    if not ext:
        return False

    method = "pdf_basename_probe"
    confidence = "medium"
    pdf_stem = PurePosixPath(urlparse(source_pdf).path).stem.lower()
    candidate_stem = PurePosixPath(urlparse(normalized_candidate_url).path).stem.lower()
    if pdf_stem != candidate_stem:
        method = "pdf_text_hint_probe"
    else:
        confidence = "high"

    recorded = state.record_finding(
        MediaFinding(
            url=normalized_candidate_url,
            file_name="",
            extension=ext,
            method=method,
            source_url=source_pdf,
            source_pdf=source_pdf,
            status_code=status_code,
            confidence=confidence,
        )
    )
    return recorded
