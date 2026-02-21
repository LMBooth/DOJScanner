from __future__ import annotations

from app.models import JobState


def compute_backoff_seconds(attempt: int, initial_seconds: float, max_seconds: float) -> float:
    safe_attempt = max(1, attempt)
    safe_initial = max(0.5, initial_seconds)
    safe_max = max(safe_initial, max_seconds)
    delay = safe_initial * (2 ** (safe_attempt - 1))
    return min(safe_max, delay)


def note_blocked_response(
    state: JobState,
    *,
    stage: str,
    url: str,
    status_code: int,
    attempt: int,
    max_attempts: int,
    wait_seconds: float,
) -> None:
    state.metrics.blocked_responses += 1
    if wait_seconds > 0 and attempt < max_attempts:
        state.metrics.block_retries += 1
        state.metrics.block_wait_seconds += wait_seconds
        state.set_warning(
            (
                f"Access temporarily blocked by upstream (HTTP {status_code}). "
                f"Cooling down {wait_seconds:.1f}s and retrying ({attempt + 1}/{max_attempts})."
            ),
            level="warn",
        )
        state.record_error(
            stage="blocked_session",
            message=f"{stage}: HTTP {status_code}; backoff {wait_seconds:.1f}s before retry {attempt + 1}/{max_attempts}",
            url=url,
            status_code=status_code,
        )
        return

    state.set_warning(
        (
            f"Access blocked by upstream (HTTP {status_code}) and retries were exhausted. "
            "Provide fresh cookies and reduce concurrency."
        ),
        level="error",
    )
    state.record_error(
        stage="blocked_session_exhausted",
        message=f"{stage}: HTTP {status_code}; retries exhausted ({max_attempts})",
        url=url,
        status_code=status_code,
    )
