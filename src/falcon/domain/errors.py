"""Domain errors for Falcon per TRD §4."""
from __future__ import annotations


class FalconError(Exception):
    """Base exception for all Falcon domain errors."""

    pass


class InvalidIdentifier(FalconError):
    """Raised when an identifier does not conform to the ecosystem's valid naming rules."""

    pass


class UnsupportedEcosystem(FalconError):
    """Raised when a candidate or request specifies an ecosystem other than PyPI or npm."""

    pass


class ModelNotAvailable(FalconError):
    """Raised when a required model (A or B) is not active, missing artifacts, or tampered."""

    pass


class InternalError(FalconError):
    """Raised on internal system, database, or unexpected unhandled pipeline failures."""

    pass
