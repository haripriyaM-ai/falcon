"""Unit tests for external positive-list import (TRD §12.1, APP_FLOW F9, P6-T2, A21, A32)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from falcon.cli.main import app
from falcon.data.external_import import (
    get_external_staging_dir,
    import_external_list,
    parse_external_file,
    resolve_external_source_kind,
)
from falcon.data.sources import load_staged_external_sources
from falcon.domain.types import Ecosystem

runner = CliRunner()


def test_resolve_external_source_kind() -> None:
    """Resolve --source and --kind into canonical external_* tags."""
    assert resolve_external_source_kind("external") == "external_spracklen"
    assert resolve_external_source_kind("external", "external_depscope") == "external_depscope"
    assert resolve_external_source_kind("external_spracklen") == "external_spracklen"
    assert resolve_external_source_kind("external_depscope") == "external_depscope"

    with pytest.raises(ValueError, match="Unsupported"):
        resolve_external_source_kind("probe")
    with pytest.raises(ValueError, match="Conflicting"):
        resolve_external_source_kind("external_spracklen", "external_depscope")


def test_parse_external_csv_with_header_and_separation(tmp_path: Path) -> None:
    """CSV with header normalizes per ecosystem, skips invalid, and separates PyPI/npm."""
    csv_file = tmp_path / "external.csv"
    csv_file.write_text(
        "ecosystem,name\n"
        "pypi,Fast_Date.Utils\n"
        "pypi,fast-date-utils\n"
        "npm,@Scope/Hallucinated_Lib\n"
        "pypi,http://invalid-url.example/x\n"
        "cargo,serde-fake\n",
        encoding="utf-8",
    )

    parsed = parse_external_file(csv_file, source_kind="external_spracklen")
    assert parsed.pypi_count == 1
    assert parsed.npm_count == 1
    assert parsed.duplicates_skipped == 1
    assert parsed.skipped_invalid == 2
    assert [(r.ecosystem, r.normalized_name, r.source_kind, r.label) for r in parsed.records] == [
        (Ecosystem.PYPI, "fast-date-utils", "external_spracklen", 1),
        (Ecosystem.NPM, "@scope/hallucinated_lib", "external_spracklen", 1),
    ]


def test_parse_external_jsonl_and_txt(tmp_path: Path) -> None:
    """Supports JSONL mixed records and single-ecosystem TXT files."""
    jsonl_file = tmp_path / "depscope.jsonl"
    jsonl_file.write_text(
        "\n".join(
            [
                json.dumps({"ecosystem": "pypi", "name": "Py_Fake_One"}),
                json.dumps({"ecosystem": "npm", "normalized_name": "npm-fake-one"}),
                "not-json-plain-without-eco",
            ]
        ),
        encoding="utf-8",
    )
    res_jsonl = parse_external_file(jsonl_file, source_kind="external_depscope")
    assert res_jsonl.pypi_count == 1
    assert res_jsonl.npm_count == 1
    assert res_jsonl.skipped_invalid == 1

    txt_file = tmp_path / "pypi_only.txt"
    txt_file.write_text("# comment\nFoo_One\nbar.two\n", encoding="utf-8")
    res_txt = parse_external_file(
        txt_file, source_kind="external_spracklen", ecosystem=Ecosystem.PYPI
    )
    assert res_txt.pypi_count == 2
    assert res_txt.npm_count == 0
    assert [r.normalized_name for r in res_txt.records] == ["foo-one", "bar-two"]


def test_import_external_list_staging_and_idempotency(tmp_path: Path) -> None:
    """Staged external imports persist locally, merge idempotently, and reload cleanly."""
    staging_dir = get_external_staging_dir(tmp_path / "falcon.db")
    f1 = tmp_path / "batch1.csv"
    f1.write_text("pypi,Alpha_Fake\nnpm,beta-fake\n", encoding="utf-8")

    s1 = import_external_list(f1, source="external", staging_dir=staging_dir)
    assert s1.source_kind == "external_spracklen"
    assert s1.newly_added == 2
    assert s1.total_staged == 2
    assert s1.pypi_count == 1
    assert s1.npm_count == 1
    assert s1.staging_file.is_file()

    # Second import with 1 overlap and 1 new PyPI entry
    f2 = tmp_path / "batch2.csv"
    f2.write_text("pypi,alpha-fake\npypi,gamma-fake\n", encoding="utf-8")
    s2 = import_external_list(f2, source="external", staging_dir=staging_dir)
    assert s2.newly_added == 1
    assert s2.total_staged == 3
    assert s2.pypi_count == 2
    assert s2.npm_count == 1

    loaded = load_staged_external_sources(staging_dir)
    assert len(loaded) == 1
    assert loaded[0].source_kind == "external_spracklen"
    assert loaded[0].available is True
    assert [(c.ecosystem, c.normalized_name, c.label) for c in loaded[0].candidates] == [
        (Ecosystem.NPM, "beta-fake", 1),
        (Ecosystem.PYPI, "alpha-fake", 1),
        (Ecosystem.PYPI, "gamma-fake", 1),
    ]


def test_cli_data_import_commands_and_errors(tmp_path: Path) -> None:
    """CLI `falcon data import` supports --source external, --json, and exits 2 on bad input."""
    db_file = tmp_path / "cli_import.db"
    ext_file = tmp_path / "list.jsonl"
    ext_file.write_text(
        json.dumps({"ecosystem": "pypi", "name": "Hallucinated_Pkg"})
        + "\n"
        + json.dumps({"ecosystem": "npm", "name": "Fake-Js-Lib"})
        + "\n",
        encoding="utf-8",
    )

    res = runner.invoke(
        app,
        [
            "data",
            "import",
            "--source",
            "external",
            "--file",
            str(ext_file),
            "--json",
            "--db",
            str(db_file),
        ],
    )
    assert res.exit_code == 0
    payload = json.loads(res.stdout)
    assert payload["source_kind"] == "external_spracklen"
    assert payload["newly_added"] == 2
    assert payload["pypi_count"] == 1
    assert payload["npm_count"] == 1
    assert Path(payload["staging_file"]).is_file()

    # DepScope tagging via --kind
    txt_file = tmp_path / "dep.txt"
    txt_file.write_text("ds-fake-pkg\n", encoding="utf-8")
    res_dep = runner.invoke(
        app,
        [
            "data",
            "import",
            "--source",
            "external",
            "--kind",
            "external_depscope",
            "--ecosystem",
            "npm",
            "--file",
            str(txt_file),
            "--db",
            str(db_file),
        ],
    )
    assert res_dep.exit_code == 0
    assert "external_depscope" in res_dep.stdout
    assert "npm=1" in res_dep.stdout

    # Error cases -> exit 2
    res_missing = runner.invoke(
        app,
        ["data", "import", "--source", "external", "--file", str(tmp_path / "nope.csv")],
    )
    assert res_missing.exit_code == 2

    res_bad_src = runner.invoke(
        app,
        ["data", "import", "--source", "n2_popular", "--file", str(ext_file)],
    )
    assert res_bad_src.exit_code == 2

    bad_file = tmp_path / "empty.txt"
    bad_file.write_text("# only comments\n", encoding="utf-8")
    res_empty = runner.invoke(
        app,
        [
            "data",
            "import",
            "--source",
            "external",
            "--ecosystem",
            "pypi",
            "--file",
            str(bad_file),
            "--db",
            str(db_file),
        ],
    )
    assert res_empty.exit_code == 2
