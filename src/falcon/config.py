"""Configuration management for Falcon.

Loads configuration from falcon.toml and supports FALCON_* environment variable overrides
with precedence: defaults < file < environment.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class ApiConfig:
    host: str = "127.0.0.1"
    port: int = 8765


@dataclass
class RegistryConfig:
    timeout_s: float = 3.0
    retries: int = 2
    rate_per_s: float = 5.0


@dataclass
class CacheConfig:
    ttl_resolves_h: int = 24
    ttl_not_found_h: int = 1


@dataclass
class CliConfig:
    fail_mode: str = "review"


@dataclass
class MonitorConfig:
    k_runs: int = 2
    temperature: float = 0.7


@dataclass
class ModelsConfig:
    dir: Path = field(default_factory=lambda: Path("./models"))


@dataclass
class BReferenceConfig:
    train_per_ecosystem: int = 20000
    test_per_ecosystem: int = 5000


@dataclass
class DataConfig:
    """Dataset build configuration (TRD §12.2, A45)."""

    min_stratum_size: int = 20
    n2_limit: int = 500
    n3_limit: int = 500
    n4_limit: int = 100
    include_b_ref: bool = False


@dataclass
class SourcesConfig:
    """Verified public dataset source URLs (TRD §12.1, A20, A33; verified 2026-12-01)."""

    pypi_n2_popular_url: str = (
        "https://hugovk.dev/top-pypi-packages/top-pypi-packages-30-days.min.json"
    )
    pypi_n3_random_url: str = "https://pypi.org/simple/"
    pypi_n4_recent_url: str = "https://pypi.org/rss/packages.xml"
    npm_n2_search_url: str = "https://registry.npmjs.org/-/v1/search"
    npm_n2_downloads_url: str = "https://api.npmjs.org/downloads/point/last-month"
    npm_n3_all_docs_url: str = "https://replicate.npmjs.com/_all_docs"
    npm_n3_fallback_url: str = "https://cdn.jsdelivr.net/npm/all-the-package-names/names.json"
    npm_n4_recent_url: str = "https://replicate.npmjs.com/_changes"


@dataclass
class FalconConfig:
    db_path: Path = field(default_factory=lambda: Path("./var/falcon.db"))
    api: ApiConfig = field(default_factory=ApiConfig)
    registry: RegistryConfig = field(default_factory=RegistryConfig)
    cache: CacheConfig = field(default_factory=CacheConfig)
    cli: CliConfig = field(default_factory=CliConfig)
    monitor: MonitorConfig = field(default_factory=MonitorConfig)
    models: ModelsConfig = field(default_factory=ModelsConfig)
    popular_names_n: int = 5000
    b_reference: BReferenceConfig = field(default_factory=BReferenceConfig)
    data: DataConfig = field(default_factory=DataConfig)
    sources: SourcesConfig = field(default_factory=SourcesConfig)


def _apply_dict(cfg: FalconConfig, data: dict[str, Any]) -> None:
    """Apply dictionary values (from TOML file) to FalconConfig."""
    if "db_path" in data:
        cfg.db_path = Path(data["db_path"])
    if "popular_names_n" in data:
        cfg.popular_names_n = int(data["popular_names_n"])

    api_dict = data.get("api", {})
    if "host" in api_dict:
        cfg.api.host = str(api_dict["host"])
    if "port" in api_dict:
        cfg.api.port = int(api_dict["port"])

    reg_dict = data.get("registry", {})
    if "timeout_s" in reg_dict:
        cfg.registry.timeout_s = float(reg_dict["timeout_s"])
    if "retries" in reg_dict:
        cfg.registry.retries = int(reg_dict["retries"])
    if "rate_per_s" in reg_dict:
        cfg.registry.rate_per_s = float(reg_dict["rate_per_s"])

    cache_dict = data.get("cache", {})
    if "ttl_resolves_h" in cache_dict:
        cfg.cache.ttl_resolves_h = int(cache_dict["ttl_resolves_h"])
    if "ttl_not_found_h" in cache_dict:
        cfg.cache.ttl_not_found_h = int(cache_dict["ttl_not_found_h"])

    cli_dict = data.get("cli", {})
    if "fail_mode" in cli_dict:
        cfg.cli.fail_mode = str(cli_dict["fail_mode"])

    mon_dict = data.get("monitor", {})
    if "k_runs" in mon_dict:
        cfg.monitor.k_runs = int(mon_dict["k_runs"])
    if "temperature" in mon_dict:
        cfg.monitor.temperature = float(mon_dict["temperature"])

    models_dict = data.get("models", {})
    if "dir" in models_dict:
        cfg.models.dir = Path(models_dict["dir"])

    b_ref_dict = data.get("b_reference", {})
    if "train_per_ecosystem" in b_ref_dict:
        cfg.b_reference.train_per_ecosystem = int(b_ref_dict["train_per_ecosystem"])
    if "test_per_ecosystem" in b_ref_dict:
        cfg.b_reference.test_per_ecosystem = int(b_ref_dict["test_per_ecosystem"])

    data_dict = data.get("data", {})
    if "min_stratum_size" in data_dict:
        cfg.data.min_stratum_size = int(data_dict["min_stratum_size"])
    if "n2_limit" in data_dict:
        cfg.data.n2_limit = int(data_dict["n2_limit"])
    if "n3_limit" in data_dict:
        cfg.data.n3_limit = int(data_dict["n3_limit"])
    if "n4_limit" in data_dict:
        cfg.data.n4_limit = int(data_dict["n4_limit"])
    if "include_b_ref" in data_dict:
        cfg.data.include_b_ref = bool(data_dict["include_b_ref"])

    src_dict = data.get("sources", {})
    for key in (
        "pypi_n2_popular_url",
        "pypi_n3_random_url",
        "pypi_n4_recent_url",
        "npm_n2_search_url",
        "npm_n2_downloads_url",
        "npm_n3_all_docs_url",
        "npm_n3_fallback_url",
        "npm_n4_recent_url",
    ):
        if key in src_dict:
            setattr(cfg.sources, key, str(src_dict[key]))


def _apply_env(cfg: FalconConfig) -> None:
    """Apply FALCON_* environment variable overrides."""
    # Mapping of env variable names to setters
    env = os.environ

    if "FALCON_DB_PATH" in env:
        cfg.db_path = Path(env["FALCON_DB_PATH"])
    if "FALCON_POPULAR_NAMES_N" in env:
        cfg.popular_names_n = int(env["FALCON_POPULAR_NAMES_N"])

    # API
    if "FALCON_API_HOST" in env or "FALCON_API__HOST" in env:
        cfg.api.host = env.get("FALCON_API_HOST") or env["FALCON_API__HOST"]
    if "FALCON_API_PORT" in env or "FALCON_API__PORT" in env:
        val = env.get("FALCON_API_PORT") or env["FALCON_API__PORT"]
        cfg.api.port = int(val)

    # Registry
    if "FALCON_REGISTRY_TIMEOUT_S" in env or "FALCON_REGISTRY__TIMEOUT_S" in env:
        val = env.get("FALCON_REGISTRY_TIMEOUT_S") or env["FALCON_REGISTRY__TIMEOUT_S"]
        cfg.registry.timeout_s = float(val)
    if "FALCON_REGISTRY_RETRIES" in env or "FALCON_REGISTRY__RETRIES" in env:
        val = env.get("FALCON_REGISTRY_RETRIES") or env["FALCON_REGISTRY__RETRIES"]
        cfg.registry.retries = int(val)
    if "FALCON_REGISTRY_RATE_PER_S" in env or "FALCON_REGISTRY__RATE_PER_S" in env:
        val = env.get("FALCON_REGISTRY_RATE_PER_S") or env["FALCON_REGISTRY__RATE_PER_S"]
        cfg.registry.rate_per_s = float(val)

    # Cache
    if "FALCON_CACHE_TTL_RESOLVES_H" in env or "FALCON_CACHE__TTL_RESOLVES_H" in env:
        val = env.get("FALCON_CACHE_TTL_RESOLVES_H") or env["FALCON_CACHE__TTL_RESOLVES_H"]
        cfg.cache.ttl_resolves_h = int(val)
    if "FALCON_CACHE_TTL_NOT_FOUND_H" in env or "FALCON_CACHE__TTL_NOT_FOUND_H" in env:
        val = env.get("FALCON_CACHE_TTL_NOT_FOUND_H") or env["FALCON_CACHE__TTL_NOT_FOUND_H"]
        cfg.cache.ttl_not_found_h = int(val)

    # CLI
    if "FALCON_CLI_FAIL_MODE" in env or "FALCON_CLI__FAIL_MODE" in env:
        cfg.cli.fail_mode = env.get("FALCON_CLI_FAIL_MODE") or env["FALCON_CLI__FAIL_MODE"]

    # Monitor
    if "FALCON_MONITOR_K_RUNS" in env or "FALCON_MONITOR__K_RUNS" in env:
        val = env.get("FALCON_MONITOR_K_RUNS") or env["FALCON_MONITOR__K_RUNS"]
        cfg.monitor.k_runs = int(val)
    if "FALCON_MONITOR_TEMPERATURE" in env or "FALCON_MONITOR__TEMPERATURE" in env:
        val = env.get("FALCON_MONITOR_TEMPERATURE") or env["FALCON_MONITOR__TEMPERATURE"]
        cfg.monitor.temperature = float(val)

    # Models
    if "FALCON_MODELS_DIR" in env or "FALCON_MODELS__DIR" in env:
        val = env.get("FALCON_MODELS_DIR") or env["FALCON_MODELS__DIR"]
        cfg.models.dir = Path(val)

    # B_REF sample sizes
    b_train_env = (
        env.get("FALCON_B_REFERENCE_TRAIN_PER_ECOSYSTEM")
        or env.get("FALCON_B_REFERENCE__TRAIN_PER_ECOSYSTEM")
    )
    if b_train_env:
        cfg.b_reference.train_per_ecosystem = int(b_train_env)

    b_test_env = (
        env.get("FALCON_B_REFERENCE_TEST_PER_ECOSYSTEM")
        or env.get("FALCON_B_REFERENCE__TEST_PER_ECOSYSTEM")
    )
    if b_test_env:
        cfg.b_reference.test_per_ecosystem = int(b_test_env)

    # Dataset build
    min_stratum_env = (
        env.get("FALCON_DATA_MIN_STRATUM_SIZE")
        or env.get("FALCON_DATA__MIN_STRATUM_SIZE")
        or env.get("FALCON_MIN_STRATUM_SIZE")
    )
    if min_stratum_env:
        cfg.data.min_stratum_size = int(min_stratum_env)
    n2_env = env.get("FALCON_DATA_N2_LIMIT") or env.get("FALCON_DATA__N2_LIMIT")
    if n2_env:
        cfg.data.n2_limit = int(n2_env)
    n3_env = env.get("FALCON_DATA_N3_LIMIT") or env.get("FALCON_DATA__N3_LIMIT")
    if n3_env:
        cfg.data.n3_limit = int(n3_env)
    n4_env = env.get("FALCON_DATA_N4_LIMIT") or env.get("FALCON_DATA__N4_LIMIT")
    if n4_env:
        cfg.data.n4_limit = int(n4_env)

    # Dataset source URLs
    for key in (
        "pypi_n2_popular_url",
        "pypi_n3_random_url",
        "pypi_n4_recent_url",
        "npm_n2_search_url",
        "npm_n2_downloads_url",
        "npm_n3_all_docs_url",
        "npm_n3_fallback_url",
        "npm_n4_recent_url",
    ):
        upper = key.upper()
        src_val = env.get(f"FALCON_SOURCES_{upper}") or env.get(f"FALCON_SOURCES__{upper}")
        if src_val:
            setattr(cfg.sources, key, src_val)


def load_config(config_path: Path | str | None = None) -> FalconConfig:
    """Load configuration with precedence: defaults < config file < env vars."""
    cfg = FalconConfig()

    # Determine file path
    target_path: Path | None = None
    if config_path is not None:
        target_path = Path(config_path)
    elif "FALCON_CONFIG" in os.environ:
        target_path = Path(os.environ["FALCON_CONFIG"])
    elif Path("falcon.toml").is_file():
        target_path = Path("falcon.toml")

    # Load from file if exists
    if target_path and target_path.is_file():
        with open(target_path, "rb") as f:
            data = tomllib.load(f)
        _apply_dict(cfg, data)

    # Apply environment variable overrides
    _apply_env(cfg)

    return cfg
