"""Unit tests for FakeModelA and FakeModelB (P3-T6)."""
import pytest

from falcon.domain.errors import ModelNotAvailable
from falcon.domain.types import Candidate, Ecosystem, PackageMetadata, Source
from tests.fakes import FakeModelA, FakeModelB


def test_fake_model_a_records_calls_and_returns_output() -> None:
    fake = FakeModelA(score=0.75, model_version_id=10)
    cand = Candidate(
        raw="test-pkg",
        ecosystem=Ecosystem.PYPI,
        normalized="test-pkg",
        source=Source.CLI,
    )
    out = fake.score(cand)
    assert len(fake.calls) == 1
    assert fake.calls[0] == cand
    assert out.model == "A"
    assert out.score == 0.75
    assert out.model_version_id == 10
    assert out.evidence[0].code == "A_SCORE"


def test_fake_model_a_raises_error() -> None:
    fake = FakeModelA(raise_error=ModelNotAvailable("A failed"))
    cand = Candidate(
        raw="test-pkg",
        ecosystem=Ecosystem.PYPI,
        normalized="test-pkg",
        source=Source.CLI,
    )
    with pytest.raises(ModelNotAvailable, match="A failed"):
        fake.score(cand)
    assert len(fake.calls) == 1


def test_fake_model_b_records_calls_and_returns_output() -> None:
    fake = FakeModelB(score=0.98, model_version_id=20)
    cand = Candidate(
        raw="express",
        ecosystem=Ecosystem.NPM,
        normalized="express",
        source=Source.CLI,
    )
    meta = PackageMetadata(name="express")
    out = fake.score(cand, meta)
    assert len(fake.calls) == 1
    assert fake.calls[0] == (cand, meta)
    assert out.model == "B"
    assert out.score == 0.98
    assert out.model_version_id == 20
    assert out.evidence[0].code == "B_SCORE"


def test_fake_model_b_raises_error() -> None:
    fake = FakeModelB(raise_error=ModelNotAvailable("B failed"))
    cand = Candidate(
        raw="express",
        ecosystem=Ecosystem.NPM,
        normalized="express",
        source=Source.CLI,
    )
    meta = PackageMetadata(name="express")
    with pytest.raises(ModelNotAvailable, match="B failed"):
        fake.score(cand, meta)
    assert len(fake.calls) == 1
