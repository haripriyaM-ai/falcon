"""Tests for Falcon configuration loading and precedence."""
from pathlib import Path

import pytest

from falcon.config import FalconConfig, load_config


def test_default_config() -> None:
    """Verifies default values per TRD §16 and binding assumptions."""
    cfg = FalconConfig()
    assert cfg.db_path == Path("./var/falcon.db")
    assert cfg.api.host == "127.0.0.1"
    assert cfg.api.port == 8765
    assert cfg.registry.timeout_s == 3.0
    assert cfg.registry.retries == 2
    assert cfg.registry.rate_per_s == 5.0
    assert cfg.cache.ttl_resolves_h == 24
    assert cfg.cache.ttl_not_found_h == 1
    assert cfg.cli.fail_mode == "review"
    assert cfg.monitor.k_runs == 2
    assert cfg.monitor.temperature == 0.7
    assert cfg.models.dir == Path("./models")
    assert cfg.popular_names_n == 5000
    assert cfg.b_reference.train_per_ecosystem == 20000
    assert cfg.b_reference.test_per_ecosystem == 5000


def test_config_precedence_file_overrides_defaults(tmp_path: Path) -> None:
    """Verifies that falcon.toml file overrides built-in defaults."""
    toml_content = """
    db_path = "./custom/falcon.db"
    popular_names_n = 2500

    [api]
    host = "0.0.0.0"
    port = 9000

    [registry]
    timeout_s = 4.5
    retries = 3
    rate_per_s = 3.0

    [cache]
    ttl_resolves_h = 48
    ttl_not_found_h = 2

    [cli]
    fail_mode = "review"

    [monitor]
    k_runs = 3
    temperature = 0.5

    [models]
    dir = "./custom_models"

    [b_reference]
    train_per_ecosystem = 10000
    test_per_ecosystem = 2500
    """
    cfg_file = tmp_path / "falcon.toml"
    cfg_file.write_text(toml_content, encoding="utf-8")

    cfg = load_config(config_path=cfg_file)
    assert cfg.db_path == Path("./custom/falcon.db")
    assert cfg.popular_names_n == 2500
    assert cfg.api.host == "0.0.0.0"
    assert cfg.api.port == 9000
    assert cfg.registry.timeout_s == 4.5
    assert cfg.registry.retries == 3
    assert cfg.registry.rate_per_s == 3.0
    assert cfg.cache.ttl_resolves_h == 48
    assert cfg.cache.ttl_not_found_h == 2
    assert cfg.cli.fail_mode == "review"
    assert cfg.monitor.k_runs == 3
    assert cfg.monitor.temperature == 0.5
    assert cfg.models.dir == Path("./custom_models")
    assert cfg.b_reference.train_per_ecosystem == 10000
    assert cfg.b_reference.test_per_ecosystem == 2500


def test_config_precedence_env_overrides_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verifies that FALCON_* environment variables override configuration file (file < env)."""
    toml_content = """
    db_path = "./file/falcon.db"
    popular_names_n = 2000

    [api]
    host = "127.0.0.2"
    port = 8888

    [registry]
    timeout_s = 2.0
    retries = 1
    rate_per_s = 2.0

    [cache]
    ttl_resolves_h = 12
    ttl_not_found_h = 4

    [cli]
    fail_mode = "review"

    [monitor]
    k_runs = 5
    temperature = 0.2

    [models]
    dir = "./file_models"

    [b_reference]
    train_per_ecosystem = 5000
    test_per_ecosystem = 1000
    """
    cfg_file = tmp_path / "falcon.toml"
    cfg_file.write_text(toml_content, encoding="utf-8")

    # Set environment variables to test env override
    monkeypatch.setenv("FALCON_DB_PATH", "./env/falcon.db")
    monkeypatch.setenv("FALCON_API_HOST", "127.0.0.99")
    monkeypatch.setenv("FALCON_API_PORT", "9999")
    monkeypatch.setenv("FALCON_REGISTRY_TIMEOUT_S", "5.0")
    monkeypatch.setenv("FALCON_REGISTRY_RETRIES", "4")
    monkeypatch.setenv("FALCON_REGISTRY_RATE_PER_S", "10.0")
    monkeypatch.setenv("FALCON_CACHE_TTL_RESOLVES_H", "72")
    monkeypatch.setenv("FALCON_CACHE_TTL_NOT_FOUND_H", "6")
    monkeypatch.setenv("FALCON_CLI_FAIL_MODE", "review")
    monkeypatch.setenv("FALCON_MONITOR_K_RUNS", "7")
    monkeypatch.setenv("FALCON_MONITOR_TEMPERATURE", "0.9")
    monkeypatch.setenv("FALCON_MODELS_DIR", "./env_models")
    monkeypatch.setenv("FALCON_POPULAR_NAMES_N", "8000")
    monkeypatch.setenv("FALCON_B_REFERENCE_TRAIN_PER_ECOSYSTEM", "30000")
    monkeypatch.setenv("FALCON_B_REFERENCE_TEST_PER_ECOSYSTEM", "6000")

    cfg = load_config(config_path=cfg_file)

    # All values should match env overrides, not file or default
    assert cfg.db_path == Path("./env/falcon.db")
    assert cfg.api.host == "127.0.0.99"
    assert cfg.api.port == 9999
    assert cfg.registry.timeout_s == 5.0
    assert cfg.registry.retries == 4
    assert cfg.registry.rate_per_s == 10.0
    assert cfg.cache.ttl_resolves_h == 72
    assert cfg.cache.ttl_not_found_h == 6
    assert cfg.cli.fail_mode == "review"
    assert cfg.monitor.k_runs == 7
    assert cfg.monitor.temperature == 0.9
    assert cfg.models.dir == Path("./env_models")
    assert cfg.popular_names_n == 8000
    assert cfg.b_reference.train_per_ecosystem == 30000
    assert cfg.b_reference.test_per_ecosystem == 6000


def test_config_sources_file_and_env_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verifies [sources] TOML keys and FALCON_SOURCES_* env overrides."""
    cfg_file = tmp_path / "falcon.toml"
    cfg_file.write_text(
        '[sources]\npypi_n2_popular_url = "https://hugovk.dev/custom.json"\n',
        encoding="utf-8",
    )
    cfg = load_config(config_path=cfg_file)
    assert cfg.sources.pypi_n2_popular_url == "https://hugovk.dev/custom.json"

    monkeypatch.setenv("FALCON_SOURCES_PYPI_N2_POPULAR_URL", "https://hugovk.dev/env.json")
    cfg_env = load_config(config_path=cfg_file)
    assert cfg_env.sources.pypi_n2_popular_url == "https://hugovk.dev/env.json"
