"""Package metadata enrichment per TRD §6.2, A20, A30, NFR-08."""
from __future__ import annotations

from typing import Protocol
from urllib.parse import quote

from falcon.domain.types import Ecosystem, PackageMetadata
from falcon.registry.http import RegistryHttpClient, RegistryHttpError

_NPM_DOWNLOADS_BASE = "https://api.npmjs.org/downloads/point/last-month"


class DependentsProvider(Protocol):
    """Protocol for providers estimating reverse dependency counts."""

    def get_dependents_count(self, ecosystem: Ecosystem, name: str) -> int | None:
        ...


class NullDependentsProvider:
    """Default DependentsProvider per A30 returning None (no verified endpoint in MVP)."""

    def get_dependents_count(self, ecosystem: Ecosystem, name: str) -> int | None:
        return None


def fetch_npm_downloads(http_client: RegistryHttpClient, name: str) -> int | None:
    """Fetch 30-day download count from api.npmjs.org (TRD §6.2).

    Returns None on 404, network error, or unexpected payload (graceful degradation).
    """
    # For scoped packages (@scope/pkg), encode name
    encoded_name = quote(name, safe="@")
    url = f"{_NPM_DOWNLOADS_BASE}/{encoded_name}"
    try:
        resp = http_client.get(url)
        if resp.status_code == 200:
            data = resp.json()
            val = data.get("downloads")
            if val is not None:
                return int(val)
    except (RegistryHttpError, Exception):
        pass
    return None


def fetch_pypi_downloads(
    http_client: RegistryHttpClient, name: str, stats_url: str | None = None
) -> int | None:
    """Fetch PyPI download stats if an optional stats endpoint is configured, else None."""
    if not stats_url:
        return None
    try:
        url = f"{stats_url.rstrip('/')}/{quote(name)}"
        resp = http_client.get(url)
        if resp.status_code == 200:
            data = resp.json()
            val = data.get("downloads")
            if val is not None:
                return int(val)
    except (RegistryHttpError, Exception):
        pass
    return None


def enrich_package_metadata(
    metadata: PackageMetadata,
    ecosystem: Ecosystem,
    http_client: RegistryHttpClient,
    dependents_provider: DependentsProvider | None = None,
    pypi_stats_url: str | None = None,
) -> PackageMetadata:
    """Enrich PackageMetadata with optional downloads and reverse dependents count.

    Invariants:
    - Failure never counts as malicious or changes resolution (NFR-08).
    - Missing signals remain None.
    """
    provider = dependents_provider or NullDependentsProvider()
    metadata.dependents_count = provider.get_dependents_count(ecosystem, metadata.name)

    if ecosystem == Ecosystem.NPM:
        metadata.downloads_last_month = fetch_npm_downloads(http_client, metadata.name)
    elif ecosystem == Ecosystem.PYPI:
        metadata.downloads_last_month = fetch_pypi_downloads(
            http_client, metadata.name, stats_url=pypi_stats_url
        )

    return metadata
