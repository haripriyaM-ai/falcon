"""Identifier normalisation and validation per TRD §6.1, FR-03, AC-03.1–03.3."""
from __future__ import annotations

import re

from falcon.domain.errors import InvalidIdentifier, UnsupportedEcosystem
from falcon.domain.types import Ecosystem, EvidenceItem

_MAX_IDENTIFIER_LENGTH = 214

# PEP 508 name grammar: starts & ends with alphanumeric, middle allows [a-zA-Z0-9._-]
_PYPI_PEP508_PATTERN = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9._-]*[a-zA-Z0-9])?$")

# npm name grammar from TRD §6.1:
# ^(@[a-z0-9-~][a-z0-9-._~]*/)?[a-z0-9-~][a-z0-9-._~]*$
_NPM_PATTERN = re.compile(r"^(@[a-z0-9-~][a-z0-9-._~]*/)?[a-z0-9-~][a-z0-9-._~]*$")


def _resolve_ecosystem(ecosystem: Ecosystem | str) -> Ecosystem:
    if isinstance(ecosystem, Ecosystem):
        return ecosystem
    try:
        return Ecosystem(ecosystem.strip().lower())
    except ValueError as err:
        raise UnsupportedEcosystem(f"Unsupported ecosystem: {ecosystem}") from err


def _pre_validate(raw: str) -> str:
    """Pre-validation checks common to all ecosystems before network calls (TRD §6.1)."""
    if not raw or not raw.strip():
        raise InvalidIdentifier("Identifier cannot be empty or only whitespace")

    stripped = raw.strip()

    if len(stripped) > _MAX_IDENTIFIER_LENGTH:
        raise InvalidIdentifier(
            f"Identifier exceeds maximum length of {_MAX_IDENTIFIER_LENGTH} characters "
            f"({len(stripped)} chars)"
        )

    # Reject whitespace inside identifier
    if re.search(r"\s", stripped):
        raise InvalidIdentifier("Identifier cannot contain whitespace")

    # Reject URLs / schemes
    if "://" in stripped:
        raise InvalidIdentifier("Identifier cannot be a URL or contain a URL scheme")

    # Reject control characters
    if any(ord(c) < 32 or ord(c) == 127 for c in stripped):
        raise InvalidIdentifier("Identifier cannot contain control characters")

    return stripped


def validate_identifier(raw: str, ecosystem: Ecosystem | str) -> None:
    """Validate that raw identifier is well-formed for the given ecosystem.

    Raises:
        InvalidIdentifier: If identifier violates naming rules.
        UnsupportedEcosystem: If ecosystem is not 'pypi' or 'npm'.
    """
    eco = _resolve_ecosystem(ecosystem)
    stripped = _pre_validate(raw)

    if eco == Ecosystem.PYPI:
        # Reject path separators
        if "/" in stripped or "\\" in stripped:
            raise InvalidIdentifier("PyPI identifiers cannot contain path separators ('/' or '\\')")

        if not _PYPI_PEP508_PATTERN.match(stripped):
            raise InvalidIdentifier(
                f"Identifier '{stripped}' does not conform to PEP 508 naming grammar"
            )

    elif eco == Ecosystem.NPM:
        # Reject backslashes
        if "\\" in stripped:
            raise InvalidIdentifier("npm identifiers cannot contain backslashes")

        lower = stripped.lower()
        if not _NPM_PATTERN.match(lower):
            raise InvalidIdentifier(
                f"Identifier '{stripped}' does not conform to npm package naming rules"
            )


def normalize_name(raw: str, ecosystem: Ecosystem | str) -> str:
    """Normalize package identifier according to ecosystem rules (TRD §6.1).

    For PyPI: PEP 503 normalization: re.sub(r"[-_.]+", "-", s).lower()
    For npm: strip and lower-case

    Raises:
        InvalidIdentifier: If raw fails validation.
        UnsupportedEcosystem: If ecosystem is unsupported.
    """
    validate_identifier(raw, ecosystem)
    eco = _resolve_ecosystem(ecosystem)
    stripped = raw.strip()

    if eco == Ecosystem.PYPI:
        return re.sub(r"[-_.]+", "-", stripped).lower()
    elif eco == Ecosystem.NPM:
        return stripped.lower()
    raise UnsupportedEcosystem(f"Unsupported ecosystem: {eco}")


def normalized_changed_evidence(raw: str, normalized: str) -> EvidenceItem | None:
    """Return NORMALIZED_CHANGED evidence item if normalized differs from raw.strip()."""
    if normalized != raw.strip():
        return EvidenceItem(
            code="NORMALIZED_CHANGED",
            message=f"Package identifier '{raw.strip()}' was normalised to '{normalized}'.",
            value={"raw": raw.strip(), "normalized": normalized},
        )
    return None


def normalize_and_validate(
    raw: str, ecosystem: Ecosystem | str
) -> tuple[str, list[EvidenceItem]]:
    """Validate, normalize, and return the normalized name plus any normalization evidence."""
    norm = normalize_name(raw, ecosystem)
    evidence: list[EvidenceItem] = []
    change_ev = normalized_changed_evidence(raw, norm)
    if change_ev is not None:
        evidence.append(change_ev)
    return norm, evidence
