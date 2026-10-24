"""Tests for registry enrichment (TRD §6.2, A30, NFR-08)."""
import httpx
import respx

from falcon.domain.types import Ecosystem, PackageMetadata
from falcon.registry.enrichment import (
    NullDependentsProvider,
    enrich_package_metadata,
    fetch_npm_downloads,
    fetch_pypi_downloads,
)
from falcon.registry.http import RegistryHttpClient


class TestRegistryEnrichment:
    @respx.mock
    def test_npm_downloads_success(self) -> None:
        respx.get("https://api.npmjs.org/downloads/point/last-month/express").mock(
            return_value=httpx.Response(200, json={"downloads": 15000000, "package": "express"})
        )

        client = RegistryHttpClient()
        downloads = fetch_npm_downloads(client, "express")
        assert downloads == 15000000

    @respx.mock
    def test_npm_downloads_failure_returns_none_gracefully(self) -> None:
        respx.get("https://api.npmjs.org/downloads/point/last-month/error-pkg").mock(
            return_value=httpx.Response(404)
        )

        client = RegistryHttpClient()
        downloads = fetch_npm_downloads(client, "error-pkg")
        assert downloads is None

    def test_pypi_downloads_unconfigured_returns_none(self) -> None:
        client = RegistryHttpClient()
        downloads = fetch_pypi_downloads(client, "requests")
        assert downloads is None

    def test_null_dependents_provider_returns_none(self) -> None:
        provider = NullDependentsProvider()
        assert provider.get_dependents_count(Ecosystem.PYPI, "requests") is None
        assert provider.get_dependents_count(Ecosystem.NPM, "express") is None

    @respx.mock
    def test_enrich_package_metadata_updates_fields(self) -> None:
        respx.get("https://api.npmjs.org/downloads/point/last-month/express").mock(
            return_value=httpx.Response(200, json={"downloads": 25000000})
        )

        client = RegistryHttpClient()
        meta = PackageMetadata(name="express")
        enriched = enrich_package_metadata(
            metadata=meta,
            ecosystem=Ecosystem.NPM,
            http_client=client,
            dependents_provider=NullDependentsProvider(),
        )

        assert enriched.downloads_last_month == 25000000
        assert enriched.dependents_count is None
