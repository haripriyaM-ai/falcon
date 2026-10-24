"""npm registry adapter per TRD §6.2, FR-04, AC-04.1."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from falcon.domain.types import Ecosystem, PackageMetadata, RegistryResult, Resolution
from falcon.normalize import normalize_name, validate_identifier
from falcon.registry.base import RegistryAdapter
from falcon.registry.http import RegistryHttpClient, RegistryHttpError

_NPM_BASE_URL = "https://registry.npmjs.org"
_MAX_PAYLOAD_BYTES = 20 * 1024 * 1024  # 20 MB cap (TRD §6.2)


def _parse_iso_utc(date_str: str) -> datetime | None:
    try:
        clean = date_str.replace("Z", "+00:00")
        dt = datetime.fromisoformat(clean)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _encode_npm_package_name(name: str) -> str:
    """Encode npm package name, encoding scoped slash as %2F (TRD §6.2)."""
    if name.startswith("@") and "/" in name:
        scope, pkg = name.split("/", 1)
        return f"{quote(scope)}%2F{quote(pkg)}"
    return quote(name)


def _has_repo_url(data: dict[str, Any]) -> bool:
    repo = data.get("repository")
    url: str | None = None
    if isinstance(repo, dict):
        url = repo.get("url")
    elif isinstance(repo, str):
        url = repo

    if isinstance(url, str) and url.strip():
        u_lower = url.lower()
        if any(h in u_lower for h in ("github.com", "gitlab.com", "bitbucket.org", "git.")):
            return True

    homepage = data.get("homepage")
    if isinstance(homepage, str) and homepage.strip():
        h_lower = homepage.lower()
        if any(h in h_lower for h in ("github.com", "gitlab.com", "bitbucket.org", "git.")):
            return True

    return False


def _extract_dependencies(data: dict[str, Any]) -> list[str] | None:
    dist_tags = data.get("dist-tags")
    versions = data.get("versions")
    if not isinstance(dist_tags, dict) or not isinstance(versions, dict):
        return None

    latest_tag = dist_tags.get("latest")
    if not latest_tag or latest_tag not in versions:
        # If no 'latest' tag, pick the last version key if available
        version_keys = list(versions.keys())
        if not version_keys:
            return None
        latest_tag = version_keys[-1]

    latest_data = versions.get(latest_tag, {})
    if not isinstance(latest_data, dict):
        return None

    raw_deps = latest_data.get("dependencies")
    if not isinstance(raw_deps, dict):
        return []

    deps: list[str] = []
    seen: set[str] = set()
    for dep_name in raw_deps:
        if isinstance(dep_name, str) and dep_name.strip():
            try:
                norm = normalize_name(dep_name.strip(), Ecosystem.NPM)
                if norm not in seen:
                    seen.add(norm)
                    deps.append(norm)
            except Exception:
                continue

    return deps


def _extract_maintainers(data: dict[str, Any]) -> list[str] | None:
    maintainers_list = data.get("maintainers")
    if not isinstance(maintainers_list, list):
        return None

    maintainers: list[str] = []
    seen: set[str] = set()
    for item in maintainers_list:
        if isinstance(item, dict):
            name = item.get("name")
            if isinstance(name, str) and name.strip():
                clean = name.strip().lower()
                if clean not in seen:
                    seen.add(clean)
                    maintainers.append(clean)

    return maintainers if maintainers else None


class NpmRegistryAdapter(RegistryAdapter):
    """Adapter for verifying JavaScript packages on npm."""

    ecosystem: Ecosystem = Ecosystem.NPM

    def __init__(self, http_client: RegistryHttpClient | None = None) -> None:
        self.http_client = http_client or RegistryHttpClient()

    def normalize(self, raw: str) -> str:
        return normalize_name(raw, Ecosystem.NPM)

    def validate(self, normalized: str) -> None:
        validate_identifier(normalized, Ecosystem.NPM)

    def lookup(self, normalized: str, *, bypass_cache: bool = False) -> RegistryResult:
        """Look up package on npm.

        Raises InvalidIdentifier if normalized name is invalid, without network call (AC-03.3).
        """
        self.validate(normalized)
        now = datetime.now(timezone.utc)
        encoded_name = _encode_npm_package_name(normalized)
        url = f"{_NPM_BASE_URL}/{encoded_name}"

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

        # Check 20 MB cap (TRD §6.2)
        content_len_hdr = resp.headers.get("Content-Length")
        is_truncated = False
        if content_len_hdr is not None:
            try:
                if int(content_len_hdr) > _MAX_PAYLOAD_BYTES:
                    is_truncated = True
            except ValueError:
                pass

        if len(resp.content) > _MAX_PAYLOAD_BYTES:
            is_truncated = True

        if is_truncated:
            metadata = PackageMetadata(
                name=normalized,
                payload_truncated=True,
            )
            return RegistryResult(
                resolution=Resolution.RESOLVES,
                metadata=metadata,
                fetched_at=now,
                from_cache=False,
                error=None,
            )

        data = resp.json()
        time_dict = data.get("time", {})

        first_release_at: datetime | None = None
        latest_release_at: datetime | None = None
        release_count: int | None = None

        if isinstance(time_dict, dict):
            created_str = time_dict.get("created")
            if isinstance(created_str, str):
                first_release_at = _parse_iso_utc(created_str)

            modified_str = time_dict.get("modified")
            if isinstance(modified_str, str):
                latest_release_at = _parse_iso_utc(modified_str)

            release_count = len(
                [k for k in time_dict.keys() if k not in ("created", "modified")]
            )

        metadata = PackageMetadata(
            name=normalized,
            first_release_at=first_release_at,
            latest_release_at=latest_release_at,
            release_count=release_count,
            maintainers=_extract_maintainers(data),
            downloads_last_month=None,
            dependents_count=None,
            dependency_names=_extract_dependencies(data),
            summary=data.get("description"),
            has_repo_url=_has_repo_url(data),
            payload_truncated=False,
        )

        return RegistryResult(
            resolution=Resolution.RESOLVES,
            metadata=metadata,
            fetched_at=now,
            from_cache=False,
            error=None,
        )
