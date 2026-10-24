"""Registry caching layer per TRD §6.2, BACKEND_SCHEMA §4, AC-04.2, AC-04.3."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import Engine

from falcon.domain.types import Ecosystem, PackageMetadata, RegistryResult, Resolution
from falcon.registry.base import RegistryAdapter
from falcon.storage.queries import read_registry_cache
from falcon.storage.repositories import PackagesRepository, RegistryCacheRepository


def _dt_to_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    utc_dt = dt.astimezone(timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_to_dt(iso_str: str | None) -> datetime | None:
    if not iso_str:
        return None
    try:
        clean = iso_str.replace("Z", "+00:00")
        dt = datetime.fromisoformat(clean)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def _now_utc_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class CachedRegistryAdapter(RegistryAdapter):
    """Decorator that adds caching to any RegistryAdapter per TRD §6.2."""

    def __init__(
        self,
        inner: RegistryAdapter,
        engine: Engine,
        ttl_resolves_h: int = 24,
        ttl_not_found_h: int = 1,
    ) -> None:
        self.inner = inner
        self.engine = engine
        self.ecosystem: Ecosystem = inner.ecosystem
        self.ttl_resolves_h = ttl_resolves_h
        self.ttl_not_found_h = ttl_not_found_h
        self.cache_repo = RegistryCacheRepository(engine)
        self.pkg_repo = PackagesRepository(engine)

    def normalize(self, raw: str) -> str:
        return self.inner.normalize(raw)

    def validate(self, normalized: str) -> None:
        self.inner.validate(normalized)

    def lookup(self, normalized: str, *, bypass_cache: bool = False) -> RegistryResult:
        """Look up package using cache when valid, falling back to inner adapter.

        Invariants:
        - If normalized is invalid, raises InvalidIdentifier before any
          cache/network call (AC-03.3).
        - If cache hit inside TTL and not bypass_cache, makes zero HTTP requests (AC-04.2).
        - Unavailable results are NEVER written to the cache (AC-04.3).
        """
        self.validate(normalized)
        now_dt = datetime.now(timezone.utc)
        now_iso = _dt_to_iso(now_dt) or _now_utc_str()

        # 1. Cache read (unless bypassed)
        if not bypass_cache:
            cache_row = read_registry_cache(
                self.engine, self.ecosystem.value, normalized, now_iso
            )
            if cache_row is not None:
                fetched_at_dt = _iso_to_dt(cache_row.fetched_at) or now_dt
                if cache_row.resolution == "resolves" and cache_row.package_id is not None:
                    pkg = self.pkg_repo.get_by_id(cache_row.package_id)
                    if pkg is not None:
                        maintainers = self.pkg_repo.get_maintainers(pkg.id)
                        deps = self.pkg_repo.get_dependencies(pkg.id)

                        metadata = PackageMetadata(
                            name=pkg.name,
                            first_release_at=_iso_to_dt(pkg.first_release_at),
                            latest_release_at=_iso_to_dt(pkg.latest_release_at),
                            release_count=pkg.release_count,
                            maintainers=maintainers if maintainers else None,
                            downloads_last_month=pkg.downloads_last_month,
                            dependents_count=pkg.dependents_count,
                            dependency_names=deps if deps else None,
                            summary=pkg.summary,
                            has_repo_url=bool(pkg.has_repo_url)
                            if pkg.has_repo_url is not None
                            else None,
                            payload_truncated=bool(pkg.payload_truncated),
                        )
                        return RegistryResult(
                            resolution=Resolution.RESOLVES,
                            metadata=metadata,
                            fetched_at=fetched_at_dt,
                            from_cache=True,
                            error=None,
                        )

                elif cache_row.resolution == "not_found":
                    return RegistryResult(
                        resolution=Resolution.NOT_FOUND,
                        metadata=None,
                        fetched_at=fetched_at_dt,
                        from_cache=True,
                        error=None,
                    )

        # 2. Live lookup via inner adapter
        result = self.inner.lookup(normalized, bypass_cache=bypass_cache)

        # 3. Write outcome to cache
        # CRITICAL INVARIANT: unavailable is NEVER cached (AC-04.3)
        if result.resolution == Resolution.UNAVAILABLE:
            return result

        result_fetched_iso = _dt_to_iso(result.fetched_at) or now_iso

        if result.resolution == Resolution.RESOLVES and result.metadata is not None:
            # Upsert package and related tables
            has_repo_val: int | None = None
            if result.metadata.has_repo_url is True:
                has_repo_val = 1
            elif result.metadata.has_repo_url is False:
                has_repo_val = 0

            pkg_row = self.pkg_repo.upsert(
                ecosystem=self.ecosystem.value,
                name=normalized,
                first_release_at=_dt_to_iso(result.metadata.first_release_at),
                latest_release_at=_dt_to_iso(result.metadata.latest_release_at),
                release_count=result.metadata.release_count,
                downloads_last_month=result.metadata.downloads_last_month,
                dependents_count=result.metadata.dependents_count,
                summary=result.metadata.summary,
                has_repo_url=has_repo_val,
                payload_truncated=1 if result.metadata.payload_truncated else 0,
                fetched_at=result_fetched_iso,
            )

            if result.metadata.maintainers is not None:
                self.pkg_repo.set_maintainers(
                    pkg_row.id, self.ecosystem.value, result.metadata.maintainers
                )
            if result.metadata.dependency_names is not None:
                self.pkg_repo.set_dependencies(pkg_row.id, result.metadata.dependency_names)

            expires_dt = result.fetched_at + timedelta(hours=self.ttl_resolves_h)
            self.cache_repo.upsert(
                ecosystem=self.ecosystem.value,
                normalized_name=normalized,
                resolution="resolves",
                package_id=pkg_row.id,
                http_status=200,
                fetched_at=result_fetched_iso,
                expires_at=_dt_to_iso(expires_dt) or _now_utc_str(),
            )

        elif result.resolution == Resolution.NOT_FOUND:
            expires_dt = result.fetched_at + timedelta(hours=self.ttl_not_found_h)
            self.cache_repo.upsert(
                ecosystem=self.ecosystem.value,
                normalized_name=normalized,
                resolution="not_found",
                package_id=None,
                http_status=404,
                fetched_at=result_fetched_iso,
                expires_at=_dt_to_iso(expires_dt) or _now_utc_str(),
            )

        return result
