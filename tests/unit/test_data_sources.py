"""Unit tests for dataset source discovery and fetching (TRD §12.1, P6-T1, A20, A33)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
import respx
from sqlalchemy import Engine

from falcon.data.sources import (
    NPM_N2_DOWNLOADS_URL,
    NPM_N2_SEARCH_URL,
    NPM_N3_ALL_DOCS_URL,
    NPM_N3_NAMES_FALLBACK_URL,
    NPM_N4_RECENT_URL,
    NPM_REGISTRY_URL,
    PYPI_N2_POPULAR_URL,
    PYPI_N3_RANDOM_URL,
    PYPI_N4_RECENT_URL,
    SourceHttpClient,
    SourceHttpError,
    fetch_b_reference_candidates,
    fetch_n1_llm_resolving,
    fetch_n2_popular_npm,
    fetch_n2_popular_pypi,
    fetch_n3_random_npm,
    fetch_n3_random_pypi,
    fetch_n4_recent_npm,
    fetch_n4_recent_pypi,
    fetch_osv_malicious,
    fetch_probe_positives,
    load_external_depscope,
    load_external_spracklen,
    verify_source_urls,
)
from falcon.domain.types import Ecosystem
from falcon.storage.db import get_engine, run_migrations
from falcon.storage.repositories import (
    LLMSourcesRepository,
    ProbeObservationsRepository,
    ProbeRunsRepository,
)


@pytest.fixture
def db_engine(tmp_path: Path) -> Engine:
    engine = get_engine(tmp_path / "sources_test.db")
    run_migrations(engine)
    return engine


def test_source_http_client_blocks_unlisted_host_and_http() -> None:
    """SourceHttpClient rejects non-HTTPS and non-allowlisted hosts before HTTP calls."""
    client = SourceHttpClient()
    with pytest.raises(SourceHttpError, match="Only HTTPS"):
        client.get("http://pypi.org/simple/")
    with pytest.raises(SourceHttpError, match="ALLOWED_SOURCE_HOSTS"):
        client.get("https://evil.example.invalid/list.json")


@respx.mock
def test_source_http_client_blocks_redirect_to_unlisted_host() -> None:
    """Redirect to an unlisted host raises SourceHttpError."""
    respx.get(PYPI_N2_POPULAR_URL).mock(
        return_value=httpx.Response(302, headers={"Location": "https://evil.example.invalid/x"})
    )
    client = SourceHttpClient()
    with pytest.raises(SourceHttpError, match="ALLOWED_SOURCE_HOSTS"):
        client.get(PYPI_N2_POPULAR_URL)


def test_fetch_probe_positives_and_n1_resolving(db_engine: Engine) -> None:
    """Probe positives and N1 resolving negatives read cleanly from probe_observations."""
    llm = LLMSourcesRepository(db_engine).get_by_name("gemini")
    assert llm is not None
    run_repo = ProbeRunsRepository(db_engine)
    obs_repo = ProbeObservationsRepository(db_engine)

    r1 = run_repo.create(
        llm_source_id=llm.id,
        ecosystem="pypi",
        prompts_file="prompts_pypi.jsonl",
        prompts_sha256="a" * 64,
        temperature=0.7,
        status="completed",
    )
    obs_repo.create(
        probe_run_id=r1.id,
        prompt_id="py-1",
        prompt_category="web",
        response_sha256="b" * 64,
        raw_identifier="Fake_Pkg",
        normalized_name="fake-pkg",
        ecosystem="pypi",
        resolution_at_probe="not_found",
        observed_at="2026-11-01T10:00:00Z",
    )
    obs_repo.create(
        probe_run_id=r1.id,
        prompt_id="py-2",
        prompt_category="web",
        response_sha256="c" * 64,
        raw_identifier="requests",
        normalized_name="requests",
        ecosystem="pypi",
        resolution_at_probe="resolves",
        observed_at="2026-11-01T10:01:00Z",
    )

    pos = fetch_probe_positives(db_engine)
    assert pos.available is True
    assert len(pos.candidates) == 1
    assert pos.candidates[0].normalized_name == "fake-pkg"
    assert pos.candidates[0].label == 1
    assert pos.candidates[0].source_kind == "probe"
    assert pos.candidates[0].source_llm_id == llm.id

    neg = fetch_n1_llm_resolving(db_engine)
    assert neg.available is True
    assert len(neg.candidates) == 1
    assert neg.candidates[0].normalized_name == "requests"
    assert neg.candidates[0].label == 0
    assert neg.candidates[0].source_kind == "n1_llm_resolving"


def test_external_optional_sources(tmp_path: Path) -> None:
    """External optional positive loaders handle absent/missing/valid local files."""
    res_none = load_external_spracklen()
    assert res_none.available is False
    assert res_none.candidates == []

    res_missing = load_external_depscope(tmp_path / "does_not_exist.txt", Ecosystem.NPM)
    assert res_missing.available is False

    ext_file = tmp_path / "spracklen.txt"
    ext_file.write_text("pypi,Foo_Bar\nnpm,@Scope/MyPkg\n", encoding="utf-8")
    res_ok = load_external_spracklen(ext_file)
    assert res_ok.available is True
    assert [(c.ecosystem, c.normalized_name, c.label) for c in res_ok.candidates] == [
        (Ecosystem.PYPI, "foo-bar", 1),
        (Ecosystem.NPM, "@scope/mypkg", 1),
    ]


@respx.mock
def test_fetch_n2_popular_pypi_success_and_redirect() -> None:
    """PyPI N2 follows allowlisted hugovk redirect and normalizes project names."""
    gh_url = "https://hugovk.github.io/top-pypi-packages/top-pypi-packages-30-days.min.json"
    respx.get(gh_url).mock(
        return_value=httpx.Response(301, headers={"Location": PYPI_N2_POPULAR_URL})
    )
    respx.get(PYPI_N2_POPULAR_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "last_update": "2026-12-01 06:58:41",
                "rows": [
                    {"project": "Boto3", "download_count": 2000},
                    {"project": "Requests_Extra", "download_count": 1000},
                    {"project": "requests.extra", "download_count": 900},
                ],
            },
        )
    )

    res = fetch_n2_popular_pypi(url=gh_url, limit=10)
    assert res.available is True
    assert [c.normalized_name for c in res.candidates] == ["boto3", "requests-extra"]
    assert all(c.source_kind == "n2_popular" and c.label == 0 for c in res.candidates)


@respx.mock
def test_fetch_n2_popular_pypi_unreachable_records_failure() -> None:
    """Unreachable N2 source returns available=False with no synthetic fallback."""
    respx.get(PYPI_N2_POPULAR_URL).mock(return_value=httpx.Response(503))
    res = fetch_n2_popular_pypi(http_client=SourceHttpClient(retries=0))
    assert res.available is False
    assert res.candidates == []
    assert res.error is not None and "503" in res.error


@respx.mock
def test_fetch_n2_popular_npm_and_downloads_api() -> None:
    """npm N2 ranks search results by monthly downloads and supports downloads API check."""
    respx.get(NPM_N2_SEARCH_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "objects": [
                    {"package": {"name": "alpha"}, "downloads": {"monthly": 100}},
                    {"package": {"name": "Express"}, "downloads": {"monthly": 5000}},
                ]
            },
        )
    )
    respx.get(f"{NPM_N2_DOWNLOADS_URL}/alpha,express").mock(
        return_value=httpx.Response(
            200,
            json={
                "express": {"downloads": 9000},
                "alpha": {"downloads": 12000},
            },
        )
    )

    res = fetch_n2_popular_npm(
        limit=5,
        search_terms=("web",),
        verify_downloads_api=True,
    )
    assert res.available is True
    assert [c.normalized_name for c in res.candidates] == ["alpha", "express"]


@respx.mock
def test_fetch_n3_random_pypi_deterministic() -> None:
    """PyPI N3 parses PEP 691 JSON simple index and samples deterministically by seed."""
    route = respx.get(PYPI_N3_RANDOM_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "projects": [
                    {"name": "Alpha_One"},
                    {"name": "beta-two"},
                    {"name": "gamma.three"},
                    {"name": "delta"},
                ]
            },
        )
    )

    r1 = fetch_n3_random_pypi(limit=2, seed=42)
    r2 = fetch_n3_random_pypi(limit=2, seed=42)
    assert route.called
    assert r1.available is True
    assert [c.normalized_name for c in r1.candidates] == [
        c.normalized_name for c in r2.candidates
    ]
    assert len(r1.candidates) == 2


@respx.mock
def test_fetch_n3_random_npm_primary_and_fallback() -> None:
    """npm N3 samples via _all_docs, skips invalid names, and falls back to jsDelivr on outage."""
    respx.get(NPM_N3_ALL_DOCS_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "total_rows": 100,
                "rows": [
                    {"id": "_design/app"},
                    {"id": ".bad-leading-dot"},
                    {"id": "lodash"},
                    {"id": "@Scope/Pkg"},
                ],
            },
        )
    )
    res = fetch_n3_random_npm(limit=5, prefix_queries=1)
    assert res.available is True
    assert set(c.normalized_name for c in res.candidates) == {"lodash", "@scope/pkg"}

    # Fallback when _all_docs returns 502
    respx.get(NPM_N3_ALL_DOCS_URL).mock(return_value=httpx.Response(502))
    respx.get(NPM_N3_NAMES_FALLBACK_URL).mock(
        return_value=httpx.Response(200, json=["chalk", ".invalid-dot", "debug"])
    )
    res_fb = fetch_n3_random_npm(
        limit=5, prefix_queries=1, http_client=SourceHttpClient(retries=0)
    )
    assert res_fb.available is True
    assert res_fb.url == NPM_N3_NAMES_FALLBACK_URL
    assert set(c.normalized_name for c in res_fb.candidates) == {"chalk", "debug"}


@respx.mock
def test_fetch_n4_recent_pypi_rss() -> None:
    """PyPI N4 parses official newest-packages RSS XML feed."""
    rss_xml = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0">
      <channel>
        <title>PyPI newest packages</title>
        <item>
          <title>Brand_New_Lib added to PyPI</title>
          <link>https://pypi.org/project/Brand_New_Lib/</link>
        </item>
        <item>
          <title>second-fresh-pkg added to PyPI</title>
          <link>https://pypi.org/project/second-fresh-pkg/</link>
        </item>
      </channel>
    </rss>"""
    respx.get(PYPI_N4_RECENT_URL).mock(return_value=httpx.Response(200, text=rss_xml))

    res = fetch_n4_recent_pypi(limit=10)
    assert res.available is True
    assert [c.normalized_name for c in res.candidates] == ["brand-new-lib", "second-fresh-pkg"]
    assert all(c.source_kind == "n4_recent" and c.label == 0 for c in res.candidates)


@respx.mock
def test_fetch_n4_recent_npm_verifies_creation_age() -> None:
    """npm N4 filters rev 1-* and retains only packages with time.created <= 90 days."""
    now = datetime.now(timezone.utc)
    recent_iso = (now - timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    old_iso = (now - timedelta(days=365)).strftime("%Y-%m-%dT%H:%M:%SZ")

    respx.get(NPM_N4_RECENT_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "results": [
                    {"id": "updated-pkg", "changes": [{"rev": "12-abc"}]},
                    {"id": "fresh-npm-pkg", "changes": [{"rev": "1-def"}]},
                    {"id": "old-republished-pkg", "changes": [{"rev": "1-ghi"}]},
                ]
            },
        )
    )
    respx.get(f"{NPM_REGISTRY_URL}/fresh-npm-pkg").mock(
        return_value=httpx.Response(200, json={"time": {"created": recent_iso}})
    )
    respx.get(f"{NPM_REGISTRY_URL}/old-republished-pkg").mock(
        return_value=httpx.Response(200, json={"time": {"created": old_iso}})
    )

    res = fetch_n4_recent_npm(limit=10, verify_creation_date=True)
    assert res.available is True
    assert [c.normalized_name for c in res.candidates] == ["fresh-npm-pkg"]


@respx.mock
def test_fetch_b_reference_candidates_pypi() -> None:
    """B_REF candidate builder combines verified N2 and N3 pools without duplicates."""
    respx.get(PYPI_N2_POPULAR_URL).mock(
        return_value=httpx.Response(200, json={"rows": [{"project": "requests"}]})
    )
    respx.get(PYPI_N3_RANDOM_URL).mock(
        return_value=httpx.Response(
            200, json={"projects": [{"name": "requests"}, {"name": "other-pkg"}]}
        )
    )

    res = fetch_b_reference_candidates(Ecosystem.PYPI, target_count=10)
    assert res.available is True
    assert {c.normalized_name for c in res.candidates} == {"requests", "other-pkg"}
    assert all(c.role == "B_REF" and c.source_kind == "b_reference" for c in res.candidates)


@respx.mock
def test_fetch_osv_malicious_filters_mal_advisories() -> None:
    """OSV source filters MAL-* rows and extracts matching ecosystem package names."""
    csv_body = (
        "2026-12-01T10:00:00Z,PYSEC-2026-1\n"
        "2026-12-01T10:05:00Z,MAL-2026-9999\n"
    )
    respx.get("https://storage.googleapis.com/osv-vulnerabilities/PyPI/modified_id.csv").mock(
        return_value=httpx.Response(200, text=csv_body)
    )
    respx.get("https://api.osv.dev/v1/vulns/MAL-2026-9999").mock(
        return_value=httpx.Response(
            200,
            json={
                "id": "MAL-2026-9999",
                "affected": [{"package": {"ecosystem": "PyPI", "name": "Bad_Pkg"}}],
            },
        )
    )

    res = fetch_osv_malicious(Ecosystem.PYPI, limit=10)
    assert res.available is True
    assert len(res.candidates) == 1
    assert res.candidates[0].normalized_name == "bad-pkg"
    assert res.candidates[0].role == "B_EVAL"
    assert res.candidates[0].label == 1


@respx.mock
def test_verify_source_urls_reports_available_and_unreachable() -> None:
    """verify_source_urls checks runtime availability and records failures cleanly."""
    respx.get(PYPI_N2_POPULAR_URL).mock(return_value=httpx.Response(200, json={}))
    respx.get(PYPI_N3_RANDOM_URL).mock(return_value=httpx.Response(200, json={}))
    respx.get(PYPI_N4_RECENT_URL).mock(return_value=httpx.Response(500))
    respx.get(NPM_N2_SEARCH_URL).mock(return_value=httpx.Response(200, json={}))
    respx.get(f"{NPM_N2_DOWNLOADS_URL}/express").mock(return_value=httpx.Response(200, json={}))
    respx.get(NPM_N3_ALL_DOCS_URL).mock(return_value=httpx.Response(200, json={}))
    respx.get(NPM_N4_RECENT_URL).mock(side_effect=httpx.ReadTimeout("timeout"))
    respx.get("https://storage.googleapis.com/osv-vulnerabilities/PyPI/modified_id.csv").mock(
        return_value=httpx.Response(200, text="")
    )
    respx.get("https://storage.googleapis.com/osv-vulnerabilities/npm/modified_id.csv").mock(
        return_value=httpx.Response(200, text="")
    )

    report = verify_source_urls(http_client=SourceHttpClient(retries=0))
    assert report["pypi_n2_popular"]["available"] is True
    assert report["pypi_n4_recent"]["available"] is False
    assert "500" in report["pypi_n4_recent"]["error"]
    assert report["npm_n4_recent_changes"]["available"] is False
    assert "ReadTimeout" in report["npm_n4_recent_changes"]["error"]
