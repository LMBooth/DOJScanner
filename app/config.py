from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Set


DEFAULT_MEDIA_EXTENSIONS: Set[str] = {
    ".mp4",
    ".mov",
    ".m4v",
    ".avi",
    ".wmv",
    ".mpg",
    ".mpeg",
    ".webm",
    ".mp3",
    ".wav",
    ".m4a",
    ".aac",
    ".flac",
    ".ogg",
    ".jpeg",
    ".jpg",
    ".png",
    ".gif",
    ".tif",
    ".tiff",
    ".zip",
}

DEFAULT_PDF_EXTENSIONS: Set[str] = {".pdf"}
DEFAULT_DOWNLOAD_EXTENSIONS: Set[str] = {
    ".wav",
    ".mp4",
}
DEFAULT_BLOCK_STATUS_CODES: Set[int] = {403, 429, 503}

DEFAULT_REQUEST_HEADERS: Dict[str, str] = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

DEFAULT_REQUEST_COOKIES: Dict[str, str] = {
    "justiceGovAgeVerified": "true",
}


@dataclass(slots=True)
class ScraperConfig:
    start_url: str
    crawl_path_prefix: str = "/"
    file_path_prefix: str | None = None
    seed_file_scope_url: bool = False
    cookie_file_path: str | None = None
    auto_browser_cookies: bool = True
    request_headers: Dict[str, str] = field(default_factory=lambda: dict(DEFAULT_REQUEST_HEADERS))
    request_cookies: Dict[str, str] = field(default_factory=lambda: dict(DEFAULT_REQUEST_COOKIES))
    use_multimedia_search: bool = True
    search_queries: List[str] = field(default_factory=list)
    search_page_limit: int = 0
    download_found_files: bool = True
    download_extensions: Set[str] = field(default_factory=lambda: set(DEFAULT_DOWNLOAD_EXTENSIONS))
    download_concurrency: int = 3
    block_retry_attempts: int = 5
    block_backoff_initial_seconds: float = 2.0
    block_backoff_max_seconds: float = 45.0
    block_status_codes: Set[int] = field(default_factory=lambda: set(DEFAULT_BLOCK_STATUS_CODES))
    max_depth: int = 3
    max_pages: int = 0
    timeout_seconds: int = 20
    concurrency: int = 2
    probe_concurrency: int = 6
    max_pdf_bytes: int = 25_000_000
    max_pdf_hints: int = 200
    media_extensions: Set[str] = field(default_factory=lambda: set(DEFAULT_MEDIA_EXTENSIONS))
    pdf_extensions: Set[str] = field(default_factory=lambda: set(DEFAULT_PDF_EXTENSIONS))
