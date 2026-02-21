from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any, Deque, Dict, List
from urllib.parse import unquote, urlparse

from pydantic import BaseModel, Field, HttpUrl


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def url_dump_path(url: str) -> str:
    parsed = urlparse(url)
    path = parsed.path or "/"
    if "/" not in path.strip("/"):
        return "/"
    return str(Path(path).parent).replace("\\", "/")


def url_file_name(url: str) -> str:
    path = urlparse(url).path
    if not path:
        return ""
    return unquote(Path(path).name)


@dataclass(slots=True)
class MediaFinding:
    url: str
    file_name: str
    extension: str
    method: str
    source_url: str
    source_pdf: str | None
    status_code: int | None
    confidence: str
    download_status: str | None = None
    download_path: str | None = None
    download_bytes: int | None = None
    downloaded_at: str | None = None
    discovered_at: str = field(default_factory=utc_now_iso)
    dump_path: str = ""

    def __post_init__(self) -> None:
        if not self.dump_path:
            self.dump_path = url_dump_path(self.url)
        if not self.file_name:
            self.file_name = url_file_name(self.url)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "url": self.url,
            "file_name": self.file_name,
            "extension": self.extension,
            "method": self.method,
            "source_url": self.source_url,
            "source_pdf": self.source_pdf,
            "status_code": self.status_code,
            "confidence": self.confidence,
            "download_status": self.download_status,
            "download_path": self.download_path,
            "download_bytes": self.download_bytes,
            "downloaded_at": self.downloaded_at,
            "discovered_at": self.discovered_at,
            "dump_path": self.dump_path,
        }


@dataclass(slots=True)
class JobMetrics:
    pages_visited: int = 0
    links_seen: int = 0
    links_attempted: int = 0
    unique_links_attempted: int = 0
    search_queries_run: int = 0
    search_pages_requested: int = 0
    search_items_seen: int = 0
    direct_media_found: int = 0
    pdfs_found: int = 0
    pdfs_processed: int = 0
    probes_attempted: int = 0
    candidates_found: int = 0
    findings_from_search: int = 0
    findings_from_crawl: int = 0
    findings_from_pdf_probe: int = 0
    download_attempted: int = 0
    download_completed: int = 0
    download_failed: int = 0
    downloaded_bytes: int = 0
    blocked_responses: int = 0
    block_retries: int = 0
    block_wait_seconds: float = 0.0
    errors: int = 0
    extension_counts: Dict[str, int] = field(default_factory=lambda: defaultdict(int))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "pages_visited": self.pages_visited,
            "links_seen": self.links_seen,
            "links_attempted": self.links_attempted,
            "unique_links_attempted": self.unique_links_attempted,
            "search_queries_run": self.search_queries_run,
            "search_pages_requested": self.search_pages_requested,
            "search_items_seen": self.search_items_seen,
            "direct_media_found": self.direct_media_found,
            "pdfs_found": self.pdfs_found,
            "pdfs_processed": self.pdfs_processed,
            "probes_attempted": self.probes_attempted,
            "candidates_found": self.candidates_found,
            "findings_from_search": self.findings_from_search,
            "findings_from_crawl": self.findings_from_crawl,
            "findings_from_pdf_probe": self.findings_from_pdf_probe,
            "download_attempted": self.download_attempted,
            "download_completed": self.download_completed,
            "download_failed": self.download_failed,
            "downloaded_bytes": self.downloaded_bytes,
            "blocked_responses": self.blocked_responses,
            "block_retries": self.block_retries,
            "block_wait_seconds": round(self.block_wait_seconds, 2),
            "errors": self.errors,
            "extension_counts": dict(sorted(self.extension_counts.items())),
        }


@dataclass(slots=True)
class ScrapeError:
    stage: str
    message: str
    url: str | None = None
    status_code: int | None = None
    occurred_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stage": self.stage,
            "message": self.message,
            "url": self.url,
            "status_code": self.status_code,
            "occurred_at": self.occurred_at,
        }


@dataclass(slots=True)
class LinkAttempt:
    url: str
    stage: str
    source_url: str | None = None
    status_code: int | None = None
    attempted_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "url": self.url,
            "stage": self.stage,
            "source_url": self.source_url,
            "status_code": self.status_code,
            "attempted_at": self.attempted_at,
        }


class StartJobRequest(BaseModel):
    start_url: HttpUrl
    file_scope_prefix: str | None = None
    use_multimedia_search: bool = True
    search_queries: List[str] | None = None
    search_page_limit: int = Field(default=0, ge=0, le=100_000)
    download_found_files: bool = True
    download_extensions: List[str] | None = None
    download_concurrency: int = Field(default=3, ge=1, le=32)
    block_retry_attempts: int = Field(default=5, ge=1, le=12)
    block_backoff_initial_seconds: float = Field(default=2.0, ge=0.5, le=30.0)
    block_backoff_max_seconds: float = Field(default=45.0, ge=1.0, le=300.0)
    cookie_file_path: str | None = None
    auto_browser_cookies: bool = True
    cookie_header: str | None = None
    user_agent: str | None = None
    max_depth: int = Field(default=3, ge=0, le=10)
    max_pages: int = Field(default=0, ge=0, le=10_000_000)
    timeout_seconds: int = Field(default=20, ge=5, le=120)
    concurrency: int = Field(default=2, ge=1, le=64)
    probe_concurrency: int = Field(default=6, ge=1, le=128)
    max_pdf_bytes: int = Field(default=25_000_000, ge=50_000, le=200_000_000)
    max_pdf_hints: int = Field(default=200, ge=10, le=5000)
    media_extensions: List[str] | None = None


class JobSnapshot(BaseModel):
    job_id: str
    status: str
    created_at: str
    started_at: str | None
    finished_at: str | None
    elapsed_seconds: float
    start_url: str
    metrics: Dict[str, Any]
    found_count: int
    recent_findings: List[Dict[str, Any]]
    recent_links: List[Dict[str, Any]]
    recent_errors: List[Dict[str, Any]]
    output_dir: str | None
    error: str | None
    warning: str | None
    warning_level: str | None


class JobState:
    def __init__(self, job_id: str, start_url: str) -> None:
        self.job_id = job_id
        self.start_url = start_url
        self.created_at = datetime.now(timezone.utc)
        self.started_at: datetime | None = None
        self.finished_at: datetime | None = None
        self.status: str = "queued"
        self.metrics = JobMetrics()
        self.findings: List[MediaFinding] = []
        self._finding_urls: set[str] = set()
        self._findings_by_url: dict[str, MediaFinding] = {}
        self.recent_findings: Deque[MediaFinding] = deque(maxlen=30)
        self.recent_links: Deque[LinkAttempt] = deque(maxlen=80)
        self._attempted_link_urls: set[str] = set()
        self.attempted_links: List[str] = []
        self.recent_errors: Deque[ScrapeError] = deque(maxlen=60)
        self.output_dir: str | None = None
        self.error: str | None = None
        self.warning: str | None = None
        self.warning_level: str | None = None
        self.lock = Lock()

    def mark_started(self) -> None:
        with self.lock:
            self.status = "running"
            self.started_at = datetime.now(timezone.utc)

    def mark_cancelling(self) -> None:
        with self.lock:
            if self.status in {"queued", "running"}:
                self.status = "cancelling"

    def mark_cancelled(self, output_dir: str | None = None) -> None:
        with self.lock:
            self.status = "cancelled"
            self.finished_at = datetime.now(timezone.utc)
            self.output_dir = output_dir
            self.warning = None
            self.warning_level = None

    def mark_finished(self, output_dir: str | None = None) -> None:
        with self.lock:
            self.status = "completed"
            self.finished_at = datetime.now(timezone.utc)
            self.output_dir = output_dir
            self.warning = None
            self.warning_level = None

    def mark_failed(self, message: str) -> None:
        with self.lock:
            self.status = "failed"
            self.finished_at = datetime.now(timezone.utc)
            self.error = message

    def set_warning(self, message: str, level: str = "warn") -> None:
        with self.lock:
            self.warning = message
            self.warning_level = level

    def clear_warning(self) -> None:
        with self.lock:
            self.warning = None
            self.warning_level = None

    def elapsed_seconds(self) -> float:
        with self.lock:
            start = self.started_at or self.created_at
            end = self.finished_at or datetime.now(timezone.utc)
        return (end - start).total_seconds()

    def record_finding(self, finding: MediaFinding) -> bool:
        with self.lock:
            if finding.url in self._finding_urls:
                return False
            self._finding_urls.add(finding.url)
            self.findings.append(finding)
            self._findings_by_url[finding.url] = finding
            self.recent_findings.appendleft(finding)
            self.metrics.extension_counts[finding.extension] += 1
            method = (finding.method or "").lower()
            if method == "search_endpoint":
                self.metrics.findings_from_search += 1
            elif method in {"pdf_basename_probe", "pdf_text_hint_probe"}:
                self.metrics.findings_from_pdf_probe += 1
            else:
                self.metrics.findings_from_crawl += 1
            return True

    def update_finding_download(
        self,
        url: str,
        status: str,
        relative_path: str | None = None,
        bytes_written: int | None = None,
    ) -> None:
        with self.lock:
            finding = self._findings_by_url.get(url)
            if finding is None:
                return
            finding.download_status = status
            finding.download_path = relative_path
            finding.download_bytes = bytes_written
            finding.downloaded_at = utc_now_iso() if status == "downloaded" else finding.downloaded_at

    def record_link_attempt(
        self,
        url: str,
        stage: str,
        source_url: str | None = None,
        status_code: int | None = None,
    ) -> None:
        with self.lock:
            self.metrics.links_attempted += 1
            if url not in self._attempted_link_urls:
                self._attempted_link_urls.add(url)
                self.attempted_links.append(url)
                self.metrics.unique_links_attempted += 1
            self.recent_links.appendleft(
                LinkAttempt(
                    url=url,
                    stage=stage,
                    source_url=source_url,
                    status_code=status_code,
                )
            )

    def record_error(
        self,
        stage: str,
        message: str,
        url: str | None = None,
        status_code: int | None = None,
    ) -> None:
        with self.lock:
            self.metrics.errors += 1
            self.recent_errors.appendleft(
                ScrapeError(
                    stage=stage,
                    message=message,
                    url=url,
                    status_code=status_code,
                )
            )

    def get_attempted_links(self) -> List[str]:
        with self.lock:
            return list(self.attempted_links)

    def snapshot(self) -> JobSnapshot:
        with self.lock:
            started = self.started_at.isoformat() if self.started_at else None
            finished = self.finished_at.isoformat() if self.finished_at else None
            start_dt = self.started_at or self.created_at
            end_dt = self.finished_at or datetime.now(timezone.utc)
            elapsed = (end_dt - start_dt).total_seconds()
            return JobSnapshot(
                job_id=self.job_id,
                status=self.status,
                created_at=self.created_at.isoformat(),
                started_at=started,
                finished_at=finished,
                elapsed_seconds=elapsed,
                start_url=self.start_url,
                metrics=self.metrics.to_dict(),
                found_count=len(self.findings),
                recent_findings=[item.to_dict() for item in self.recent_findings],
                recent_links=[item.to_dict() for item in self.recent_links],
                recent_errors=[item.to_dict() for item in self.recent_errors],
                output_dir=self.output_dir,
                error=self.error,
                warning=self.warning,
                warning_level=self.warning_level,
            )
