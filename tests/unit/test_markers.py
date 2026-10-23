"""Verification of pytest live marker configuration (NFR-10)."""
import pytest


@pytest.mark.live
def test_live_marker_skipped_by_default() -> None:
    """Live network tests must be marked @pytest.mark.live and skipped by default."""
    pytest.fail("Live network test was executed, but must be skipped by default.")
