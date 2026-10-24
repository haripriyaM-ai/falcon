"""HTTP client for package registries per TRD §6.2, A5."""
from __future__ import annotations

import email.utils
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urljoin, urlparse

import httpx

ALLOWLISTED_HOSTS: frozenset[str] = frozenset(
    {"pypi.org", "registry.npmjs.org", "api.npmjs.org"}
)

_DEFAULT_USER_AGENT = "falcon/0.1.0 (research project)"
_MAX_RETRY_AFTER_S = 2.0


class RegistryHttpError(Exception):
    """Exception raised on network failures, timeouts, 5xx/429 exhaustion, or security blocks."""

    pass


class TokenBucketRateLimiter:
    """Thread-safe token bucket rate limiter (TRD §6.2: ≤ 5 requests/s)."""

    def __init__(
        self,
        rate_per_s: float = 5.0,
        capacity: float = 5.0,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self.rate_per_s = rate_per_s
        self.capacity = capacity
        self.tokens = capacity
        self.clock = clock or time.monotonic
        self.sleep_fn = sleep_fn or time.sleep
        self.last_update = self.clock()
        self._lock = threading.Lock()

    def acquire(self, tokens: float = 1.0) -> None:
        """Acquire `tokens` from bucket, sleeping if necessary until available."""
        with self._lock:
            now = self.clock()
            elapsed = now - self.last_update
            self.last_update = now

            # Refill tokens
            self.tokens = min(self.capacity, self.tokens + elapsed * self.rate_per_s)

            if self.tokens >= tokens:
                self.tokens -= tokens
                return

            needed = tokens - self.tokens
            wait_s = needed / self.rate_per_s
            self.tokens = 0.0

        # Sleep outside the lock so other threads can compute their wait times
        self.sleep_fn(wait_s)


def _parse_retry_after(header_val: str | None) -> float | None:
    """Parse HTTP Retry-After header as either seconds or HTTP-date."""
    if not header_val:
        return None
    try:
        return float(header_val)
    except ValueError:
        pass

    try:
        target_date = email.utils.parsedate_to_datetime(header_val)
        delta = target_date.timestamp() - time.time()
        return max(0.0, delta)
    except Exception:
        return None


class RegistryHttpClient:
    """Hardened HTTP client for querying external package registries."""

    def __init__(
        self,
        timeout_s: float = 3.0,
        retries: int = 2,
        rate_per_s: float = 5.0,
        user_agent: str = _DEFAULT_USER_AGENT,
        client: httpx.Client | None = None,
        limiter: TokenBucketRateLimiter | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self.timeout_s = timeout_s
        self.retries = retries
        self.user_agent = user_agent
        self.client = client or httpx.Client(
            timeout=httpx.Timeout(timeout_s),
            follow_redirects=False,
            headers={"User-Agent": user_agent},
        )
        self.limiter = limiter or TokenBucketRateLimiter(rate_per_s=rate_per_s)
        self.sleep_fn = sleep_fn or time.sleep

    def _validate_host(self, url: str) -> None:
        parsed = urlparse(url)
        host = parsed.netloc.lower().split(":")[0]
        if host not in ALLOWLISTED_HOSTS:
            raise RegistryHttpError(
                f"Host '{host}' is not allow-listed. Allowed: {sorted(ALLOWLISTED_HOSTS)}"
            )

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        """Perform GET request with host allow-list validation, rate limiting, and retries."""
        self._validate_host(url)

        headers = dict(kwargs.pop("headers", {}))
        if "User-Agent" not in headers and "user-agent" not in headers:
            headers["User-Agent"] = self.user_agent

        attempts = 0
        current_url = url

        while True:
            self.limiter.acquire()
            attempts += 1

            error_reason: str | None = None
            retry_delay: float | None = None

            try:
                resp = self.client.get(current_url, headers=headers, **kwargs)

                # Check for redirects
                if resp.status_code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("Location")
                    if not loc:
                        raise RegistryHttpError("Redirect response missing Location header")
                    target = urljoin(current_url, loc)
                    parsed_target = urlparse(target)
                    target_host = parsed_target.netloc.lower().split(":")[0]
                    if target_host not in ALLOWLISTED_HOSTS:
                        raise RegistryHttpError(
                            f"Redirect host '{target_host}' is not allow-listed"
                        )
                    current_url = target
                    continue

                if resp.status_code == 429:
                    error_reason = f"HTTP 429 Too Many Requests from {current_url}"
                    retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                    if retry_after is not None:
                        if retry_after > _MAX_RETRY_AFTER_S:
                            raise RegistryHttpError(
                                f"{error_reason}: Retry-After ({retry_after:.1f}s) exceeds limit "
                                f"({_MAX_RETRY_AFTER_S}s)"
                            )
                        retry_delay = retry_after
                    else:
                        retry_delay = 0.5 if attempts == 1 else 1.0

                elif resp.status_code >= 500:
                    error_reason = f"HTTP {resp.status_code} server error from {current_url}"
                    retry_delay = 0.5 if attempts == 1 else 1.0

                else:
                    # 2xx, 404, or other client errors are valid outcomes returned to caller
                    return resp

            except httpx.TimeoutException as exc:
                error_reason = f"Request timed out for {current_url}: {exc}"
                retry_delay = 0.5 if attempts == 1 else 1.0
            except httpx.NetworkError as exc:
                error_reason = f"Network error connecting to {current_url}: {exc}"
                retry_delay = 0.5 if attempts == 1 else 1.0

            # Check if retry should occur
            if attempts <= self.retries:
                if retry_delay is not None:
                    self.sleep_fn(retry_delay)
                continue

            raise RegistryHttpError(
                f"Registry request failed after {attempts} attempts: {error_reason}"
            )
