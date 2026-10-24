"""Tests for identifier normalisation and validation (TRD §6.1, FR-03, AC-03.1–03.3)."""
import pytest

from falcon.domain.errors import InvalidIdentifier, UnsupportedEcosystem
from falcon.domain.types import Ecosystem
from falcon.normalize import (
    normalize_and_validate,
    normalize_name,
    normalized_changed_evidence,
    validate_identifier,
)


class TestPyPINormalization:
    """AC-03.1: PyPI names normalised per PEP 503."""

    def test_pep503_canonical_cases(self) -> None:
        assert normalize_name("Foo_Bar.baz", Ecosystem.PYPI) == "foo-bar-baz"
        assert normalize_name("Foo-Bar", Ecosystem.PYPI) == "foo-bar"
        assert normalize_name("foo---bar", Ecosystem.PYPI) == "foo-bar"
        assert normalize_name("foo._.-bar", Ecosystem.PYPI) == "foo-bar"
        assert normalize_name("Requests", Ecosystem.PYPI) == "requests"
        assert normalize_name("123_456", Ecosystem.PYPI) == "123-456"
        assert normalize_name("a", Ecosystem.PYPI) == "a"

    def test_string_ecosystem_accepted(self) -> None:
        assert normalize_name("Foo_Bar", "pypi") == "foo-bar"

    def test_valid_length_boundary(self) -> None:
        valid_214 = "a" * 214
        assert normalize_name(valid_214, Ecosystem.PYPI) == valid_214


class TestPyPIValidation:
    """AC-03.3: Invalid identifiers raise InvalidIdentifier before any network call."""

    def test_reject_empty_and_whitespace(self) -> None:
        with pytest.raises(InvalidIdentifier):
            validate_identifier("", Ecosystem.PYPI)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("   ", Ecosystem.PYPI)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("foo bar", Ecosystem.PYPI)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("foo\tbar", Ecosystem.PYPI)

    def test_reject_overlength(self) -> None:
        over_214 = "a" * 215
        with pytest.raises(InvalidIdentifier):
            validate_identifier(over_214, Ecosystem.PYPI)

    def test_reject_url_and_schemes(self) -> None:
        with pytest.raises(InvalidIdentifier):
            validate_identifier("http://x", Ecosystem.PYPI)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("https://pypi.org/project/requests", Ecosystem.PYPI)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("git://github.com/foo/bar", Ecosystem.PYPI)

    def test_reject_path_separators(self) -> None:
        with pytest.raises(InvalidIdentifier):
            validate_identifier("a/b", Ecosystem.PYPI)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("a\\b", Ecosystem.PYPI)

    def test_reject_control_characters(self) -> None:
        with pytest.raises(InvalidIdentifier):
            validate_identifier("foo\x00bar", Ecosystem.PYPI)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("foo\nbar", Ecosystem.PYPI)

    def test_reject_invalid_pep508_boundaries(self) -> None:
        with pytest.raises(InvalidIdentifier):
            validate_identifier("-foo", Ecosystem.PYPI)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("_foo", Ecosystem.PYPI)
        with pytest.raises(InvalidIdentifier):
            validate_identifier(".foo", Ecosystem.PYPI)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("foo-", Ecosystem.PYPI)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("foo_", Ecosystem.PYPI)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("foo.", Ecosystem.PYPI)


class TestNpmNormalization:
    """AC-03.2: npm names lower-cased and scoped names accepted."""

    def test_unscoped_names(self) -> None:
        assert normalize_name("express", Ecosystem.NPM) == "express"
        assert normalize_name("Express", Ecosystem.NPM) == "express"
        assert normalize_name("lodash.debounce", Ecosystem.NPM) == "lodash.debounce"
        assert normalize_name("~package", Ecosystem.NPM) == "~package"

    def test_scoped_names(self) -> None:
        assert normalize_name("@Scope/Pkg", Ecosystem.NPM) == "@scope/pkg"
        assert normalize_name("@types/node", Ecosystem.NPM) == "@types/node"
        assert normalize_name("@angular/core", Ecosystem.NPM) == "@angular/core"

    def test_valid_length_boundary(self) -> None:
        valid_214 = "a" * 214
        assert normalize_name(valid_214, Ecosystem.NPM) == valid_214


class TestNpmValidation:
    """AC-03.3: Invalid npm identifiers raise InvalidIdentifier."""

    def test_reject_empty_and_whitespace(self) -> None:
        with pytest.raises(InvalidIdentifier):
            validate_identifier("", Ecosystem.NPM)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("   ", Ecosystem.NPM)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("foo bar", Ecosystem.NPM)

    def test_reject_overlength(self) -> None:
        over_214 = "a" * 215
        with pytest.raises(InvalidIdentifier):
            validate_identifier(over_214, Ecosystem.NPM)

    def test_reject_url(self) -> None:
        with pytest.raises(InvalidIdentifier):
            validate_identifier("http://x", Ecosystem.NPM)

    def test_reject_path_separators_other_than_scope(self) -> None:
        with pytest.raises(InvalidIdentifier):
            validate_identifier("foo/bar", Ecosystem.NPM)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("@scope/pkg/extra", Ecosystem.NPM)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("@scope\\pkg", Ecosystem.NPM)

    def test_reject_leading_dot_or_underscore(self) -> None:
        with pytest.raises(InvalidIdentifier):
            validate_identifier(".foo", Ecosystem.NPM)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("_foo", Ecosystem.NPM)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("@.scope/pkg", Ecosystem.NPM)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("@_scope/pkg", Ecosystem.NPM)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("@scope/.pkg", Ecosystem.NPM)
        with pytest.raises(InvalidIdentifier):
            validate_identifier("@scope/_pkg", Ecosystem.NPM)


class TestEcosystemValidation:
    def test_reject_unsupported_ecosystem(self) -> None:
        with pytest.raises(UnsupportedEcosystem):
            normalize_name("requests", "cargo")
        with pytest.raises(UnsupportedEcosystem):
            validate_identifier("requests", "maven")


class TestNormalizedChangedEvidence:
    def test_evidence_emitted_when_changed(self) -> None:
        ev = normalized_changed_evidence("Foo_Bar.baz", "foo-bar-baz")
        assert ev is not None
        assert ev.code == "NORMALIZED_CHANGED"

    def test_no_evidence_when_unchanged(self) -> None:
        assert normalized_changed_evidence("requests", "requests") is None
        assert normalized_changed_evidence("  requests  ", "requests") is None

    def test_normalize_and_validate_helper(self) -> None:
        norm, evs = normalize_and_validate("Foo_Bar.baz", Ecosystem.PYPI)
        assert norm == "foo-bar-baz"
        assert len(evs) == 1
        assert evs[0].code == "NORMALIZED_CHANGED"

        norm2, evs2 = normalize_and_validate("requests", Ecosystem.PYPI)
        assert norm2 == "requests"
        assert len(evs2) == 0
