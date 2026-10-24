"""Tests for registry HTTP client (TRD §6.2, A5)."""
import httpx
import pytest
import respx

from falcon.registry.http import (
    ALLOWLISTED_HOSTS,
    RegistryHttpClient,
    RegistryHttpError,
    TokenBucketRateLimiter,
)


class TestTokenBucketRateLimiter:
    def test_burst_within_capacity(self) -> None:
        current_time = 100.0

        def fake_clock() -> float:
            return current_time

        sleeps: list[float] = []

        def fake_sleep(duration: float) -> None:
            nonlocal current_time
            sleeps.append(duration)
            current_time += duration

        limiter = TokenBucketRateLimiter(
            rate_per_s=5.0, capacity=5.0, clock=fake_clock, sleep_fn=fake_sleep
        )

        # 5 requests should proceed immediately without sleeping
        for _ in range(5):
            limiter.acquire()
        assert len(sleeps) == 0

        # 6th request requires 0.2s of sleep
        limiter.acquire()
        assert len(sleeps) == 1
        assert pytest.approx(sleeps[0], rel=1e-2) == 0.2


class TestRegistryHttpClient:
    @respx.mock
    def test_successful_request_with_headers(self) -> None:
        route = respx.get("https://pypi.org/pypi/requests/json").mock(
            return_value=httpx.Response(200, json={"info": {"name": "requests"}})
        )

        client = RegistryHttpClient()
        resp = client.get("https://pypi.org/pypi/requests/json")

        assert resp.status_code == 200
        assert route.called
        sent_req = route.calls[0].request
        user_agent = sent_req.headers.get("user-agent", "")
        assert "falcon/" in user_agent
        assert "(research project)" in user_agent

    def test_reject_untrusted_host_without_network_call(self) -> None:
        client = RegistryHttpClient()
        with pytest.raises(RegistryHttpError, match="not allow-listed"):
            client.get("https://evil.com/package")

    @respx.mock
    def test_reject_redirect_to_untrusted_host(self) -> None:
        respx.get("https://pypi.org/pypi/redirect/json").mock(
            return_value=httpx.Response(302, headers={"Location": "https://evil.com/payload"})
        )

        client = RegistryHttpClient()
        with pytest.raises(RegistryHttpError, match="Redirect.*not allow-listed"):
            client.get("https://pypi.org/pypi/redirect/json")

    @respx.mock
    def test_retry_on_500_success_on_second_attempt(self) -> None:
        sleeps: list[float] = []
        route = respx.get("https://pypi.org/pypi/flaky/json")
        route.side_effect = [
            httpx.Response(500),
            httpx.Response(200, json={"info": {"name": "flaky"}}),
        ]

        client = RegistryHttpClient(
            retries=2,
            sleep_fn=lambda d: sleeps.append(d),
        )
        resp = client.get("https://pypi.org/pypi/flaky/json")
        assert resp.status_code == 200
        assert route.call_count == 2
        assert len(sleeps) == 1
        assert sleeps[0] >= 0.5

    @respx.mock
    def test_retries_exhausted_on_503(self) -> None:
        route = respx.get("https://pypi.org/pypi/down/json").mock(
            return_value=httpx.Response(503)
        )

        client = RegistryHttpClient(
            retries=2,
            sleep_fn=lambda _: None,
        )
        with pytest.raises(RegistryHttpError, match="503"):
            client.get("https://pypi.org/pypi/down/json")
        assert route.call_count == 3  # initial + 2 retries

    @respx.mock
    def test_retry_after_under_2_seconds_honoured(self) -> None:
        sleeps: list[float] = []
        route = respx.get("https://pypi.org/pypi/rate-limited/json")
        route.side_effect = [
            httpx.Response(429, headers={"Retry-After": "1.5"}),
            httpx.Response(200, json={"ok": True}),
        ]

        client = RegistryHttpClient(
            retries=2,
            sleep_fn=lambda d: sleeps.append(d),
        )
        resp = client.get("https://pypi.org/pypi/rate-limited/json")
        assert resp.status_code == 200
        assert route.call_count == 2
        assert len(sleeps) == 1
        assert pytest.approx(sleeps[0], rel=1e-2) == 1.5

    @respx.mock
    def test_retry_after_over_2_seconds_aborts_immediately(self) -> None:
        route = respx.get("https://pypi.org/pypi/too-long/json").mock(
            return_value=httpx.Response(429, headers={"Retry-After": "10"})
        )

        client = RegistryHttpClient(
            retries=2,
            sleep_fn=lambda _: None,
        )
        with pytest.raises(RegistryHttpError, match="exceeds limit"):
            client.get("https://pypi.org/pypi/too-long/json")
        # Should not retry when Retry-After > 2s
        assert route.call_count == 1

    @respx.mock
    def test_retry_on_timeout(self) -> None:
        route = respx.get("https://pypi.org/pypi/slow/json")
        route.side_effect = [
            httpx.ReadTimeout("Connection timed out"),
            httpx.Response(200, json={"ok": True}),
        ]

        client = RegistryHttpClient(
            retries=2,
            sleep_fn=lambda _: None,
        )
        resp = client.get("https://pypi.org/pypi/slow/json")
        assert resp.status_code == 200
        assert route.call_count == 2

    def test_allowlisted_hosts_constant(self) -> None:
        assert "pypi.org" in ALLOWLISTED_HOSTS
        assert "registry.npmjs.org" in ALLOWLISTED_HOSTS
        assert "api.npmjs.org" in ALLOWLISTED_HOSTS
