"""Live fixture recorder for package registries (TRD §6.2, IMPLEMENTATION_PLAN P2-T6).

Run manually with:
    pytest -m live tests/test_record_fixtures.py
"""
import json
from pathlib import Path

import httpx
import pytest

_FIXTURES_DIR = Path(__file__).parent / "fixtures" / "registry"
_USER_AGENT = "falcon/0.1.0 (research project)"


@pytest.mark.live
def test_record_registry_fixtures() -> None:
    """Record real HTTP responses from PyPI and npm registries into tests/fixtures/registry/."""
    _FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": _USER_AGENT}

    targets = [
        ("pypi_200.json", "https://pypi.org/pypi/requests/json", 200),
        ("pypi_404.json", "https://pypi.org/pypi/falcon-nonexistent-package-probe-404/json", 404),
        ("npm_200.json", "https://registry.npmjs.org/express", 200),
        ("npm_scoped_200.json", "https://registry.npmjs.org/@types%2Fnode", 200),
        ("npm_404.json", "https://registry.npmjs.org/falcon-nonexistent-package-probe-404", 404),
    ]

    with httpx.Client(timeout=10.0, headers=headers) as client:
        for filename, url, expected_status in targets:
            resp = client.get(url)
            assert resp.status_code == expected_status, (
                f"Expected HTTP {expected_status} for {url}, got {resp.status_code}"
            )
            out_path = _FIXTURES_DIR / filename
            # Store formatted JSON if parseable, else raw text
            try:
                data = resp.json()
                out_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
            except Exception:
                out_path.write_text(resp.text, encoding="utf-8")
            print(f"Recorded fixture: {out_path.name} from {url} (status {resp.status_code})")
