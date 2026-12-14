"""Dataset source adapters for TRD §12.1 (A20, A21, A23, A32, A33).

Each source in TRD §12.1 has a dedicated function that verifies runtime
availability. Unreachable or unverified sources are recorded with
``available=False`` and skipped—never replaced with synthetic data.

Verified public URLs (checked 2026-12-01):
- PyPI N2 (popular):
  https://hugovk.dev/top-pypi-packages/top-pypi-packages-30-days.min.json
  (hugovk.github.io redirects here; ~174 KB JSON, top packages by 30-day downloads)
- PyPI N3 (random):
  https://pypi.org/simple/ with Accept: application/vnd.pypi.simple.v1+json
  (PEP 691 JSON index, ~10.4 MB, full project list for uniform random sampling)
- PyPI N4 (recent <= 90 days):
  https://pypi.org/rss/packages.xml
  (PyPI newest packages RSS 2.0 feed; limitation: rolling window of ~40-100
   most recently created packages per fetch, not a full 90-day archive)
- npm N2 (popular):
  https://registry.npmjs.org/-/v1/search  (ranked by popularity=1.0)
  https://api.npmjs.org/downloads/point/last-month
  (Limitation: /-/v1/search requires a 2-64 char `text` parameter and returns 400
   for empty/1-char text and 0 results for unindexed qualifiers like not:insecure;
   broad keyword/topic terms are queried and optionally verified via downloads API)
- npm N3 (random):
  https://replicate.npmjs.com/_all_docs
  (CouchDB _all_docs with startkey/limit sampling across ~4.67M docs; avoids
   downloading the full ~124 MB all-the-package-names dump)
  Fallback: https://cdn.jsdelivr.net/npm/all-the-package-names/names.json
  (Note: GitHub raw nice-registry/all-the-package-names is a Git LFS pointer)
- npm N4 (recent <= 90 days, A33):
  https://replicate.npmjs.com/_changes?descending=true
  (Limitation: npm has no dedicated first-release RSS feed; _changes includes
   updates to existing packages. Filtering rev '1-*' is only a heuristic and
   should be confirmed against registry.npmjs.org/{name} time.created <= 90d,
   otherwise fall back to PyPI-only for N4 per A33)
- Model B evaluation positives (OSV malicious advisories, A23):
  https://storage.googleapis.com/osv-vulnerabilities/{PyPI,npm}/modified_id.csv
  https://api.osv.dev/v1/vulns/{vuln_id}
  (Limitation: removed malicious packages typically lack live registry metadata)
"""
from __future__ import annotations

import csv
import io
import json
import logging
import random
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import quote, urljoin, urlparse

import httpx
from sqlalchemy import Engine

from falcon.data.external_import import (
    VALID_EXTERNAL_SOURCE_KINDS,
    parse_external_file,
    read_staged_records,
)
from falcon.domain.errors import InvalidIdentifier
from falcon.domain.types import Ecosystem
from falcon.normalize import normalize_name

logger = logging.getLogger(__name__)

_USER_AGENT = "falcon/0.1.0 (research project)"

# Verified public URLs (2026-12-01)
PYPI_N2_POPULAR_URL = "https://hugovk.dev/top-pypi-packages/top-pypi-packages-30-days.min.json"
PYPI_N3_RANDOM_URL = "https://pypi.org/simple/"
PYPI_N4_RECENT_URL = "https://pypi.org/rss/packages.xml"

NPM_N2_SEARCH_URL = "https://registry.npmjs.org/-/v1/search"
NPM_N2_DOWNLOADS_URL = "https://api.npmjs.org/downloads/point/last-month"
NPM_N3_ALL_DOCS_URL = "https://replicate.npmjs.com/_all_docs"
NPM_N3_NAMES_FALLBACK_URL = "https://cdn.jsdelivr.net/npm/all-the-package-names/names.json"
NPM_N4_RECENT_URL = "https://replicate.npmjs.com/_changes"
NPM_REGISTRY_URL = "https://registry.npmjs.org"

OSV_MODIFIED_CSV_URL_TEMPLATE = (
    "https://storage.googleapis.com/osv-vulnerabilities/{ecosystem_bucket}/modified_id.csv"
)
OSV_VULN_URL_TEMPLATE = "https://api.osv.dev/v1/vulns/{vuln_id}"

ALLOWED_SOURCE_HOSTS: frozenset[str] = frozenset(
    {
        "hugovk.dev",
        "hugovk.github.io",
        "pypi.org",
        "registry.npmjs.org",
        "api.npmjs.org",
        "replicate.npmjs.com",
        "cdn.jsdelivr.net",
        "storage.googleapis.com",
        "api.osv.dev",
    }
)

_DEFAULT_NPM_SEARCH_TERMS: tuple[str, ...] = (
    "react",
    "express",
    "cli",
    "typescript",
    "eslint",
    "webpack",
    "babel",
    "lodash",
    "http",
    "json",
    "test",
    "async",
    "logger",
    "parser",
    "util",
    "config",
    "stream",
    "crypto",
    "node",
    "types",
)

_NPM_PREFIX_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789@"


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_iso_dt(value: str) -> datetime | None:
    try:
        clean = value.strip().replace("Z", "+00:00")
        dt = datetime.fromisoformat(clean)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


@dataclass(frozen=True)
class SourceCandidate:
    """Normalized candidate record produced by a dataset source (BACKEND_SCHEMA §2.3)."""

    ecosystem: Ecosystem
    normalized_name: str
    role: str
    source_kind: str
    label: int
    collected_at: str
    source_llm_id: int | None = None


@dataclass(frozen=True)
class SourceFetchResult:
    """Outcome of fetching or verifying a single TRD §12.1 dataset source."""

    source_kind: str
    ecosystem: Ecosystem | None
    url: str | None
    available: bool
    candidates: list[SourceCandidate] = field(default_factory=list)
    verified_at: str = field(default_factory=_now_utc)
    error: str | None = None
    limitation: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_config_record(self) -> dict[str, Any]:
        """Serialize source status for dataset_snapshots.config_json."""
        return {
            "source_kind": self.source_kind,
            "ecosystem": self.ecosystem.value if self.ecosystem else None,
            "url": self.url,
            "available": self.available,
            "count": len(self.candidates),
            "verified_at": self.verified_at,
            "error": self.error,
            "limitation": self.limitation,
        }


class SourceHttpError(RuntimeError):
    """Raised when an external dataset source URL cannot be safely fetched."""


class SourceHttpClient:
    """Hardened HTTP client restricted to verified public dataset hosts."""

    def __init__(
        self,
        timeout_s: float = 15.0,
        retries: int = 2,
        client: httpx.Client | None = None,
    ) -> None:
        self.timeout_s = timeout_s
        self.retries = retries
        self.client = client or httpx.Client(
            timeout=httpx.Timeout(timeout_s),
            follow_redirects=False,
            headers={"User-Agent": _USER_AGENT},
        )

    def _validate_host(self, url: str) -> None:
        parsed = urlparse(url)
        if parsed.scheme != "https":
            raise SourceHttpError(f"Only HTTPS URLs are permitted for sources: {url}")
        host = parsed.netloc.lower().split(":")[0]
        if host not in ALLOWED_SOURCE_HOSTS:
            raise SourceHttpError(
                f"Source host '{host}' is not in ALLOWED_SOURCE_HOSTS"
            )

    def get(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        """Execute GET with host allow-list validation, safe redirects, and retries."""
        self._validate_host(url)
        req_headers = {"User-Agent": _USER_AGENT}
        if headers:
            req_headers.update(headers)

        current_url = url
        current_params = params
        redirects_followed = 0
        last_error: str | None = None

        for attempt in range(self.retries + 1):
            try:
                while True:
                    resp = self.client.get(
                        current_url, headers=req_headers, params=current_params
                    )
                    if resp.status_code in (301, 302, 303, 307, 308):
                        redirects_followed += 1
                        if redirects_followed > 5:
                            raise SourceHttpError(f"Too many redirects for {url}")
                        loc = resp.headers.get("Location")
                        if not loc:
                            raise SourceHttpError(
                                f"Redirect without Location header from {current_url}"
                            )
                        target = urljoin(current_url, loc)
                        self._validate_host(target)
                        current_url = target
                        current_params = None
                        continue
                    break

                if resp.status_code in (429, 500, 502, 503, 504):
                    last_error = f"HTTP {resp.status_code} from {current_url}"
                    if attempt < self.retries:
                        continue
                    raise SourceHttpError(last_error)

                if resp.status_code != 200:
                    raise SourceHttpError(
                        f"HTTP {resp.status_code} from {current_url}"
                    )

                return resp
            except (httpx.TimeoutException, httpx.NetworkError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt < self.retries:
                    continue
                raise SourceHttpError(last_error) from exc

        raise SourceHttpError(last_error or f"Failed to fetch {url}")


def _try_normalize(raw: str, ecosystem: Ecosystem) -> str | None:
    try:
        return normalize_name(raw, ecosystem)
    except InvalidIdentifier:
        return None


# =============================================================================
# 1. Primary Positives & N1 Negatives from Own Probe Observations (DB)
# =============================================================================


def fetch_probe_positives(
    engine: Engine,
    *,
    included_sources: Sequence[str] | None = None,
) -> SourceFetchResult:
    """Load candidate positive names (not_found at probe time) from probe_observations.

    Note: Per A31, ``falcon data build`` (P6-T3) performs the mandatory live
    re-verification before freezing positives into a snapshot.
    """
    now = _now_utc()
    candidates: list[SourceCandidate] = []
    seen: set[tuple[str, str]] = set()

    if included_sources is not None and len(included_sources) == 0:
        return SourceFetchResult(
            source_kind="probe",
            ecosystem=None,
            url="sqlite://probe_observations?resolution_at_probe=not_found",
            available=False,
            candidates=[],
            verified_at=now,
            error="No included_sources specified",
            limitation="Requires completed probe runs; positives must still pass A31 freeze check.",
        )

    where_extra = ""
    params: list[Any] = []
    if included_sources is not None:
        placeholders = ",".join("?" for _ in included_sources)
        where_extra = f" AND ls.name IN ({placeholders})"
        params.extend(included_sources)

    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        cursor.execute(
            f"""WITH latest AS (
                    SELECT
                        o.ecosystem,
                        o.normalized_name,
                        o.resolution_at_probe,
                        ROW_NUMBER() OVER (
                            PARTITION BY o.ecosystem, o.normalized_name
                            ORDER BY o.observed_at DESC, o.id DESC
                        ) AS rn
                    FROM probe_observations o
                    JOIN probe_runs r ON r.id = o.probe_run_id
                    JOIN llm_sources ls ON ls.id = r.llm_source_id
                    WHERE 1=1 {where_extra}
                )
                SELECT o.ecosystem, o.normalized_name, r.llm_source_id, o.observed_at
                FROM probe_observations o
                JOIN probe_runs r ON r.id = o.probe_run_id
                JOIN llm_sources ls ON ls.id = r.llm_source_id
                JOIN latest l
                  ON l.ecosystem = o.ecosystem
                 AND l.normalized_name = o.normalized_name
                 AND l.rn = 1
                WHERE o.resolution_at_probe = 'not_found'
                  AND l.resolution_at_probe = 'not_found'
                  {where_extra}
                ORDER BY o.observed_at ASC, o.id ASC""",
            tuple(params + params),
        )
        rows = cursor.fetchall()

    for eco_str, name, source_llm_id, observed_at in rows:
        try:
            eco = Ecosystem(eco_str)
        except ValueError:
            continue
        norm = _try_normalize(name, eco)
        if norm is None:
            continue
        key = (eco.value, norm)
        if key in seen:
            continue
        seen.add(key)
        candidates.append(
            SourceCandidate(
                ecosystem=eco,
                normalized_name=norm,
                role="A",
                source_kind="probe",
                label=1,
                source_llm_id=source_llm_id,
                collected_at=observed_at or now,
            )
        )

    return SourceFetchResult(
        source_kind="probe",
        ecosystem=None,
        url="sqlite://probe_observations?resolution_at_probe=not_found",
        available=len(candidates) > 0,
        candidates=candidates,
        verified_at=now,
        error=None if candidates else "No not_found probe observations found in database",
        limitation="Requires completed probe runs; positives must still pass A31 freeze check.",
    )


def fetch_n1_llm_resolving(
    engine: Engine,
    *,
    included_sources: Sequence[str] | None = None,
) -> SourceFetchResult:
    """Load N1 negative names (LLM-suggested names that resolved) from probe_observations."""
    now = _now_utc()
    candidates: list[SourceCandidate] = []

    if included_sources is not None and len(included_sources) == 0:
        return SourceFetchResult(
            source_kind="n1_llm_resolving",
            ecosystem=None,
            url="sqlite://probe_observations?resolution_at_probe=resolves",
            available=False,
            candidates=[],
            verified_at=now,
            error="No included_sources specified",
        )

    where_extra = ""
    params: list[Any] = []
    if included_sources is not None:
        placeholders = ",".join("?" for _ in included_sources)
        where_extra = f" AND ls.name IN ({placeholders})"
        params.extend(included_sources)

    with engine.connect() as conn:
        cursor = conn.connection.cursor()
        cursor.execute(
            f"""SELECT DISTINCT o.ecosystem, r.llm_source_id
                FROM probe_observations o
                JOIN probe_runs r ON r.id = o.probe_run_id
                JOIN llm_sources ls ON ls.id = r.llm_source_id
                WHERE o.resolution_at_probe = 'not_found' {where_extra}""",
            tuple(params),
        )
        pos_sources_by_eco: dict[str, set[int]] = {}
        for eco_str, sid in cursor.fetchall():
            pos_sources_by_eco.setdefault(eco_str, set()).add(int(sid))

        cursor.execute(
            f"""SELECT o.ecosystem, o.normalized_name, r.llm_source_id, ls.name, o.observed_at
                FROM probe_observations o
                JOIN probe_runs r ON r.id = o.probe_run_id
                JOIN llm_sources ls ON ls.id = r.llm_source_id
                WHERE o.resolution_at_probe = 'resolves' {where_extra}
                ORDER BY o.observed_at ASC, o.id ASC""",
            tuple(params),
        )
        rows = cursor.fetchall()

    # Collect per-(ecosystem, normalized_name) observations so if multiple sources suggested the
    # same resolving package, attribution prefers a source that also produced positives in that
    # ecosystem (enabling clean source-matched N1 evaluation without dropping shared names).
    grouped: dict[tuple[str, str], list[tuple[Ecosystem, str, int, str, str]]] = {}
    for eco_str, name, source_llm_id, source_name, observed_at in rows:
        try:
            eco = Ecosystem(eco_str)
        except ValueError:
            continue
        norm = _try_normalize(name, eco)
        if norm is None:
            continue
        key = (eco.value, norm)
        grouped.setdefault(key, []).append(
            (eco, norm, int(source_llm_id), str(source_name), observed_at or now)
        )

    all_sources_by_key: dict[str, list[str]] = {}
    for (eco_val, norm), obs_list in grouped.items():
        pos_sids = pos_sources_by_eco.get(eco_val, set())
        chosen = next((item for item in obs_list if item[2] in pos_sids), obs_list[0])
        all_sources_by_key[f"{eco_val}:{norm}"] = sorted({item[3] for item in obs_list})
        candidates.append(
            SourceCandidate(
                ecosystem=chosen[0],
                normalized_name=chosen[1],
                role="A",
                source_kind="n1_llm_resolving",
                label=0,
                source_llm_id=chosen[2],
                collected_at=chosen[4],
            )
        )

    return SourceFetchResult(
        source_kind="n1_llm_resolving",
        ecosystem=None,
        url="sqlite://probe_observations?resolution_at_probe=resolves",
        available=len(candidates) > 0,
        candidates=candidates,
        verified_at=now,
        error=None if candidates else "No resolving probe observations found in database",
        metadata={"all_source_llms_by_key": all_sources_by_key},
    )


# =============================================================================
# 2. Optional External Positive Lists (A21, A32)
# =============================================================================


def _load_external_file(
    source_kind: str,
    file_path: Path | str | None,
    ecosystem: Ecosystem | None,
    limitation: str,
) -> SourceFetchResult:
    now = _now_utc()
    if file_path is None:
        return SourceFetchResult(
            source_kind=source_kind,
            ecosystem=ecosystem,
            url=None,
            available=False,
            candidates=[],
            verified_at=now,
            error="No external file supplied (optional source)",
            limitation=limitation,
        )

    path = Path(file_path)
    try:
        parsed = parse_external_file(path, source_kind=source_kind, ecosystem=ecosystem)
    except FileNotFoundError:
        return SourceFetchResult(
            source_kind=source_kind,
            ecosystem=ecosystem,
            url=str(path),
            available=False,
            candidates=[],
            verified_at=now,
            error=f"External list file not found: {path}",
            limitation=limitation,
        )
    except ValueError as exc:
        return SourceFetchResult(
            source_kind=source_kind,
            ecosystem=ecosystem,
            url=str(path),
            available=False,
            candidates=[],
            verified_at=now,
            error=str(exc),
            limitation=limitation,
        )

    candidates = [
        SourceCandidate(
            ecosystem=rec.ecosystem,
            normalized_name=rec.normalized_name,
            role="A",
            source_kind=source_kind,
            label=1,
            collected_at=rec.imported_at,
        )
        for rec in parsed.records
    ]

    return SourceFetchResult(
        source_kind=source_kind,
        ecosystem=ecosystem,
        url=str(path),
        available=len(candidates) > 0,
        candidates=candidates,
        verified_at=now,
        error=None if candidates else f"No valid records found in {path}",
        limitation=limitation,
        metadata={
            "file_sha256": parsed.file_sha256,
            "pypi_count": parsed.pypi_count,
            "npm_count": parsed.npm_count,
            "skipped_invalid": parsed.skipped_invalid,
        },
    )


def load_staged_external_sources(staging_dir: Path | str) -> list[SourceFetchResult]:
    """Load locally staged ``external_*`` lists created by ``falcon data import``."""
    now = _now_utc()
    base = Path(staging_dir)
    results: list[SourceFetchResult] = []
    for source_kind in sorted(VALID_EXTERNAL_SOURCE_KINDS):
        staging_file = base / f"{source_kind}.jsonl"
        if not staging_file.is_file():
            continue
        records = read_staged_records(staging_file)
        candidates = [
            SourceCandidate(
                ecosystem=rec.ecosystem,
                normalized_name=rec.normalized_name,
                role="A",
                source_kind=source_kind,
                label=1,
                collected_at=rec.imported_at,
            )
            for rec in records
        ]
        results.append(
            SourceFetchResult(
                source_kind=source_kind,
                ecosystem=None,
                url=str(staging_file),
                available=len(candidates) > 0,
                candidates=candidates,
                verified_at=now,
                error=None if candidates else f"No valid records in {staging_file}",
                limitation="Staged locally from optional external import (never redistributed).",
            )
        )
    return results


def load_external_spracklen(
    file_path: Path | str | None = None,
    ecosystem: Ecosystem | None = None,
) -> SourceFetchResult:
    """Optional external Spracklen et al. list (A21: request-only, never redistributed)."""
    return _load_external_file(
        source_kind="external_spracklen",
        file_path=file_path,
        ecosystem=ecosystem,
        limitation="Not public (request-only for verified researchers, A21); never redistributed.",
    )


def load_external_depscope(
    file_path: Path | str | None = None,
    ecosystem: Ecosystem | None = None,
) -> SourceFetchResult:
    """Optional external DepScope dataset (A32: existence/licence must be checked before use)."""
    return _load_external_file(
        source_kind="external_depscope",
        file_path=file_path,
        ecosystem=ecosystem,
        limitation="Existence, licence, and provenance unverified in specification (A32).",
    )


# =============================================================================
# 3. Negative N2: Popular Real Packages (PyPI & npm)
# =============================================================================


def fetch_n2_popular_pypi(
    *,
    url: str = PYPI_N2_POPULAR_URL,
    limit: int = 5000,
    http_client: SourceHttpClient | None = None,
) -> SourceFetchResult:
    """Fetch top PyPI packages from hugovk/top-pypi-packages (TRD §12.1 N2, A20)."""
    now = _now_utc()
    client = http_client or SourceHttpClient()
    try:
        resp = client.get(url)
        data = resp.json()
    except (SourceHttpError, ValueError) as exc:
        logger.warning("PyPI N2 popular source unavailable (%s): %s", url, exc)
        return SourceFetchResult(
            source_kind="n2_popular",
            ecosystem=Ecosystem.PYPI,
            url=url,
            available=False,
            verified_at=now,
            error=str(exc),
        )

    rows = data.get("rows", []) if isinstance(data, dict) else []
    candidates: list[SourceCandidate] = []
    seen: set[str] = set()

    for row in rows:
        if not isinstance(row, dict):
            continue
        proj = row.get("project")
        if not isinstance(proj, str):
            continue
        norm = _try_normalize(proj, Ecosystem.PYPI)
        if norm is None or norm in seen:
            continue
        seen.add(norm)
        candidates.append(
            SourceCandidate(
                ecosystem=Ecosystem.PYPI,
                normalized_name=norm,
                role="A",
                source_kind="n2_popular",
                label=0,
                collected_at=now,
            )
        )
        if len(candidates) >= limit:
            break

    return SourceFetchResult(
        source_kind="n2_popular",
        ecosystem=Ecosystem.PYPI,
        url=url,
        available=len(candidates) > 0,
        candidates=candidates,
        verified_at=now,
        error=None if candidates else "Empty rows in top-pypi-packages JSON",
        limitation=(
            "Covers top downloaded packages over the past 30 days "
            "(ClickHouse BigQuery mirror)."
        ),
        metadata={"last_update": data.get("last_update") if isinstance(data, dict) else None},
    )


def fetch_n2_popular_npm(
    *,
    search_url: str = NPM_N2_SEARCH_URL,
    downloads_url: str = NPM_N2_DOWNLOADS_URL,
    limit: int = 5000,
    search_terms: tuple[str, ...] = _DEFAULT_NPM_SEARCH_TERMS,
    verify_downloads_api: bool = False,
    http_client: SourceHttpClient | None = None,
) -> SourceFetchResult:
    """Fetch popular npm packages via registry search ranked by popularity and downloads API.

    Verified limitation (2026-12-01):
    ``registry.npmjs.org/-/v1/search`` rejects empty or 1-char ``text`` queries
    (HTTP 400) and returns 0 results for unindexed qualifiers such as
    ``not:insecure``. We therefore query broad ecosystem terms with
    ``popularity=1.0, quality=0.0, maintenance=0.0`` and rank by monthly downloads.
    """
    now = _now_utc()
    client = http_client or SourceHttpClient()
    ranked: dict[str, int] = {}
    limitation = (
        "npm /-/v1/search requires 2-64 char `text` queries (empty text returns HTTP 400); "
        "popular candidates are aggregated across broad topic terms and ranked by monthly "
        "downloads."
    )

    try:
        for term in search_terms:
            resp = client.get(
                search_url,
                params={
                    "text": term,
                    "popularity": "1.0",
                    "quality": "0.0",
                    "maintenance": "0.0",
                    "size": "250",
                },
            )
            payload = resp.json()
            objects = payload.get("objects", []) if isinstance(payload, dict) else []
            for obj in objects:
                if not isinstance(obj, dict):
                    continue
                pkg = obj.get("package", {})
                if not isinstance(pkg, dict):
                    continue
                name = pkg.get("name")
                if not isinstance(name, str):
                    continue
                norm = _try_normalize(name, Ecosystem.NPM)
                if norm is None:
                    continue
                dl_info = obj.get("downloads", {})
                monthly = (
                    int(dl_info.get("monthly", 0))
                    if isinstance(dl_info, dict) and dl_info.get("monthly") is not None
                    else 0
                )
                if norm not in ranked or monthly > ranked[norm]:
                    ranked[norm] = monthly

            if len(ranked) >= limit * 2:
                break
    except (SourceHttpError, ValueError) as exc:
        logger.warning("npm N2 popular search unavailable (%s): %s", search_url, exc)
        return SourceFetchResult(
            source_kind="n2_popular",
            ecosystem=Ecosystem.NPM,
            url=search_url,
            available=False,
            verified_at=now,
            error=str(exc),
            limitation=limitation,
        )

    if verify_downloads_api and ranked:
        unscoped = sorted(n for n in ranked if not n.startswith("@"))[:128]
        if unscoped:
            try:
                dl_resp = client.get(f"{downloads_url.rstrip('/')}/{','.join(unscoped)}")
                dl_data = dl_resp.json()
                if isinstance(dl_data, dict):
                    for pkg_name, entry in dl_data.items():
                        if isinstance(entry, dict) and entry.get("downloads") is not None:
                            ranked[pkg_name] = int(entry["downloads"])
            except (SourceHttpError, ValueError) as exc:
                logger.warning("npm downloads API check failed (%s): %s", downloads_url, exc)

    sorted_names = [
        name for name, _ in sorted(ranked.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    ]
    candidates = [
        SourceCandidate(
            ecosystem=Ecosystem.NPM,
            normalized_name=name,
            role="A",
            source_kind="n2_popular",
            label=0,
            collected_at=now,
        )
        for name in sorted_names
    ]

    return SourceFetchResult(
        source_kind="n2_popular",
        ecosystem=Ecosystem.NPM,
        url=search_url,
        available=len(candidates) > 0,
        candidates=candidates,
        verified_at=now,
        error=None if candidates else "No popular npm packages returned from search API",
        limitation=limitation,
    )


# =============================================================================
# 4. Negative N3: Random Sample of Real Registry Names (PyPI & npm)
# =============================================================================


def fetch_n3_random_pypi(
    *,
    url: str = PYPI_N3_RANDOM_URL,
    limit: int = 5000,
    seed: int = 42,
    http_client: SourceHttpClient | None = None,
) -> SourceFetchResult:
    """Sample real PyPI package names uniformly from the PEP 691 JSON Simple Index."""
    now = _now_utc()
    client = http_client or SourceHttpClient(timeout_s=30.0)
    try:
        resp = client.get(url, headers={"Accept": "application/vnd.pypi.simple.v1+json"})
        data = resp.json()
    except (SourceHttpError, ValueError) as exc:
        logger.warning("PyPI N3 simple index unavailable (%s): %s", url, exc)
        return SourceFetchResult(
            source_kind="n3_random",
            ecosystem=Ecosystem.PYPI,
            url=url,
            available=False,
            verified_at=now,
            error=str(exc),
        )

    projects = data.get("projects", []) if isinstance(data, dict) else []
    names: list[str] = []
    seen: set[str] = set()
    for proj in projects:
        if not isinstance(proj, dict):
            continue
        raw_name = proj.get("name")
        if not isinstance(raw_name, str):
            continue
        norm = _try_normalize(raw_name, Ecosystem.PYPI)
        if norm is None or norm in seen:
            continue
        seen.add(norm)
        names.append(norm)

    rng = random.Random(seed)
    if len(names) > limit:
        sampled = rng.sample(names, limit)
    else:
        sampled = list(names)
        rng.shuffle(sampled)

    candidates = [
        SourceCandidate(
            ecosystem=Ecosystem.PYPI,
            normalized_name=name,
            role="A",
            source_kind="n3_random",
            label=0,
            collected_at=now,
        )
        for name in sampled
    ]

    return SourceFetchResult(
        source_kind="n3_random",
        ecosystem=Ecosystem.PYPI,
        url=url,
        available=len(candidates) > 0,
        candidates=candidates,
        verified_at=now,
        error=None if candidates else "No projects found in PyPI simple index response",
        limitation="Downloads full PEP 691 simple index (~10.4 MB) before deterministic sampling.",
        metadata={"total_index_names": len(names)},
    )


def fetch_n3_random_npm(
    *,
    all_docs_url: str = NPM_N3_ALL_DOCS_URL,
    fallback_names_url: str = NPM_N3_NAMES_FALLBACK_URL,
    limit: int = 5000,
    seed: int = 42,
    prefix_queries: int = 25,
    http_client: SourceHttpClient | None = None,
) -> SourceFetchResult:
    """Sample real npm package names from replicate.npmjs.com/_all_docs (with jsDelivr fallback).

    Verified 2026-12-01:
    - ``replicate.npmjs.com/_all_docs`` supports ``startkey`` + ``limit`` sampling
      over ~4.67M documents without downloading a 124 MB monolithic file.
    - Fallback ``cdn.jsdelivr.net/npm/all-the-package-names/names.json`` serves
      the full JSON array (~124 MB). GitHub raw URL is a Git LFS pointer and is
      NOT used.
    """
    now = _now_utc()
    client = http_client or SourceHttpClient(timeout_s=20.0)
    rng = random.Random(seed)
    sampled_names: list[str] = []
    seen: set[str] = set()
    used_url = all_docs_url
    limitation = (
        "Prefix-based sampling via replicate.npmjs.com/_all_docs avoids downloading "
        "124 MB all-the-package-names JSON; uniform only across sampled key prefixes."
    )

    # Primary: paginated random-prefix sampling from CouchDB _all_docs
    per_page = max(100, min(1000, (limit // max(1, prefix_queries)) + 50))
    prefixes = [
        f"{c1}{c2}"
        for c1 in _NPM_PREFIX_ALPHABET
        for c2 in "aeiourstln"
    ]
    rng.shuffle(prefixes)
    chosen_prefixes = prefixes[:prefix_queries]

    primary_ok = True
    try:
        for prefix in chosen_prefixes:
            resp = client.get(
                all_docs_url,
                params={"startkey": json.dumps(prefix), "limit": str(per_page)},
            )
            data = resp.json()
            rows = data.get("rows", []) if isinstance(data, dict) else []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                doc_id = row.get("id")
                if not isinstance(doc_id, str) or doc_id.startswith("_design/"):
                    continue
                norm = _try_normalize(doc_id, Ecosystem.NPM)
                if norm is None or norm in seen:
                    continue
                seen.add(norm)
                sampled_names.append(norm)
            if len(sampled_names) >= limit * 2:
                break
    except (SourceHttpError, ValueError) as exc:
        logger.warning("npm N3 _all_docs unavailable (%s): %s", all_docs_url, exc)
        primary_ok = False

    # Fallback: jsDelivr all-the-package-names JSON array
    if not primary_ok or not sampled_names:
        used_url = fallback_names_url
        try:
            resp = client.get(fallback_names_url)
            raw_list = resp.json()
            if isinstance(raw_list, list):
                valid_names: list[str] = []
                for item in raw_list:
                    if isinstance(item, str):
                        norm = _try_normalize(item, Ecosystem.NPM)
                        if norm is not None and norm not in seen:
                            seen.add(norm)
                            valid_names.append(norm)
                sampled_names = valid_names
                limitation = (
                    "Fallback to full all-the-package-names JSON via jsDelivr (~124 MB); "
                    "excludes malformed names failing npm validation."
                )
        except (SourceHttpError, ValueError) as exc:
            logger.warning("npm N3 fallback unavailable (%s): %s", fallback_names_url, exc)
            return SourceFetchResult(
                source_kind="n3_random",
                ecosystem=Ecosystem.NPM,
                url=used_url,
                available=False,
                verified_at=now,
                error=str(exc),
                limitation=limitation,
            )

    if len(sampled_names) > limit:
        final_names = rng.sample(sampled_names, limit)
    else:
        final_names = list(sampled_names)

    candidates = [
        SourceCandidate(
            ecosystem=Ecosystem.NPM,
            normalized_name=name,
            role="A",
            source_kind="n3_random",
            label=0,
            collected_at=now,
        )
        for name in final_names
    ]

    return SourceFetchResult(
        source_kind="n3_random",
        ecosystem=Ecosystem.NPM,
        url=used_url,
        available=len(candidates) > 0,
        candidates=candidates,
        verified_at=now,
        error=None if candidates else "No valid npm package names returned",
        limitation=limitation,
    )


# =============================================================================
# 5. Stress Subset N4: Recently First-Released Legitimate Packages (<= 90 days)
# =============================================================================


def fetch_n4_recent_pypi(
    *,
    url: str = PYPI_N4_RECENT_URL,
    limit: int = 200,
    http_client: SourceHttpClient | None = None,
) -> SourceFetchResult:
    """Fetch newly created PyPI packages from the official PyPI newest-packages RSS feed."""
    now = _now_utc()
    client = http_client or SourceHttpClient()
    limitation = (
        "PyPI RSS packages.xml exposes only the latest ~40-100 newly created packages "
        "per fetch (not a 90-day archive); collect repeatedly if larger N4 is required."
    )
    try:
        resp = client.get(url)
        root = ET.fromstring(resp.text)
    except (SourceHttpError, ET.ParseError) as exc:
        logger.warning("PyPI N4 RSS feed unavailable (%s): %s", url, exc)
        return SourceFetchResult(
            source_kind="n4_recent",
            ecosystem=Ecosystem.PYPI,
            url=url,
            available=False,
            verified_at=now,
            error=str(exc),
            limitation=limitation,
        )

    candidates: list[SourceCandidate] = []
    seen: set[str] = set()

    for item in root.findall("./channel/item"):
        link_el = item.find("link")
        title_el = item.find("title")
        raw_name: str | None = None

        if link_el is not None and link_el.text:
            # Expected: https://pypi.org/project/<name>/
            parts = [p for p in urlparse(link_el.text.strip()).path.split("/") if p]
            if len(parts) >= 2 and parts[0] == "project":
                raw_name = parts[1]
        if raw_name is None and title_el is not None and title_el.text:
            # Expected: "<name> added to PyPI"
            raw_name = title_el.text.strip().split()[0]

        if not raw_name:
            continue
        norm = _try_normalize(raw_name, Ecosystem.PYPI)
        if norm is None or norm in seen:
            continue
        seen.add(norm)
        candidates.append(
            SourceCandidate(
                ecosystem=Ecosystem.PYPI,
                normalized_name=norm,
                role="A",
                source_kind="n4_recent",
                label=0,
                collected_at=now,
            )
        )
        if len(candidates) >= limit:
            break

    return SourceFetchResult(
        source_kind="n4_recent",
        ecosystem=Ecosystem.PYPI,
        url=url,
        available=len(candidates) > 0,
        candidates=candidates,
        verified_at=now,
        error=None if candidates else "No packages parsed from PyPI newest-packages RSS feed",
        limitation=limitation,
    )


def fetch_n4_recent_npm(
    *,
    changes_url: str = NPM_N4_RECENT_URL,
    registry_url: str = NPM_REGISTRY_URL,
    limit: int = 200,
    max_age_days: int = 90,
    verify_creation_date: bool = True,
    http_client: SourceHttpClient | None = None,
) -> SourceFetchResult:
    """Discover recently first-released npm packages via replicate _changes (A33).

    Limitation (A33): npm provides no dedicated first-release RSS feed.
    ``replicate.npmjs.com/_changes?descending=true`` lists recent registry
    revisions (both updates and new packages). Candidates with ``1-*``
    revisions are optionally verified against ``registry.npmjs.org/{name}``
    ``time.created <= max_age_days``. If unavailable or yielding zero verified
    candidates, N4 falls back to PyPI-only per A33.
    """
    now_dt = datetime.now(timezone.utc)
    now = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    client = http_client or SourceHttpClient()
    limitation = (
        "npm has no dedicated new-packages RSS feed; replicate.npmjs.com/_changes "
        "includes updates, requiring rev '1-*' filtering and time.created verification "
        "(A33: report PyPI-only if unavailable)."
    )

    try:
        resp = client.get(
            changes_url,
            params={"descending": "true", "limit": str(max(limit * 4, 200))},
        )
        data = resp.json()
    except (SourceHttpError, ValueError) as exc:
        logger.warning("npm N4 changes feed unavailable (%s): %s", changes_url, exc)
        return SourceFetchResult(
            source_kind="n4_recent",
            ecosystem=Ecosystem.NPM,
            url=changes_url,
            available=False,
            verified_at=now,
            error=str(exc),
            limitation=limitation,
        )

    results = data.get("results", []) if isinstance(data, dict) else []
    cutoff = now_dt - timedelta(days=max_age_days)
    candidates: list[SourceCandidate] = []
    seen: set[str] = set()

    for entry in results:
        if not isinstance(entry, dict) or entry.get("deleted"):
            continue
        doc_id = entry.get("id")
        if not isinstance(doc_id, str) or doc_id.startswith("_design/"):
            continue
        changes = entry.get("changes", [])
        revs = [
            c.get("rev", "") for c in changes if isinstance(c, dict)
        ] if isinstance(changes, list) else []
        if not any(isinstance(r, str) and r.startswith("1-") for r in revs):
            continue

        norm = _try_normalize(doc_id, Ecosystem.NPM)
        if norm is None or norm in seen:
            continue
        seen.add(norm)

        if verify_creation_date:
            encoded = (
                f"{quote(norm.split('/', 1)[0])}%2F{quote(norm.split('/', 1)[1])}"
                if norm.startswith("@") and "/" in norm
                else quote(norm)
            )
            try:
                pkg_resp = client.get(f"{registry_url.rstrip('/')}/{encoded}")
                pkg_json = pkg_resp.json()
                created_str = (
                    pkg_json.get("time", {}).get("created")
                    if isinstance(pkg_json, dict) and isinstance(pkg_json.get("time"), dict)
                    else None
                )
                created_dt = _parse_iso_dt(created_str) if isinstance(created_str, str) else None
                if created_dt is None or created_dt < cutoff:
                    continue
            except (SourceHttpError, ValueError):
                continue

        candidates.append(
            SourceCandidate(
                ecosystem=Ecosystem.NPM,
                normalized_name=norm,
                role="A",
                source_kind="n4_recent",
                label=0,
                collected_at=now,
            )
        )
        if len(candidates) >= limit:
            break

    return SourceFetchResult(
        source_kind="n4_recent",
        ecosystem=Ecosystem.NPM,
        url=changes_url,
        available=len(candidates) > 0,
        candidates=candidates,
        verified_at=now,
        error=None if candidates else "No verified <= 90-day npm packages found (A33: PyPI only)",
        limitation=limitation,
    )


# =============================================================================
# 6. Model B Reference Sample Candidates & OSV Malicious Advisories (A10, A23)
# =============================================================================


def fetch_b_reference_candidates(
    ecosystem: Ecosystem,
    *,
    target_count: int = 25000,
    seed: int = 42,
    http_client: SourceHttpClient | None = None,
) -> SourceFetchResult:
    """Assemble candidate names for Model B reference sampling (TRD §12.1, A10, A35).

    Combines verified N2 (popular) and N3 (random) sources for ``ecosystem`` to
    cover popularity/age strata. Metadata fetching for these candidates happens in
    P6-T3 (``data/build.py``) under registry rate limits.
    """
    now = _now_utc()
    client = http_client or SourceHttpClient()
    n2_quota = max(1, target_count // 2)
    n3_quota = max(1, target_count - n2_quota)

    if ecosystem == Ecosystem.PYPI:
        n2_res = fetch_n2_popular_pypi(limit=n2_quota, http_client=client)
        n3_res = fetch_n3_random_pypi(limit=n3_quota, seed=seed, http_client=client)
    elif ecosystem == Ecosystem.NPM:
        n2_res = fetch_n2_popular_npm(limit=n2_quota, http_client=client)
        n3_res = fetch_n3_random_npm(limit=n3_quota, seed=seed, http_client=client)
    else:
        return SourceFetchResult(
            source_kind="b_reference",
            ecosystem=ecosystem,
            url=None,
            available=False,
            verified_at=now,
            error=f"Unsupported ecosystem: {ecosystem}",
        )

    seen: set[str] = set()
    candidates: list[SourceCandidate] = []
    for res in (n2_res, n3_res):
        for item in res.candidates:
            if item.normalized_name in seen:
                continue
            seen.add(item.normalized_name)
            candidates.append(
                SourceCandidate(
                    ecosystem=ecosystem,
                    normalized_name=item.normalized_name,
                    role="B_REF",
                    source_kind="b_reference",
                    label=0,
                    collected_at=now,
                )
            )
            if len(candidates) >= target_count:
                break
        if len(candidates) >= target_count:
            break

    urls = [u for u in (n2_res.url, n3_res.url) if u]
    errors = [e for e in (n2_res.error, n3_res.error) if e]
    return SourceFetchResult(
        source_kind="b_reference",
        ecosystem=ecosystem,
        url=",".join(urls) if urls else None,
        available=len(candidates) > 0,
        candidates=candidates,
        verified_at=now,
        error="; ".join(errors) if not candidates and errors else None,
        limitation="Draws from verified N2/N3 candidate pools; full metadata requires P6-T3 fetch.",
        metadata={"n2_available": n2_res.available, "n3_available": n3_res.available},
    )


def fetch_osv_malicious(
    ecosystem: Ecosystem,
    *,
    limit: int = 500,
    modified_csv_url: str | None = None,
    vuln_url_template: str = OSV_VULN_URL_TEMPLATE,
    http_client: SourceHttpClient | None = None,
) -> SourceFetchResult:
    """Fetch OSV malicious-package advisories (MAL-*) for Model B evaluation (A23).

    Limitation (A23): most malicious packages are removed from PyPI/npm shortly
    after detection, so live registry metadata will often be unavailable.
    """
    now = _now_utc()
    client = http_client or SourceHttpClient(timeout_s=20.0)
    eco_bucket = "PyPI" if ecosystem == Ecosystem.PYPI else "npm"
    csv_url = modified_csv_url or OSV_MODIFIED_CSV_URL_TEMPLATE.format(
        ecosystem_bucket=eco_bucket
    )
    limitation = (
        "Removed malicious packages typically return 404 on PyPI/npm; "
        "metadata coverage is limited per A23."
    )

    try:
        csv_resp = client.get(csv_url)
    except SourceHttpError as exc:
        logger.warning("OSV modified_id.csv unavailable (%s): %s", csv_url, exc)
        return SourceFetchResult(
            source_kind="osv_malicious",
            ecosystem=ecosystem,
            url=csv_url,
            available=False,
            verified_at=now,
            error=str(exc),
            limitation=limitation,
        )

    mal_ids: list[str] = []
    reader = csv.reader(io.StringIO(csv_resp.text))
    for row in reader:
        if len(row) >= 2 and row[1].strip().startswith("MAL-"):
            mal_ids.append(row[1].strip())
            if len(mal_ids) >= limit * 2:
                break

    candidates: list[SourceCandidate] = []
    seen: set[str] = set()
    for vuln_id in mal_ids:
        if len(candidates) >= limit:
            break
        try:
            v_resp = client.get(vuln_url_template.format(vuln_id=quote(vuln_id)))
            v_data = v_resp.json()
        except (SourceHttpError, ValueError):
            continue

        affected = v_data.get("affected", []) if isinstance(v_data, dict) else []
        for aff in affected:
            if not isinstance(aff, dict):
                continue
            pkg = aff.get("package", {})
            if not isinstance(pkg, dict):
                continue
            pkg_eco = str(pkg.get("ecosystem", "")).strip().lower()
            if pkg_eco != ecosystem.value:
                continue
            raw_name = pkg.get("name")
            if not isinstance(raw_name, str):
                continue
            norm = _try_normalize(raw_name, ecosystem)
            if norm is None or norm in seen:
                continue
            seen.add(norm)
            candidates.append(
                SourceCandidate(
                    ecosystem=ecosystem,
                    normalized_name=norm,
                    role="B_EVAL",
                    source_kind="osv_malicious",
                    label=1,
                    collected_at=now,
                )
            )
            break

    return SourceFetchResult(
        source_kind="osv_malicious",
        ecosystem=ecosystem,
        url=csv_url,
        available=len(candidates) > 0,
        candidates=candidates,
        verified_at=now,
        error=None if candidates else f"No MAL-* advisories resolved for {ecosystem.value}",
        limitation=limitation,
    )


# =============================================================================
# 7. Runtime Source URL Availability Verifier (A20)
# =============================================================================


def verify_source_urls(
    http_client: SourceHttpClient | None = None,
) -> dict[str, dict[str, Any]]:
    """Verify runtime reachability of configured public source URLs (A20).

    Returns a dictionary suitable for recording into ``dataset_snapshots.config_json``.
    """
    client = http_client or SourceHttpClient()
    targets: list[tuple[str, str, dict[str, str] | None, dict[str, Any] | None]] = [
        ("pypi_n2_popular", PYPI_N2_POPULAR_URL, None, None),
        (
            "pypi_n3_random",
            PYPI_N3_RANDOM_URL,
            {"Accept": "application/vnd.pypi.simple.v1+json"},
            None,
        ),
        ("pypi_n4_recent", PYPI_N4_RECENT_URL, None, None),
        (
            "npm_n2_popular_search",
            NPM_N2_SEARCH_URL,
            None,
            {"text": "react", "popularity": "1.0", "size": "1"},
        ),
        ("npm_n2_downloads", f"{NPM_N2_DOWNLOADS_URL}/express", None, None),
        ("npm_n3_random_all_docs", NPM_N3_ALL_DOCS_URL, None, {"limit": "1"}),
        ("npm_n4_recent_changes", NPM_N4_RECENT_URL, None, {"descending": "true", "limit": "1"}),
        (
            "osv_pypi_modified_csv",
            OSV_MODIFIED_CSV_URL_TEMPLATE.format(ecosystem_bucket="PyPI"),
            None,
            None,
        ),
        (
            "osv_npm_modified_csv",
            OSV_MODIFIED_CSV_URL_TEMPLATE.format(ecosystem_bucket="npm"),
            None,
            None,
        ),
    ]

    report: dict[str, dict[str, Any]] = {}
    for key, url, hdrs, params in targets:
        checked_at = _now_utc()
        try:
            resp = client.get(url, headers=hdrs, params=params)
            report[key] = {
                "url": url,
                "available": resp.status_code == 200,
                "status_code": resp.status_code,
                "checked_at": checked_at,
                "error": None,
            }
        except SourceHttpError as exc:
            report[key] = {
                "url": url,
                "available": False,
                "status_code": None,
                "checked_at": checked_at,
                "error": str(exc),
            }
    return report
