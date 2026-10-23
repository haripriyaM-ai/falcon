"""Falcon CLI main entry point."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import typer

from falcon.config import load_config
from falcon.logging import setup_logging

app = typer.Typer(
    name="falcon",
    help="Falcon: A Predictive Framework for Detecting Hallucinated Software Dependencies",
    no_args_is_help=True,
)


@app.callback()
def main(
    db: Optional[Path] = typer.Option(
        None, "--db", help="Path to SQLite database file"
    ),
    config: Optional[Path] = typer.Option(
        None, "--config", help="Path to configuration TOML file"
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Output machine-readable JSON"
    ),
    verbose: bool = typer.Option(
        False, "-v", "--verbose", help="Enable verbose output"
    ),
) -> None:
    """Falcon: Detecting Hallucinated Software Dependencies in LLM-Assisted Code Generation."""
    _ = load_config(config_path=config)
    log_level = logging.DEBUG if verbose else logging.INFO
    setup_logging(log_file="./var/falcon.log", level=log_level)


if __name__ == "__main__":
    app()
