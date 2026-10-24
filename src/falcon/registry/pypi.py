"""PyPI registry adapter per TRD §6.2, FR-04, AC-04.1."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement

from falcon.domain.errors import InvalidIdentifier
from falcon.domain.types import Ecosystem, PackageMetadata, RegistryResult, Resolution
from falcon.normalize import normalize_name, validate_identifier
from falcon.registry.base import RegistryAdapter
from falcon.registry.http import RegistryHttpClient, RegistryHttpError

_PYPI_BASE_URL = "https://pypi.org/pypi"


def _parse_iso_utc(date_str: str) -> datetime | None:
    try:
        clean = date_str.replace("Z", "+00:00")
        dt = datetime.fromisoformat(clean)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _has_repo_url(info: dict[str, Any]) -> bool:
    urls: list[str] = []
    project_urls = info.get("project_urls")
    if isinstance(project_urls, dict):
        for k, v in project_urls.items():
            if isinstance(v, str):
                urls.append(v)
                k_lower = k.lower()
                if any(x in k_lower for x in ("source", "repo", "code", "github", "gitlab")):
                    return True

    home_page = info.get("home_page")
    if isinstance(home_page, str):
        urls.append(home_page)

    for u in urls:
        u_lower = u.lower()
        if any(h in u_lower for h in ("github.com", "gitlab.com", "bitbucket.org", "git.")):
            return True

    return False


def _extract_dependencies(requires_dist: list[str] | None) -> list[str] | None:
    if requires_dist is None:
        return None

    deps: list[str] = []
    seen: set[str] = set()

    for item in requires_dist:
        if not isinstance(item, str) or not item.strip():
            continue
        try:
            req = Requirement(item)
            norm = normalize_name(req.name, Ecosystem.PYPI)
            if norm not in seen:
                seen.add(norm)
                deps.append(norm)
        except (InvalidRequirement, InvalidIdentifier):
            # Fallback simple split on whitespace or comparison operators
            name_part = item.split(";")[0].split()[0]
            for op in ("<", ">", "=", "!", "~"):
                name_part = name_part.split(op)[0]
            try:
                norm = normalize_name(name_part.strip(), Ecosystem.PYPI)
                if norm not in seen:
                    seen.add(norm)
                    deps.append(norm)
            except Exception:
                continue

    return deps


def _extract_maintainers(info: dict[str, Any]) -> list[str] | None:
    maintainers: list[str] = []
    seen: set[str] = set()

    for key in ("maintainer", "author"):
        val = info.get(key)
        if isinstance(val, str) and val.strip():
            # Could be comma-separated list of names
            parts = [p.strip().lower() for p in val.split(",") if p.strip()]
            for p in parts:
                if p not in seen:
                    seen.add(p)
                    maintainers.append(p)

    return maintainers if maintainers else None


class PyPIRegistryAdapter(RegistryAdapter):
    """Adapter for verifying Python packages on PyPI (PEP 503 / JSON API)."""

    ecosystem: Ecosystem = Ecosystem.PYPI

    def __init__(self, http_client: RegistryHttpClient | None = None) -> None:
        self.http_client = http_client or RegistryHttpClient()

    def normalize(self, raw: str) -> str:
        return normalize_name(raw, Ecosystem.PYPI)

    def validate(self, normalized: str) -> None:
        validate_identifier(normalized, Ecosystem.PYPI)

    def lookup(self, normalized: str, *, bypass_cache: bool = False) -> RegistryResult:
        """Look up package on PyPI.

        Raises InvalidIdentifier if normalized name is invalid, without network call (AC-03.3).
        """
        self.validate(normalized)
        now = datetime.now(timezone.utc)
        url = f"{_PYPI_BASE_URL}/{normalized}/json"

        try:
            resp = self.http_client.get(url)
        except RegistryHttpError as exc:
            return RegistryResult(
                resolution=Resolution.UNAVAILABLE,
                metadata=None,
                fetched_at=now,
                from_cache=False,
                error=str(exc),
            )

        if resp.status_code == 404:
            return RegistryResult(
                resolution=Resolution.NOT_FOUND,
                metadata=None,
                fetched_at=now,
                from_cache=False,
                error=None,
            )

        if resp.status_code != 200:
            return RegistryResult(
                resolution=Resolution.UNAVAILABLE,
                metadata=None,
                fetched_at=now,
                from_cache=False,
                error=f"Unexpected HTTP status {resp.status_code}",
            )

        data = resp.json()
        info = data.get("info", {})
        releases = data.get("releases", {})

        # Collect all upload times across all files in all releases
        upload_times: list[datetime] = []
        if isinstance(releases, dict):
            for file_list in releases.values():
                if isinstance(file_list, list):
                    for file_info in file_list:
                        if isinstance(file_info, dict):
                            ts_str = file_info.get("upload_time_iso_8601") or file_info.get(
                                "upload_time"
                            )
                            if isinstance(ts_str, str):
                                dt = _parse_iso_utc(ts_str)
                                if dt is not None:
                                    upload_times.append(dt)

        first_release_at = min(upload_times) if upload_times else None
        latest_release_at = max(upload_times) if upload_times else None
        release_count = len(releases) if isinstance(releases, dict) else None

        metadata = PackageMetadata(
            name=normalized,
            first_release_at=first_release_at,
            latest_release_at=latest_release_at,
            release_count=release_count,
            maintainers=_extract_maintainers(info),
            downloads_last_month=None,
            dependents_count=None,
            dependency_names=_extract_dependencies(info.get("requires_dist")),
            summary=info.get("summary"),
            has_repo_url=_has_repo_url(info),
            payload_truncated=False,
        )

        return RegistryResult(
            resolution=Resolution.RESOLVES,
            metadata=metadata,
            fetched_at=now,
            from_cache=False,
            error=None,
        )
