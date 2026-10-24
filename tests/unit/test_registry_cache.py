"""Tests for registry caching layer (TRD §6.2, A5, AC-04.2, AC-04.3)."""
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import Engine

from falcon.domain.types import Resolution
from falcon.registry.cache import CachedRegistryAdapter
from falcon.registry.pypi import PyPIRegistryAdapter
from falcon.storage.db import get_engine, run_migrations
from falcon.storage.repositories import RegistryCacheRepository


@pytest.fixture
def db_engine(tmp_path: Path) -> Engine:
    db_file = tmp_path / "cache_test.db"
    engine = get_engine(db_file)
    run_migrations(engine)
    return engine


class TestRegistryCache:
    @respx.mock
    def test_resolves_cached_and_second_call_makes_zero_requests(
        self, db_engine: Engine
    ) -> None:
        """AC-04.2: Second identical check inside TTL performs zero HTTP requests."""
        payload = {
            "info": {
                "name": "requests",
                "version": "2.31.0",
                "summary": "HTTP library",
                "author": "Kenneth Reitz",
                "maintainer": "Nate Prewitt",
                "project_urls": {"Source": "https://github.com/psf/requests"},
                "requires_dist": ["urllib3<3,>=1.21.1", "certifi>=2017.4.17"],
            },
            "releases": {
                "2.31.0": [{"upload_time_iso_8601": "2023-05-22T16:00:00Z"}],
            },
        }

        route = respx.get("https://pypi.org/pypi/requests/json").mock(
            return_value=httpx.Response(200, json=payload)
        )

        inner_adapter = PyPIRegistryAdapter()
        cached_adapter = CachedRegistryAdapter(inner_adapter, db_engine)

        # First call -> live lookup
        res1 = cached_adapter.lookup("requests")
        assert res1.resolution == Resolution.RESOLVES
        assert res1.from_cache is False
        assert res1.metadata is not None
        assert res1.metadata.name == "requests"
        assert route.call_count == 1

        # Second call -> cache hit (zero HTTP requests)
        res2 = cached_adapter.lookup("requests")
        assert res2.resolution == Resolution.RESOLVES
        assert res2.from_cache is True
        assert res2.metadata is not None
        assert res2.metadata.name == "requests"
        assert res2.metadata.summary == "HTTP library"
        assert res2.metadata.has_repo_url is True
        assert set(res2.metadata.maintainers or []) == {"kenneth reitz", "nate prewitt"}
        assert set(res2.metadata.dependency_names or []) == {"urllib3", "certifi"}

        # HTTP request count remains 1!
        assert route.call_count == 1

    @respx.mock
    def test_not_found_cached_and_second_call_makes_zero_requests(
        self, db_engine: Engine
    ) -> None:
        route = respx.get("https://pypi.org/pypi/missing-pkg/json").mock(
            return_value=httpx.Response(404)
        )

        inner_adapter = PyPIRegistryAdapter()
        cached_adapter = CachedRegistryAdapter(inner_adapter, db_engine)

        res1 = cached_adapter.lookup("missing-pkg")
        assert res1.resolution == Resolution.NOT_FOUND
        assert res1.from_cache is False
        assert route.call_count == 1

        res2 = cached_adapter.lookup("missing-pkg")
        assert res2.resolution == Resolution.NOT_FOUND
        assert res2.from_cache is True
        assert route.call_count == 1

    @respx.mock
    def test_unavailable_is_never_cached(self, db_engine: Engine) -> None:
        """AC-04.3: unavailable results are never written to the cache."""
        route = respx.get("https://pypi.org/pypi/down-pkg/json").mock(
            return_value=httpx.Response(500)
        )

        inner_adapter = PyPIRegistryAdapter()
        cached_adapter = CachedRegistryAdapter(inner_adapter, db_engine)

        res = cached_adapter.lookup("down-pkg")
        assert res.resolution == Resolution.UNAVAILABLE
        assert res.from_cache is False
        assert route.call_count == 3  # initial + 2 retries

        # Verify nothing in registry_cache table
        cache_repo = RegistryCacheRepository(db_engine)
        cached_row = cache_repo.get("pypi", "down-pkg")
        assert cached_row is None

    @respx.mock
    def test_bypass_cache_flag_skips_read(self, db_engine: Engine) -> None:
        payload = {"info": {"name": "requests"}, "releases": {}}
        route = respx.get("https://pypi.org/pypi/requests/json").mock(
            return_value=httpx.Response(200, json=payload)
        )

        inner_adapter = PyPIRegistryAdapter()
        cached_adapter = CachedRegistryAdapter(inner_adapter, db_engine)

        # First call populates cache
        cached_adapter.lookup("requests")
        assert route.call_count == 1

        # Second call with bypass_cache=True forces network request
        res = cached_adapter.lookup("requests", bypass_cache=True)
        assert res.from_cache is False
        assert route.call_count == 2
