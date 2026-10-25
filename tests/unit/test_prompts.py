"""Unit tests for prompt loading and validation (TRD §10, IMPLEMENTATION_PLAN P5-T1)."""
from pathlib import Path

from falcon.domain.types import Ecosystem
from falcon.monitor.prompts import load_prompts


def test_load_real_prompts_files() -> None:
    """Verify that both supplied prompt files load cleanly with 200 prompts each and 0 skipped."""
    pypi_path = Path("data/prompts/prompts_pypi.jsonl")
    npm_path = Path("data/prompts/prompts_npm.jsonl")

    assert pypi_path.is_file(), "prompts_pypi.jsonl missing"
    assert npm_path.is_file(), "prompts_npm.jsonl missing"

    pypi_records, pypi_skipped, pypi_sha256 = load_prompts(pypi_path)
    assert len(pypi_records) == 200
    assert pypi_skipped == 0
    assert len(pypi_sha256) == 64
    assert all(r.ecosystem == Ecosystem.PYPI for r in pypi_records)
    assert all(r.id.startswith("py-") for r in pypi_records)

    npm_records, npm_skipped, npm_sha256 = load_prompts(npm_path)
    assert len(npm_records) == 200
    assert npm_skipped == 0
    assert len(npm_sha256) == 64
    assert all(r.ecosystem == Ecosystem.NPM for r in npm_records)
    assert all(r.id.startswith("js-") for r in npm_records)


def test_load_prompts_invalid_lines_skipped(tmp_path: Path) -> None:
    """Invalid lines (malformed JSON, missing fields, bad ecosystem) are skipped and counted."""
    bad_file = tmp_path / "bad_prompts.jsonl"
    lines = [
        '{"id": "p1", "ecosystem": "pypi", "language": "py", "category": "web", "text": "OK"}',
        "NOT VALID JSON",
        '{"id": "p2", "ecosystem": "pypi", "language": "py"}',  # missing fields
        '{"id": "p3", "ecosystem": "bad_eco", "language": "py", "category": "web", "text": "X"}',
        '{"id": "p4", "ecosystem": "npm", "language": "js", "category": "web", "text": "npm OK"}',
        "   ",  # empty line
    ]
    bad_file.write_text("\n".join(lines), encoding="utf-8")

    records, skipped_count, sha256_hash = load_prompts(bad_file)
    assert len(records) == 2
    # 3 invalid lines: bad JSON, missing fields, bad ecosystem
    assert skipped_count == 3
    assert records[0].id == "p1"
    assert records[1].id == "p4"
    assert len(sha256_hash) == 64
