"""Falcon CLI main entry point."""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

import typer

from falcon.cli.render import format_verdict_json, format_verdict_text
from falcon.config import load_config
from falcon.domain.errors import InvalidIdentifier, ModelNotAvailable, UnsupportedEcosystem
from falcon.domain.types import Candidate, Ecosystem, Source, Tier
from falcon.logging import setup_logging
from falcon.pipeline import Deps, run_check
from falcon.storage.db import get_engine, run_migrations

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


@app.command("check")
def check_command(
    ctx: typer.Context,
    identifier: str = typer.Argument(..., help="Package identifier to check"),
    ecosystem: str = typer.Option(..., "-e", "--ecosystem", help="Ecosystem: pypi or npm"),
    no_cache: bool = typer.Option(False, "--no-cache", help="Bypass registry cache"),
    json_output: bool = typer.Option(False, "--json", help="Output machine-readable JSON"),
    verbose: bool = typer.Option(False, "-v", "--verbose", help="Enable verbose output"),
    db: Optional[Path] = typer.Option(None, "--db", help="Path to SQLite database file"),
) -> None:
    """Verify a package identifier against registries and predictive models (TRD §5.2).

    Exit codes:
      0: LOW risk
     10: REVIEW recommended
     20: HIGH risk (likely hallucinated or anomalous)
      2: Invalid identifier or unsupported ecosystem
     30: Error (model missing or pipeline failure)
    """
    is_json = json_output or (
        ctx.parent is not None and bool(ctx.parent.params.get("json_output"))
    )
    is_verbose = verbose or (
        ctx.parent is not None and bool(ctx.parent.params.get("verbose"))
    )
    db_path = db or (
        ctx.parent.params.get("db") if ctx.parent is not None else None
    )

    eco_clean = ecosystem.strip().lower()
    if eco_clean not in ("pypi", "npm"):
        err_msg = f"Unsupported ecosystem: '{ecosystem}'. Must be 'pypi' or 'npm'."
        if is_json:
            typer.echo(json.dumps({"error": {"code": "UNSUPPORTED_ECOSYSTEM", "message": err_msg}}))
        else:
            typer.echo(f"Error: {err_msg}", err=True)
        raise typer.Exit(code=2)

    eco = Ecosystem(eco_clean)
    cfg = load_config()
    target_db = db_path or Path(cfg.db_path)
    engine = get_engine(target_db)
    run_migrations(engine)

    cand = Candidate(
        raw=identifier,
        ecosystem=eco,
        normalized=identifier,
        source=Source.CLI,
    )
    deps = Deps(engine=engine, bypass_cache=no_cache)

    try:
        verdict = run_check(cand, deps)
    except (InvalidIdentifier, UnsupportedEcosystem) as exc:
        code_str = (
            "INVALID_IDENTIFIER" if isinstance(exc, InvalidIdentifier) else "UNSUPPORTED_ECOSYSTEM"
        )
        if is_json:
            typer.echo(json.dumps({"error": {"code": code_str, "message": str(exc)}}))
        else:
            typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2)
    except ModelNotAvailable as exc:
        if is_json:
            typer.echo(json.dumps({"error": {"code": "MODEL_NOT_AVAILABLE", "message": str(exc)}}))
        else:
            typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=30)
    except Exception as exc:
        if is_json:
            typer.echo(json.dumps({"error": {"code": "INTERNAL_ERROR", "message": str(exc)}}))
        else:
            typer.echo(f"Internal error: {exc}", err=True)
        raise typer.Exit(code=30)

    if is_json:
        typer.echo(format_verdict_json(verdict, cand))
    else:
        typer.echo(format_verdict_text(verdict, cand, verbose=is_verbose))

    if verdict.tier == Tier.LOW:
        raise typer.Exit(code=0)
    elif verdict.tier == Tier.REVIEW:
        raise typer.Exit(code=10)
    elif verdict.tier == Tier.HIGH:
        raise typer.Exit(code=20)
    else:
        raise typer.Exit(code=30)


@app.command("serve")
def serve_command(
    ctx: typer.Context,
    host: str = typer.Option("127.0.0.1", "--host", help="Host interface to bind"),
    port: int = typer.Option(8765, "--port", help="Port to listen on"),
    db: Optional[Path] = typer.Option(None, "--db", help="Path to SQLite database file"),
) -> None:
    """Run the Falcon local HTTP API server (TRD §5.1, §14)."""
    import uvicorn

    from falcon.api.app import create_app

    cfg = load_config()
    db_path = db or (
        ctx.parent.params.get("db") if ctx.parent is not None else None
    ) or Path(cfg.db_path)
    engine = get_engine(db_path)
    run_migrations(engine)
    api_app = create_app(engine)
    typer.echo(f"Starting Falcon API on {host}:{port}")
    uvicorn.run(api_app, host=host, port=port)


if __name__ == "__main__":
    app()
