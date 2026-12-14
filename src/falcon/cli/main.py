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
from falcon.monitor.probe import run_probe
from falcon.monitor.watchlist import dismiss_watchlist_item, get_watchlist_status
from falcon.pipeline import Deps, run_check
from falcon.storage.db import get_engine, run_migrations
from falcon.storage.repositories import LLMSourcesRepository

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


# -----------------------------------------------------------------------------
# Pip and Npm Install Interception Subcommands (TRD §6.7, APP_FLOW F1, P4-T6)
# -----------------------------------------------------------------------------

pip_app = typer.Typer(
    name="pip",
    help="Intercept pip install and check candidate packages (TRD §6.7, APP_FLOW F1)",
    no_args_is_help=True,
)
npm_app = typer.Typer(
    name="npm",
    help="Intercept npm install and check candidate packages (TRD §6.7, APP_FLOW F1)",
    no_args_is_help=True,
)


def _run_wrapper(
    ctx: typer.Context,
    ecosystem: Ecosystem,
    force: bool,
    yes: bool,
    no_cache: bool,
    json_output: bool,
    installer_cmd: Optional[str],
    db: Optional[Path],
) -> None:
    is_json = json_output
    if not is_json and ctx.parent:
        is_json = bool(ctx.parent.params.get("json_output", False))
        if not is_json and ctx.parent.parent:
            is_json = bool(ctx.parent.parent.params.get("json_output", False))

    target_db = db
    if target_db is None and ctx.parent:
        target_db = ctx.parent.params.get("db")
        if target_db is None and ctx.parent.parent:
            target_db = ctx.parent.parent.params.get("db")
    if target_db is None:
        target_db = Path(load_config().db_path)

    try:
        engine = get_engine(target_db)
        run_migrations(engine)
    except Exception as exc:
        if is_json:
            typer.echo(json.dumps({"error": {"code": "INTERNAL_ERROR", "message": str(exc)}}))
        else:
            typer.echo(f"Database error: {exc}", err=True)
        raise typer.Exit(code=30)

    from falcon.cli.install_wrapper import run_install_wrapper

    exit_code = run_install_wrapper(
        ecosystem=ecosystem,
        raw_args=list(ctx.args),
        engine=engine,
        force=force,
        yes=yes,
        no_cache=no_cache,
        json_output=is_json,
        installer_cmd=installer_cmd,
    )
    raise typer.Exit(code=exit_code)


@pip_app.command(
    "install",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    help="Intercept pip install and check candidate packages",
)
def pip_install(
    ctx: typer.Context,
    force: bool = typer.Option(
        False, "--force", help="Bypass block on HIGH risk resolving packages"
    ),
    yes: bool = typer.Option(False, "-y", "--yes", help="Assume yes to review prompts"),
    no_cache: bool = typer.Option(False, "--no-cache", help="Bypass registry cache"),
    json_output: bool = typer.Option(False, "--json", help="Output machine-readable JSON"),
    installer_cmd: Optional[str] = typer.Option(
        None, "--installer-cmd", hidden=True, help="Test hook: substitute installer command"
    ),
    db: Optional[Path] = typer.Option(None, "--db", help="Path to SQLite database file"),
) -> None:
    _run_wrapper(
        ctx=ctx,
        ecosystem=Ecosystem.PYPI,
        force=force,
        yes=yes,
        no_cache=no_cache,
        json_output=json_output,
        installer_cmd=installer_cmd,
        db=db,
    )


def npm_install_handler(
    ctx: typer.Context,
    force: bool = typer.Option(
        False, "--force", help="Bypass block on HIGH risk resolving packages"
    ),
    yes: bool = typer.Option(False, "-y", "--yes", help="Assume yes to review prompts"),
    no_cache: bool = typer.Option(False, "--no-cache", help="Bypass registry cache"),
    json_output: bool = typer.Option(False, "--json", help="Output machine-readable JSON"),
    installer_cmd: Optional[str] = typer.Option(
        None, "--installer-cmd", hidden=True, help="Test hook: substitute installer command"
    ),
    db: Optional[Path] = typer.Option(None, "--db", help="Path to SQLite database file"),
) -> None:
    _run_wrapper(
        ctx=ctx,
        ecosystem=Ecosystem.NPM,
        force=force,
        yes=yes,
        no_cache=no_cache,
        json_output=json_output,
        installer_cmd=installer_cmd,
        db=db,
    )


npm_app.command(
    "install",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    help="Intercept npm install and check candidate packages",
)(npm_install_handler)

npm_app.command(
    "i",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    help="Alias for npm install",
)(npm_install_handler)

npm_app.command(
    "add",
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    help="Alias for npm install",
)(npm_install_handler)

app.add_typer(pip_app, name="pip")
app.add_typer(npm_app, name="npm")


# =============================================================================
# Monitor Subcommands (TRD §10, APP_FLOW F8.1, F8.3, P5-T6)
# =============================================================================

monitor_app = typer.Typer(
    name="monitor",
    help="Proactive monitoring and watchlist commands (TRD §10, FR-11)",
    no_args_is_help=True,
)


@monitor_app.command("run")
def monitor_run_command(
    ctx: typer.Context,
    source: str = typer.Option(..., "--source", help="LLM source name (e.g. gemini, gemma)"),
    ecosystem: Optional[str] = typer.Option(
        None, "--ecosystem", help="Target ecosystem (pypi, npm)"
    ),
    prompts: Optional[Path] = typer.Option(None, "--prompts", help="Path to prompts JSONL file"),
    limit: Optional[int] = typer.Option(None, "--limit", help="Max prompts to query"),
    delay: float = typer.Option(0.0, "--delay", help="Delay between requests in seconds"),
    temperature: float = typer.Option(0.7, "--temperature", help="Probe sampling temperature"),
    max_tokens: Optional[int] = typer.Option(
        None,
        "--max-tokens",
        min=1,
        help="Optional completion token cap passed to the LLM endpoint",
    ),
    model_id: Optional[str] = typer.Option(
        None, "--model-id", help="Override LLM model identifier for this probe run"
    ),
    timeout: float = typer.Option(
        60.0, "--timeout", help="HTTP timeout in seconds for LLM probe requests"
    ),
    max_retries: int = typer.Option(
        5, "--max-retries", help="Max retries for transient errors (429, 5xx, network)"
    ),
    repeat: int = typer.Option(
        1, "--repeat", min=1, help="Number of times to repeat the probe run"
    ),
    db: Optional[Path] = typer.Option(None, "--db", help="Path to SQLite database file"),
) -> None:
    """Execute proactive monitor run for an LLM source (APP_FLOW F8.1)."""
    cfg = load_config()
    target_db = db or Path(cfg.db_path)
    engine = get_engine(target_db)
    run_migrations(engine)

    if ecosystem is not None and prompts is None:
        eco_clean = ecosystem.strip().lower()
        candidate = Path(f"data/prompts/prompts_{eco_clean}.jsonl")
        if candidate.is_file():
            prompts = candidate
        else:
            typer.echo(
                f"Error: Prompt file for ecosystem '{ecosystem}' not found: {candidate}",
                err=True,
            )
            raise typer.Exit(code=2)

    def _cli_progress(eco: str, current: int, total: int, extracted: int, pid: str) -> None:
        typer.echo(
            f"  [{eco}] prompt {current}/{total} ({pid}) -> {extracted} pkgs found",
            err=True,
        )

    try:
        summaries = []
        for _ in range(repeat):
            summaries.extend(
                run_probe(
                    engine=engine,
                    source_name=source,
                    prompts_path=prompts,
                    limit=limit,
                    delay_s=delay,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    model_id=model_id,
                    timeout_s=timeout,
                    max_retries=max_retries,
                    on_progress=_cli_progress,
                )
            )
    except KeyboardInterrupt:
        typer.echo("\nInterrupted by user. Progress saved to database.", err=True)
        raise typer.Exit(code=130)
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2)
    except FileNotFoundError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2)
    except Exception as exc:
        typer.echo(f"Error during probe run: {exc}", err=True)
        raise typer.Exit(code=30)

    total_succeeded = sum(s.prompts_succeeded for s in summaries)
    for s in summaries:
        err_line = f"  Error: {s.error_message}\n" if s.error_message else ""
        fail_line = f"  Failure summary: {s.failure_summary}\n" if s.failure_summary else ""
        model_tag = f" [model: {s.model_id_used}]" if s.model_id_used else ""
        typer.echo(
            f"Run {s.run_id} ({s.source} / {s.ecosystem}){model_tag}: status={s.status}\n"
            f"{err_line}"
            f"{fail_line}"
            f"  Prompts: {s.prompts_succeeded}/{s.prompts_attempted} succeeded\n"
            f"  Identifiers extracted: {s.identifiers_extracted}\n"
            f"  Resolutions: {s.resolves_count} resolves, {s.not_found_count} not_found, "
            f"{s.unavailable_count} unavailable\n"
            f"  New watchlist entries: {s.new_watchlist_entries}"
        )

    if total_succeeded == 0:
        raise typer.Exit(code=30)


@monitor_app.command("status")
def monitor_status_command(
    ctx: typer.Context,
    dismiss: Optional[int] = typer.Option(None, "--dismiss", help="Dismiss watchlist item by ID"),
    json_output: bool = typer.Option(False, "--json", help="Output machine-readable JSON"),
    db: Optional[Path] = typer.Option(None, "--db", help="Path to SQLite database file"),
) -> None:
    """View monitoring status and recent runs, or dismiss a watchlist item (APP_FLOW F8.3)."""
    is_json = json_output or (
        ctx.parent is not None and bool(ctx.parent.params.get("json_output"))
    )
    cfg = load_config()
    target_db = db or Path(cfg.db_path)
    engine = get_engine(target_db)
    run_migrations(engine)

    if dismiss is not None:
        dismissed = dismiss_watchlist_item(engine, dismiss)
        if not dismissed:
            err_msg = (
                f"Watchlist item {dismiss} not found or not in 'watching' status."
            )
            if is_json:
                typer.echo(json.dumps({"error": {"code": "NOT_FOUND", "message": err_msg}}))
            else:
                typer.echo(f"Error: {err_msg}", err=True)
            raise typer.Exit(code=2)

        if is_json:
            typer.echo(json.dumps({"dismissed_id": dismiss, "status": "dismissed"}))
        else:
            typer.echo(f"Watchlist item {dismiss} dismissed.")
        return

    report = get_watchlist_status(engine)
    if is_json:
        data = {
            "sources": [
                {
                    "name": s.name,
                    "kind": s.kind,
                    "model_id": s.model_id,
                    "base_url": s.base_url,
                    "provider": s.provider,
                }
                for s in report.sources
            ],
            "last_runs": [
                {
                    "source": r.source_name,
                    "ecosystem": r.ecosystem,
                    "model_id_used": r.model_id_used,
                    "status": r.status,
                    "prompts_attempted": r.prompts_attempted,
                    "prompts_succeeded": r.prompts_succeeded,
                    "started_at": r.started_at,
                    "finished_at": r.finished_at,
                    "error_message": r.error_message,
                }
                for r in report.last_runs
            ],
            "counts": {
                "watching": report.counts.watching,
                "registered": report.counts.registered,
                "dismissed": report.counts.dismissed,
                "total": report.counts.total,
            },
            "alerts": [
                {
                    "alert_id": a.alert_id,
                    "watchlist_id": a.watchlist_id,
                    "ecosystem": a.ecosystem,
                    "normalized_name": a.normalized_name,
                    "registered_at": a.registered_at,
                    "tier": a.tier,
                    "category": a.category,
                    "explanation": a.explanation,
                    "created_at": a.created_at,
                }
                for a in report.alerts
            ],
        }
        typer.echo(json.dumps(data, indent=2))
        return

    typer.echo("=== Falcon Monitoring Status ===")

    typer.echo("\nConfigured LLM sources:")
    if not report.sources:
        typer.echo("  (no sources configured)")
    else:
        for s in report.sources:
            base_str = f", base_url={s.base_url}" if s.base_url else ""
            prov_str = f", provider={s.provider}" if s.provider else ""
            typer.echo(f"  - {s.name}: model={s.model_id} (kind={s.kind}{prov_str}{base_str})")

    typer.echo("\nLast probe runs:")
    if not report.last_runs:
        typer.echo("  (no runs recorded)")
    else:
        for r in report.last_runs:
            err_suffix = f" [error: {r.error_message}]" if r.error_message else ""
            model_tag = f" [model: {r.model_id_used}]" if r.model_id_used else ""
            typer.echo(
                f"  - {r.source_name} ({r.ecosystem}){model_tag}: {r.status} "
                f"({r.prompts_succeeded}/{r.prompts_attempted} succeeded)"
                f"{err_suffix} [{r.started_at}]"
            )

    typer.echo("\nWatchlist counts:")
    typer.echo(f"  Watching:   {report.counts.watching}")
    typer.echo(f"  Registered: {report.counts.registered}")
    typer.echo(f"  Dismissed:  {report.counts.dismissed}")
    typer.echo(f"  Total:      {report.counts.total}")

    typer.echo("\nAlerts:")
    if not report.alerts:
        typer.echo("  (none)")
    else:
        for a in report.alerts:
            typer.echo(
                f"  ! [{a.ecosystem}] {a.normalized_name} (registered: {a.registered_at}) "
                f"Tier: {a.tier} / {a.category}"
            )


@monitor_app.command("add-source")
def monitor_add_source_command(
    name: str = typer.Option(..., "--name", help="Handle for the source"),
    kind: str = typer.Option(..., "--kind", help="Kind: commercial or open_source"),
    model_id: str = typer.Option(..., "--model-id", help="Model identifier"),
    base_url: Optional[str] = typer.Option(None, "--base-url", help="OpenAI-compatible base URL"),
    provider: Optional[str] = typer.Option(None, "--provider", help="Provider name (e.g. google)"),
    update: bool = typer.Option(False, "--update", "-u", help="Update source if it already exists"),
    db: Optional[Path] = typer.Option(None, "--db", help="Path to SQLite database file"),
) -> None:
    """Register a new LLM source in llm_sources (APP_FLOW F8.1, P5-fix)."""
    clean_kind = kind.strip().lower()
    if clean_kind not in ("commercial", "open_source"):
        typer.echo(
            f"Error: Invalid kind '{kind}'. Must be 'commercial' or 'open_source'.",
            err=True,
        )
        raise typer.Exit(code=2)

    cfg = load_config()
    target_db = db or Path(cfg.db_path)
    engine = get_engine(target_db)
    run_migrations(engine)

    repo = LLMSourcesRepository(engine)
    existing = repo.get_by_name(name)
    if existing is not None:
        if update:
            repo.update(
                name=name,
                kind=clean_kind,
                model_id=model_id,
                base_url=base_url,
                provider=provider,
            )
            typer.echo(f"Updated source '{name}' (model_id={model_id}).")
            return
        typer.echo(
            f"Error: Source '{name}' is already registered (id={existing.id}). "
            f"Use a different name, pass --update, or use 'falcon monitor update-source'.",
            err=True,
        )
        raise typer.Exit(code=2)

    row = repo.create(
        name=name,
        kind=clean_kind,
        model_id=model_id,
        base_url=base_url,
        provider=provider,
    )
    msg = (
        f"Registered source '{row.name}' "
        f"(id={row.id}, kind={row.kind}, model_id={row.model_id})."
    )
    typer.echo(msg)


@monitor_app.command("update-source")
def monitor_update_source_command(
    name: str = typer.Option(..., "--name", help="Handle for the source to update"),
    model_id: Optional[str] = typer.Option(None, "--model-id", help="New model identifier"),
    kind: Optional[str] = typer.Option(None, "--kind", help="Kind: commercial or open_source"),
    base_url: Optional[str] = typer.Option(None, "--base-url", help="OpenAI-compatible base URL"),
    provider: Optional[str] = typer.Option(None, "--provider", help="Provider name"),
    force: bool = typer.Option(
        False, "--force", "-f", help="Force update even if source has existing runs"
    ),
    db: Optional[Path] = typer.Option(None, "--db", help="Path to SQLite database file"),
) -> None:
    """Update an existing LLM source in llm_sources."""
    cfg = load_config()
    target_db = db or Path(cfg.db_path)
    engine = get_engine(target_db)
    run_migrations(engine)

    repo = LLMSourcesRepository(engine)
    existing = repo.get_by_name(name)
    if existing is None:
        typer.echo(f"Error: Unknown source '{name}'.", err=True)
        raise typer.Exit(code=2)

    clean_kind = None
    if kind is not None:
        clean_kind = kind.strip().lower()
        if clean_kind not in ("commercial", "open_source"):
            typer.echo(f"Error: Invalid kind '{kind}'.", err=True)
            raise typer.Exit(code=2)

    # Refuse to change model_id if source already has probe runs unless --force is given
    if model_id is not None and model_id != existing.model_id:
        runs_count = repo.count_runs_for_source(existing.id)
        if runs_count > 0 and not force:
            typer.echo(
                f"Error: Source '{name}' already has {runs_count} probe run(s). "
                f"Changing model_id would invalidate historical run data. "
                f"Register a new source with 'falcon monitor add-source' instead, "
                f"or pass '--force' to override.",
                err=True,
            )
            raise typer.Exit(code=2)

    updated = repo.update(
        name=name,
        kind=clean_kind,
        model_id=model_id,
        base_url=base_url,
        provider=provider,
    )
    if updated:
        typer.echo(f"Updated source '{name}'.")
    else:
        typer.echo(f"No changes made to source '{name}'.")

app.add_typer(monitor_app, name="monitor")


# =============================================================================
# Data Subcommands (TRD §12, APP_FLOW F9, P6-T2)
# =============================================================================

data_app = typer.Typer(
    name="data",
    help="Dataset import, building, and statistics commands (TRD §12, FR-13)",
    no_args_is_help=True,
)


@data_app.command("import")
def data_import_command(
    ctx: typer.Context,
    source: str = typer.Option(
        ...,
        "--source",
        help="External source tag: external, external_spracklen, or external_depscope",
    ),
    file: Path = typer.Option(
        ...,
        "--file",
        help="Path to local external positive list (.txt, .csv, .jsonl, .json)",
    ),
    kind: Optional[str] = typer.Option(
        None,
        "--kind",
        help="Tag when --source external: external_spracklen (default) or external_depscope",
    ),
    ecosystem: Optional[str] = typer.Option(
        None,
        "-e",
        "--ecosystem",
        help="Ecosystem (pypi or npm) for single-ecosystem files or filtering",
    ),
    json_output: bool = typer.Option(False, "--json", help="Output machine-readable JSON"),
    db: Optional[Path] = typer.Option(None, "--db", help="Path to SQLite database file"),
) -> None:
    """Import an optional local external positive list tagged external_* (A21, A32, P6-T2)."""
    from falcon.data.external_import import get_external_staging_dir, import_external_list

    is_json = json_output or (
        ctx.parent is not None and bool(ctx.parent.params.get("json_output"))
    )
    target_db = db or (
        ctx.parent.params.get("db") if ctx.parent is not None else None
    ) or Path(load_config().db_path)

    eco_enum: Ecosystem | None = None
    if ecosystem is not None:
        eco_clean = ecosystem.strip().lower()
        if eco_clean not in ("pypi", "npm"):
            err_msg = f"Unsupported ecosystem: '{ecosystem}'. Must be 'pypi' or 'npm'."
            if is_json:
                typer.echo(
                    json.dumps(
                        {"error": {"code": "UNSUPPORTED_ECOSYSTEM", "message": err_msg}}
                    )
                )
            else:
                typer.echo(f"Error: {err_msg}", err=True)
            raise typer.Exit(code=2)
        eco_enum = Ecosystem(eco_clean)

    staging_dir = get_external_staging_dir(target_db)
    try:
        summary = import_external_list(
            file_path=file,
            source=source,
            kind=kind,
            ecosystem=eco_enum,
            staging_dir=staging_dir,
        )
    except (FileNotFoundError, ValueError) as exc:
        if is_json:
            typer.echo(json.dumps({"error": {"code": "INVALID_REQUEST", "message": str(exc)}}))
        else:
            typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2)
    except Exception as exc:
        if is_json:
            typer.echo(json.dumps({"error": {"code": "INTERNAL_ERROR", "message": str(exc)}}))
        else:
            typer.echo(f"Error importing external list: {exc}", err=True)
        raise typer.Exit(code=30)

    if is_json:
        typer.echo(
            json.dumps(
                {
                    "source_kind": summary.source_kind,
                    "staging_file": str(summary.staging_file),
                    "file_sha256": summary.file_sha256,
                    "imported_from_file": summary.imported_from_file,
                    "newly_added": summary.newly_added,
                    "total_staged": summary.total_staged,
                    "pypi_count": summary.pypi_count,
                    "npm_count": summary.npm_count,
                    "skipped_invalid": summary.skipped_invalid,
                    "duplicates_skipped": summary.duplicates_skipped,
                },
                indent=2,
            )
        )
    else:
        typer.echo(
            f"Imported {summary.imported_from_file} record(s) tagged '{summary.source_kind}' "
            f"(newly added: {summary.newly_added}, total staged: {summary.total_staged}; "
            f"pypi={summary.pypi_count}, npm={summary.npm_count}, "
            f"skipped_invalid={summary.skipped_invalid}, "
            f"duplicates_skipped={summary.duplicates_skipped}).\n"
            f"Kept locally at: {summary.staging_file}"
        )


@data_app.command("build")
def data_build_command(
    ctx: typer.Context,
    name: Optional[str] = typer.Option(None, "--name", help="Snapshot name (default auto)"),
    seed: int = typer.Option(42, "--seed", help="Deterministic split seed"),
    min_stratum_size: Optional[int] = typer.Option(
        None, "--min-stratum-size", min=1, help="Minimum samples per (label x ecosystem) stratum"
    ),
    n2_limit: Optional[int] = typer.Option(
        None, "--n2-limit", min=1, help="Max N2 popular negatives per ecosystem"
    ),
    n3_limit: Optional[int] = typer.Option(
        None, "--n3-limit", min=1, help="Max N3 random negatives per ecosystem"
    ),
    n4_limit: Optional[int] = typer.Option(
        None, "--n4-limit", min=1, help="Max N4 recent negatives per ecosystem"
    ),
    include_b_ref: bool = typer.Option(
        False,
        "--include-b-ref/--no-b-ref",
        help="Include Model B reference crawl (default skipped)",
    ),
    sources_config: Optional[Path] = typer.Option(
        Path("research/config.json"),
        "--sources-config",
        help="JSON file with included_sources (optional)",
    ),
    json_output: bool = typer.Option(False, "--json", help="Output machine-readable JSON"),
    db: Optional[Path] = typer.Option(None, "--db", help="Path to SQLite database file"),
) -> None:
    """Build and persist an immutable dataset snapshot (APP_FLOW F9, P6-T3/T4/T5)."""
    from falcon.data.build import build_dataset
    from falcon.data.splits import StratumTooSmallError

    is_json = json_output or (
        ctx.parent is not None and bool(ctx.parent.params.get("json_output"))
    )
    cfg = load_config()
    target_db = db or (
        ctx.parent.params.get("db") if ctx.parent is not None else None
    ) or Path(cfg.db_path)

    engine = get_engine(target_db)
    run_migrations(engine)

    cfg_path: Path | None = (
        sources_config if (sources_config and sources_config.is_file()) else None
    )
    try:
        summary = build_dataset(
            engine=engine,
            name=name,
            seed=seed,
            min_stratum_size=min_stratum_size,
            include_b_ref=include_b_ref,
            n2_limit=n2_limit,
            n3_limit=n3_limit,
            n4_limit=n4_limit,
            sources_config_path=cfg_path,
            config=cfg,
            db_path=target_db,
        )
    except (StratumTooSmallError, ValueError) as exc:
        if is_json:
            typer.echo(json.dumps({"error": {"code": "INVALID_REQUEST", "message": str(exc)}}))
        else:
            typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2)
    except Exception as exc:
        if is_json:
            typer.echo(json.dumps({"error": {"code": "INTERNAL_ERROR", "message": str(exc)}}))
        else:
            typer.echo(f"Error building dataset snapshot: {exc}", err=True)
        raise typer.Exit(code=30)

    if is_json:
        typer.echo(
            json.dumps(
                {
                    "snapshot_id": summary.snapshot.id,
                    "name": summary.snapshot.name,
                    "row_count": summary.snapshot.row_count,
                    "sha256": summary.snapshot.sha256,
                    "split_seed": summary.snapshot.split_seed,
                    "pilot": summary.pilot,
                    "min_stratum_size": summary.min_stratum_size,
                    "smallest_stratum_size": summary.smallest_stratum_size,
                    "stratum_counts": summary.stratum_counts,
                    "dropped_by_a31_count": summary.dropped_by_a31_count,
                    "dropped_unavailable_count": summary.dropped_unavailable_count,
                    "include_b_ref": include_b_ref,
                },
                indent=2,
            )
        )
    else:
        if summary.pilot:
            typer.echo(
                f"PILOT DATASET (min_stratum_size={summary.min_stratum_size}, "
                f"smallest_stratum={summary.smallest_stratum_size})"
            )
        typer.echo(
            f"Built dataset snapshot '{summary.snapshot.name}' (id={summary.snapshot.id})\n"
            f"  Rows: {summary.snapshot.row_count}\n"
            f"  SHA-256: {summary.snapshot.sha256}\n"
            f"  Seed: {summary.snapshot.split_seed}\n"
            f"  Strata: {summary.stratum_counts}\n"
            f"  Dropped by A31 (now registered): {summary.dropped_by_a31_count} "
            f"(unavailable: {summary.dropped_unavailable_count})\n"
            f"  include_b_ref: {include_b_ref}"
        )


@data_app.command("stats")
def data_stats_command(
    ctx: typer.Context,
    snapshot: Optional[str] = typer.Option(
        None, "--snapshot", help="Snapshot name (default latest)"
    ),
    json_output: bool = typer.Option(False, "--json", help="Output machine-readable JSON"),
    db: Optional[Path] = typer.Option(None, "--db", help="Path to SQLite database file"),
) -> None:
    """Print dataset snapshot statistics (APP_FLOW F9, P6-T5)."""
    from falcon.data.build import get_snapshot_stats

    is_json = json_output or (
        ctx.parent is not None and bool(ctx.parent.params.get("json_output"))
    )
    cfg = load_config()
    target_db = db or (
        ctx.parent.params.get("db") if ctx.parent is not None else None
    ) or Path(cfg.db_path)

    engine = get_engine(target_db)
    run_migrations(engine)

    try:
        stats = get_snapshot_stats(engine, snapshot_name=snapshot)
    except ValueError as exc:
        if is_json:
            typer.echo(json.dumps({"error": {"code": "NOT_FOUND", "message": str(exc)}}))
        else:
            typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(code=2)
    except Exception as exc:
        if is_json:
            typer.echo(json.dumps({"error": {"code": "INTERNAL_ERROR", "message": str(exc)}}))
        else:
            typer.echo(f"Error reading dataset stats: {exc}", err=True)
        raise typer.Exit(code=30)

    if is_json:
        typer.echo(json.dumps(stats, indent=2))
        return

    snap = stats["snapshot"]
    if stats["pilot"]:
        typer.echo(
            f"=== PILOT DATASET (min_stratum_size={stats['min_stratum_size']}, "
            f"smallest_stratum={stats['smallest_stratum_size']}, "
            f"protocol={stats['eval_protocol']}) ==="
        )
    typer.echo(
        f"Snapshot: {snap['name']} (id={snap['id']}, created_at={snap['created_at']})\n"
        f"Rows: {snap['row_count']} | Seed: {snap['split_seed']} | "
        f"SHA-256: {snap['sha256']}\n"
        f"include_b_ref: {stats['include_b_ref']} | "
        f"dropped_by_a31: {stats['dropped_by_a31_count']} "
        f"(unavailable: {stats['dropped_by_a31_unavailable_count']})\n"
        f"Core strata: {stats['strata_core']}"
    )
    typer.echo("\nRole A counts (ecosystem | split | label | source_kind | count):")
    for row in stats["role_a_by_eco_split_label_source"]:
        typer.echo(
            f"  {row['ecosystem']:<5} {row['split']:<6} label={row['label']} "
            f"{row['source_kind']:<18} {row['count']}"
        )
    typer.echo("\nSource availability:")
    for key, info in stats["source_availability"].items():
        typer.echo(
            f"  {key:<22} available={info.get('available')} count={info.get('count', 0)}"
        )


app.add_typer(data_app, name="data")


if __name__ == "__main__":
    app()

