from __future__ import annotations

import asyncio
import re
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlparse

import aiohttp

from app.config import ScraperConfig
from app.crawler import normalize_url
from app.models import JobState


WINDOWS_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def sanitize_segment(value: str) -> str:
    clean = WINDOWS_INVALID_CHARS.sub("_", value.strip())
    clean = clean.strip(" .")
    if not clean:
        return "_"
    return clean[:120]


def url_to_download_path(download_root: Path, url: str) -> Path:
    parsed = urlparse(url)
    raw_path = unquote(parsed.path or "")
    posix_path = PurePosixPath(raw_path)
    parts = [sanitize_segment(part) for part in posix_path.parts if part not in {"", "/"}]
    if not parts:
        return download_root / "download.bin"
    return download_root.joinpath(*parts)


def ensure_unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    parent = path.parent
    index = 1
    while True:
        candidate = parent / f"{stem}_{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


async def download_media_findings(
    state: JobState,
    config: ScraperConfig,
    output_dir: Path,
) -> None:
    if not config.download_found_files:
        return

    download_root = output_dir / "downloads"
    download_root.mkdir(parents=True, exist_ok=True)

    candidates = sorted({item.url for item in state.findings if item.extension in config.download_extensions})
    if not candidates:
        return

    timeout = aiohttp.ClientTimeout(total=config.timeout_seconds)
    connector = aiohttp.TCPConnector(limit=max(10, config.download_concurrency * 3))
    sem = asyncio.Semaphore(config.download_concurrency)
    async with aiohttp.ClientSession(
        timeout=timeout,
        connector=connector,
        headers=config.request_headers,
        cookies=config.request_cookies,
    ) as session:
        tasks = [
            asyncio.create_task(
                _download_one(
                    sem=sem,
                    session=session,
                    state=state,
                    url=url,
                    output_dir=output_dir,
                    download_root=download_root,
                )
            )
            for url in candidates
        ]
        await asyncio.gather(*tasks)


async def _download_one(
    sem: asyncio.Semaphore,
    session: aiohttp.ClientSession,
    state: JobState,
    url: str,
    output_dir: Path,
    download_root: Path,
) -> None:
    state.metrics.download_attempted += 1
    state.record_link_attempt(
        url=url,
        stage="download_request",
    )

    async with sem:
        try:
            async with session.get(url, allow_redirects=True) as response:
                final_url = normalize_url(str(response.url))
                if response.status >= 400:
                    state.metrics.download_failed += 1
                    state.update_finding_download(
                        url=url,
                        status="failed",
                    )
                    state.record_error(
                        stage="download_http",
                        message=f"HTTP {response.status}",
                        url=final_url,
                        status_code=response.status,
                    )
                    return

                output_path = ensure_unique_path(url_to_download_path(download_root=download_root, url=final_url))
                output_path.parent.mkdir(parents=True, exist_ok=True)
                bytes_written = 0
                with output_path.open("wb") as file:
                    async for chunk in response.content.iter_chunked(256 * 1024):
                        if not chunk:
                            continue
                        file.write(chunk)
                        bytes_written += len(chunk)

                relative = str(output_path.relative_to(output_dir)).replace("\\", "/")
                state.metrics.download_completed += 1
                state.metrics.downloaded_bytes += bytes_written
                state.update_finding_download(
                    url=url,
                    status="downloaded",
                    relative_path=relative,
                    bytes_written=bytes_written,
                )

                # If redirected to a canonical URL that's also in findings, update it too.
                if final_url != url:
                    state.update_finding_download(
                        url=final_url,
                        status="downloaded",
                        relative_path=relative,
                        bytes_written=bytes_written,
                    )
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            state.metrics.download_failed += 1
            state.update_finding_download(
                url=url,
                status="failed",
            )
            state.record_error(
                stage="download_exception",
                message=str(exc) or exc.__class__.__name__,
                url=url,
            )
