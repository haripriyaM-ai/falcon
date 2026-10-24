"""Registry adapter protocol per TRD §5.3."""
from __future__ import annotations

from typing import Protocol

from falcon.domain.types import Ecosystem, RegistryResult


class RegistryAdapter(Protocol):
    """Protocol for ecosystem-specific package registry adapters."""

    ecosystem: Ecosystem

    def normalize(self, raw: str) -> str:
        """Normalize raw identifier for this ecosystem."""
        ...

    def validate(self, normalized: str) -> None:
        """Validate normalized identifier, raising InvalidIdentifier on violation."""
        ...

    def lookup(self, normalized: str, *, bypass_cache: bool = False) -> RegistryResult:
        """Look up package in the registry or cache, returning RegistryResult."""
        ...
