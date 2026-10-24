"""Tests for PyPI and npm registry adapters (TRD §6.2, FR-04, AC-04.1)."""
from datetime import timezone

import httpx
import pytest
import respx

from falcon.domain.errors import InvalidIdentifier
from falcon.domain.types import Ecosystem, Resolution
from falcon.registry.npm import NpmRegistryAdapter
from falcon.registry.pypi import PyPIRegistryAdapter


class TestPyPIRegistryAdapter:
    @respx.mock
    def test_pypi_200_resolves_and_extracts_metadata(self) -> None:
        pypi_payload = {
            "info": {
                "name": "requests",
                "version": "2.31.0",
                "summary": "Python HTTP for Humans.",
                "author": "Kenneth Reitz",
                "maintainer": "Nate Prewitt",
                "home_page": "https://requests.readthedocs.io",
                "project_urls": {
                    "Source": "https://github.com/psf/requests",
                    "Documentation": "https://requests.readthedocs.io",
                },
                "requires_dist": [
                    "charset-normalizer<4,>=2",
                    "idna<4,>=2.5",
                    "urllib3<3,>=1.21.1",
                    'certifi>=2017.4.17; extra == "security"',
                ],
            },
            "releases": {
                "0.2.0": [
                    {
                        "upload_time_iso_8601": "2011-02-14T01:00:00Z",
                    }
                ],
                "2.31.0": [
                    {
                        "upload_time_iso_8601": "2023-05-22T16:00:00Z",
                    }
                ],
            },
        }

        respx.get("https://pypi.org/pypi/requests/json").mock(
            return_value=httpx.Response(200, json=pypi_payload)
        )

        adapter = PyPIRegistryAdapter()
        assert adapter.ecosystem == Ecosystem.PYPI
        assert adapter.normalize("Requests") == "requests"

        result = adapter.lookup("requests")
        assert result.resolution == Resolution.RESOLVES
        assert result.metadata is not None
        assert result.metadata.name == "requests"
        assert result.metadata.summary == "Python HTTP for Humans."
        assert result.metadata.release_count == 2
        assert result.metadata.has_repo_url is True
        assert result.metadata.payload_truncated is False

        # First and latest release timestamps
        assert result.metadata.first_release_at is not None
        assert result.metadata.first_release_at.year == 2011
        assert result.metadata.first_release_at.tzinfo == timezone.utc
        assert result.metadata.latest_release_at is not None
        assert result.metadata.latest_release_at.year == 2023

        # Maintainers
        assert result.metadata.maintainers is not None
        assert "kenneth reitz" in result.metadata.maintainers
        assert "nate prewitt" in result.metadata.maintainers

        # Dependencies (normalized, extras stripped)
        assert result.metadata.dependency_names is not None
        assert "charset-normalizer" in result.metadata.dependency_names
        assert "idna" in result.metadata.dependency_names
        assert "urllib3" in result.metadata.dependency_names
        assert "certifi" in result.metadata.dependency_names

    @respx.mock
    def test_pypi_404_not_found(self) -> None:
        respx.get("https://pypi.org/pypi/non-existent-pkg/json").mock(
            return_value=httpx.Response(404)
        )

        adapter = PyPIRegistryAdapter()
        result = adapter.lookup("non-existent-pkg")
        assert result.resolution == Resolution.NOT_FOUND
        assert result.metadata is None
        assert result.error is None

    @respx.mock
    def test_pypi_500_unavailable(self) -> None:
        respx.get("https://pypi.org/pypi/error-pkg/json").mock(
            return_value=httpx.Response(500)
        )

        adapter = PyPIRegistryAdapter()
        result = adapter.lookup("error-pkg")
        assert result.resolution == Resolution.UNAVAILABLE
        assert result.metadata is None
        assert result.error is not None

    def test_pypi_invalid_identifier_triggers_no_network_call(self) -> None:
        adapter = PyPIRegistryAdapter()
        with pytest.raises(InvalidIdentifier):
            adapter.lookup("invalid/pkg")


class TestNpmRegistryAdapter:
    @respx.mock
    def test_npm_200_resolves_and_extracts_metadata(self) -> None:
        npm_payload = {
            "name": "express",
            "description": "Fast, unopinionated, minimalist web framework",
            "time": {
                "created": "2010-12-29T19:38:25.450Z",
                "modified": "2024-03-01T12:00:00.000Z",
                "0.1.0": "2010-12-29T19:38:25.450Z",
                "4.18.2": "2022-10-08T22:00:00.000Z",
            },
            "maintainers": [
                {"name": "dougwilson", "email": "doug@something.com"},
                {"name": "wesleytodd", "email": "wes@something.com"},
            ],
            "repository": {
                "type": "git",
                "url": "git+https://github.com/expressjs/express.git",
            },
            "dist-tags": {"latest": "4.18.2"},
            "versions": {
                "4.18.2": {
                    "dependencies": {
                        "accepts": "~1.3.8",
                        "array-flatten": "1.1.1",
                    }
                }
            },
        }

        route = respx.get("https://registry.npmjs.org/express").mock(
            return_value=httpx.Response(200, json=npm_payload)
        )

        adapter = NpmRegistryAdapter()
        assert adapter.ecosystem == Ecosystem.NPM
        result = adapter.lookup("express")

        assert route.called
        assert result.resolution == Resolution.RESOLVES
        assert result.metadata is not None
        assert result.metadata.name == "express"
        assert result.metadata.summary == "Fast, unopinionated, minimalist web framework"
        assert result.metadata.has_repo_url is True
        assert result.metadata.release_count == 2
        assert result.metadata.payload_truncated is False

        # Maintainers
        assert result.metadata.maintainers == ["dougwilson", "wesleytodd"]

        # Dependencies
        assert result.metadata.dependency_names == ["accepts", "array-flatten"]

        # Dates
        assert result.metadata.first_release_at is not None
        assert result.metadata.first_release_at.year == 2010
        assert result.metadata.latest_release_at is not None
        assert result.metadata.latest_release_at.year == 2024

    @respx.mock
    def test_npm_scoped_name_url_encoding(self) -> None:
        route = respx.get("https://registry.npmjs.org/@scope%2Fpkg").mock(
            return_value=httpx.Response(
                200,
                json={
                    "name": "@scope/pkg",
                    "time": {"created": "2022-01-01T00:00:00.000Z"},
                },
            )
        )

        adapter = NpmRegistryAdapter()
        result = adapter.lookup("@scope/pkg")

        assert route.called
        assert result.resolution == Resolution.RESOLVES
        assert result.metadata is not None
        assert result.metadata.name == "@scope/pkg"

    @respx.mock
    def test_npm_20mb_payload_truncated(self) -> None:
        # Mock response with Content-Length exceeding 20 MB (20 * 1024 * 1024 = 20971520 bytes)
        respx.get("https://registry.npmjs.org/huge-pkg").mock(
            return_value=httpx.Response(
                200,
                headers={"Content-Length": "25000000"},
                json={"name": "huge-pkg"},
            )
        )

        adapter = NpmRegistryAdapter()
        result = adapter.lookup("huge-pkg")

        assert result.resolution == Resolution.RESOLVES
        assert result.metadata is not None
        assert result.metadata.payload_truncated is True
        # Affected fields are None when truncated
        assert result.metadata.maintainers is None
        assert result.metadata.dependency_names is None

    @respx.mock
    def test_npm_404_not_found(self) -> None:
        respx.get("https://registry.npmjs.org/missing-pkg").mock(
            return_value=httpx.Response(404)
        )

        adapter = NpmRegistryAdapter()
        result = adapter.lookup("missing-pkg")
        assert result.resolution == Resolution.NOT_FOUND
        assert result.metadata is None

    @respx.mock
    def test_npm_500_unavailable(self) -> None:
        respx.get("https://registry.npmjs.org/broken-pkg").mock(
            return_value=httpx.Response(500)
        )

        adapter = NpmRegistryAdapter()
        result = adapter.lookup("broken-pkg")
        assert result.resolution == Resolution.UNAVAILABLE
        assert result.metadata is None
        assert result.error is not None
