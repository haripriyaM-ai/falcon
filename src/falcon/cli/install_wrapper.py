"""CLI install wrapper for pip and npm per TRD §6.7, APP_FLOW F1, and FR-01."""
from __future__ import annotations

import logging
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from sqlalchemy import Engine

from falcon.cli.render import format_verdict_json, format_verdict_text
from falcon.domain.errors import (
    InvalidIdentifier,
    ModelNotAvailable,
    UnsupportedEcosystem,
)
from falcon.domain.types import (
    Candidate,
    Ecosystem,
    Resolution,
    Source,
    Tier,
    Verdict,
)
from falcon.pipeline import Deps, run_check
from falcon.storage.repositories import FeedbackRepository

logger = logging.getLogger(__name__)

# TODO(decision): Reject shell metacharacters and control characters in candidate arguments
# before installer execution to prevent command injection vulnerabilities on Windows.
_PROHIBITED_SHELL_CHARS = set("&|;<>$`\n\r")


@dataclass
class ParsedCandidate:
    """Checkable dependency specification extracted from CLI arguments."""

    raw: str
    name: str
    version_spec: str | None
    ecosystem: Ecosystem


def _validate_shell_safety(arg: str) -> None:
    """Reject arguments with shell metacharacters or control characters on Windows."""
    if any(c in _PROHIBITED_SHELL_CHARS for c in arg):
        raise InvalidIdentifier(
            f"Prohibited shell metacharacter in argument: '{arg}'"
        )
    if any(ord(c) < 32 or ord(c) == 127 for c in arg):
        raise InvalidIdentifier(
            f"Prohibited control character in argument: '{arg}'"
        )


def parse_pip_args(
    args: list[str],
) -> tuple[list[ParsedCandidate], list[str], list[str]]:
    """Parse pip install command-line arguments into candidates and skipped specs (A27).

    Returns:
        (candidates, skipped_specs, installer_args)
    """
    candidates: list[ParsedCandidate] = []
    skipped: list[str] = []
    installer_args: list[str] = []

    i = 0
    while i < len(args):
        arg = args[i]
        _validate_shell_safety(arg)

        # Options taking a file argument
        if arg in ("-r", "--requirement"):
            installer_args.append(arg)
            if i + 1 < len(args):
                i += 1
                req_file_str = args[i]
                _validate_shell_safety(req_file_str)
                installer_args.append(req_file_str)
                req_path = Path(req_file_str)
                if req_path.is_file():
                    with open(req_path, "r", encoding="utf-8") as f:
                        for line in f:
                            clean_line = line.strip()
                            if not clean_line or clean_line.startswith("#"):
                                continue
                            if clean_line.startswith(("-", "http://", "https://", "git+")):
                                skipped.append(clean_line)
                                continue
                            try:
                                req = Requirement(clean_line)
                                candidates.append(
                                    ParsedCandidate(
                                        raw=clean_line,
                                        name=req.name,
                                        version_spec=str(req.specifier) if req.specifier else None,
                                        ecosystem=Ecosystem.PYPI,
                                    )
                                )
                            except InvalidRequirement:
                                skipped.append(clean_line)
                else:
                    skipped.append(req_file_str)
            i += 1
            continue

        if arg.startswith("-r") and len(arg) > 2:
            installer_args.append(arg)
            req_file_str = arg[2:]
            _validate_shell_safety(req_file_str)
            req_path = Path(req_file_str)
            if req_path.is_file():
                with open(req_path, "r", encoding="utf-8") as f:
                    for line in f:
                        clean_line = line.strip()
                        if not clean_line or clean_line.startswith("#"):
                            continue
                        if clean_line.startswith(("-", "http://", "https://", "git+")):
                            skipped.append(clean_line)
                            continue
                        try:
                            req = Requirement(clean_line)
                            candidates.append(
                                ParsedCandidate(
                                    raw=clean_line,
                                    name=req.name,
                                    version_spec=str(req.specifier) if req.specifier else None,
                                    ecosystem=Ecosystem.PYPI,
                                )
                            )
                        except InvalidRequirement:
                            skipped.append(clean_line)
            else:
                skipped.append(req_file_str)
            i += 1
            continue

        # Options taking an argument to skip
        if arg in (
            "-c", "--constraint",
            "-i", "--index-url",
            "--extra-index-url",
            "-f", "--find-links",
            "-t", "--target",
            "-b", "--build",
            "--prefix", "--root",
        ):
            installer_args.append(arg)
            if i + 1 < len(args):
                i += 1
                opt_val = args[i]
                _validate_shell_safety(opt_val)
                installer_args.append(opt_val)
            i += 1
            continue

        # Other flags
        if arg.startswith("-"):
            installer_args.append(arg)
            # Check for editable flag
            if arg in ("-e", "--editable"):
                if i + 1 < len(args):
                    i += 1
                    edit_spec = args[i]
                    _validate_shell_safety(edit_spec)
                    installer_args.append(edit_spec)
                    skipped.append(edit_spec)
            i += 1
            continue

        # Positional candidate spec
        installer_args.append(arg)
        is_url_or_path = any(
            arg.startswith(p) for p in ("git+", "http://", "https://", "./", "../", "/", "\\", ".")
        )
        is_archive = any(arg.endswith(s) for s in (".whl", ".tar.gz", ".zip"))
        if is_url_or_path or is_archive:
            skipped.append(arg)
            i += 1
            continue

        try:
            req = Requirement(arg)
            candidates.append(
                ParsedCandidate(
                    raw=arg,
                    name=req.name,
                    version_spec=str(req.specifier) if req.specifier else None,
                    ecosystem=Ecosystem.PYPI,
                )
            )
        except InvalidRequirement:
            skipped.append(arg)
        i += 1

    return candidates, skipped, installer_args


def parse_npm_args(
    args: list[str],
) -> tuple[list[ParsedCandidate], list[str], list[str], bool]:
    """Parse npm install arguments into candidates, skipped specs, and passthrough flag.

    Returns:
        (candidates, skipped_specs, installer_args, is_bare_install)
    """
    candidates: list[ParsedCandidate] = []
    skipped: list[str] = []
    installer_args: list[str] = []

    for arg in args:
        _validate_shell_safety(arg)
        if arg.startswith("-"):
            installer_args.append(arg)
            continue

        installer_args.append(arg)
        is_url_or_path = any(
            arg.startswith(p)
            for p in ("git+", "http://", "https://", "./", "../", "/", "\\", ".", "npm:")
        )
        is_archive = any(arg.endswith(s) for s in (".tgz", ".tar.gz"))
        if is_url_or_path or is_archive:
            skipped.append(arg)
            continue

        # Parse npm package spec (name@range or @scope/name@range)
        if arg.startswith("@"):
            # Scoped package: @scope/name@version
            parts = arg[1:].split("@", 1)
            pkg_name = "@" + parts[0]
            version_spec = parts[1] if len(parts) > 1 else None
        else:
            parts = arg.split("@", 1)
            pkg_name = parts[0]
            version_spec = parts[1] if len(parts) > 1 else None

        candidates.append(
            ParsedCandidate(
                raw=arg,
                name=pkg_name,
                version_spec=version_spec,
                ecosystem=Ecosystem.NPM,
            )
        )

    is_bare = len(candidates) == 0 and len(skipped) == 0
    return candidates, skipped, installer_args, is_bare


def _resolve_npm_executable() -> str:
    """Find npm binary, preferring npm.cmd on Windows without shell=True."""
    if sys.platform == "win32":
        path = shutil.which("npm.cmd") or shutil.which("npm")
        return path or "npm.cmd"
    path = shutil.which("npm")
    return path or "npm"


def run_install_wrapper(
    ecosystem: Ecosystem,
    raw_args: list[str],
    engine: Engine,
    *,
    force: bool = False,
    yes: bool = False,
    no_cache: bool = False,
    json_output: bool = False,
    installer_cmd: str | None = None,
) -> int:
    """Execute the CLI install interception workflow per APP_FLOW F1.

    Returns:
        Exit code to propagate to the shell.
    """
    # 1. Parse candidates
    candidates: list[ParsedCandidate]
    skipped: list[str]
    installer_args: list[str]
    is_bare = False

    try:
        if ecosystem == Ecosystem.PYPI:
            candidates, skipped, installer_args = parse_pip_args(raw_args)
        elif ecosystem == Ecosystem.NPM:
            candidates, skipped, installer_args, is_bare = parse_npm_args(raw_args)
        else:
            raise UnsupportedEcosystem(f"Unsupported ecosystem: {ecosystem}")
    except (InvalidIdentifier, UnsupportedEcosystem) as exc:
        if not json_output:
            print(f"Error: Invalid package argument: {exc}", file=sys.stderr)
        return 2

    for skip in skipped:
        logger.info("Notice: SKIPPED_UNSUPPORTED_SPEC: %s", skip)
        if not json_output:
            print(f"Notice: SKIPPED_UNSUPPORTED_SPEC '{skip}' (forwarded to installer)")

    # Passthrough if no candidates
    if is_bare or (len(candidates) == 0 and len(skipped) > 0):
        if is_bare and not json_output:
            print("Notice: PASSTHROUGH_NO_CANDIDATES (invoking installer directly)")
        cmd = _build_installer_command(ecosystem, installer_args, installer_cmd)
        proc = subprocess.run(cmd, shell=False)
        return proc.returncode

    # De-duplicate candidates by normalized name
    seen_names: set[str] = set()
    distinct_candidates: list[ParsedCandidate] = []
    for c in candidates:
        norm_key = c.name.strip().lower()
        if norm_key not in seen_names:
            seen_names.add(norm_key)
            distinct_candidates.append(c)

    # 2. Check each candidate via run_check
    deps = Deps(engine=engine, bypass_cache=no_cache)
    verdict_results: list[tuple[Candidate, Verdict | Exception]] = []

    for dc in distinct_candidates:
        cand = Candidate(
            raw=dc.raw,
            ecosystem=dc.ecosystem,
            normalized=dc.name,
            source=Source.CLI,
            version_spec=dc.version_spec,
        )
        try:
            verdict = run_check(cand, deps)
            verdict_results.append((cand, verdict))
        except (InvalidIdentifier, UnsupportedEcosystem) as exc:
            verdict_results.append((cand, exc))
        except ModelNotAvailable as exc:
            verdict_results.append((cand, exc))
        except Exception as exc:
            verdict_results.append((cand, exc))

    # 3. Apply Decision Table (APP_FLOW F1)
    # Rule 1: any candidate invalid
    for cand, res in verdict_results:
        if isinstance(res, (InvalidIdentifier, UnsupportedEcosystem)):
            if json_output:
                print(format_verdict_json(
                    Verdict(
                        tier=Tier.HIGH,
                        category="INVALID_IDENTIFIER",
                        score=None,
                        evidence=[],
                        explanation=str(res),
                        resolution=Resolution.UNAVAILABLE,
                        model_version_id=None,
                        fusion_config_id=1,
                        watchlisted=False,
                    ),
                    cand,
                ))
            else:
                print(f"Error: Invalid package '{cand.raw}': {res}", file=sys.stderr)
            return 2

    # Check for any not_found (Rule 2)
    has_not_found = any(
        isinstance(res, Verdict) and res.resolution == Resolution.NOT_FOUND
        for _, res in verdict_results
    )
    if has_not_found:
        _render_verdicts(verdict_results, json_output=json_output)
        if not json_output:
            print("Blocked: the name does not exist, so nothing was installed. [exit 20]")
        _record_cancelled_feedback(engine, verdict_results)
        return 20

    # Rule 3: any pipeline error treated as REVIEW
    has_errors = any(isinstance(res, Exception) for _, res in verdict_results)
    has_high = any(
        isinstance(res, Verdict) and res.tier == Tier.HIGH for _, res in verdict_results
    )
    has_review = has_errors or any(
        isinstance(res, Verdict) and res.tier == Tier.REVIEW for _, res in verdict_results
    )

    # Rule 4: any HIGH (resolving anomalous package)
    if has_high and not force:
        _render_verdicts(verdict_results, json_output=json_output)
        if not json_output:
            print("Blocked: anomalous resolving package detected. Use --force to proceed.")
        _record_cancelled_feedback(engine, verdict_results)
        return 20

    # Rule 5: any REVIEW
    effective_force = force or yes
    if has_review and not force:
        _render_verdicts(verdict_results, json_output=json_output)
        is_interactive = sys.stdin.isatty() and not json_output
        if not is_interactive:
            if not effective_force:
                if not json_output:
                    print("Blocked: package review required. Non-interactive run requires --yes.")
                _record_cancelled_feedback(engine, verdict_results)
                return 20
        else:
            try:
                answer = input("Proceed with installation? [y/N] ").strip().lower()
            except (KeyboardInterrupt, EOFError):
                answer = "n"
            if answer not in ("y", "yes"):
                print("Installation cancelled.")
                _record_cancelled_feedback(engine, verdict_results)
                return 21

    # Rule 6: PROCEED
    cmd = _build_installer_command(ecosystem, installer_args, installer_cmd)
    proc = subprocess.run(cmd, shell=False)

    # Feedback on successful installer execution
    if proc.returncode == 0:
        fb_repo = FeedbackRepository(engine)
        for cand, res in verdict_results:
            if isinstance(res, Verdict) and res.id is not None:
                if res.tier == Tier.LOW:
                    fb_repo.create(verdict_id=res.id, action="installed", source="cli")
                elif res.tier in (Tier.REVIEW, Tier.HIGH):
                    fb_repo.create(verdict_id=res.id, action="overridden", source="cli")

    return proc.returncode


def _build_installer_command(
    ecosystem: Ecosystem,
    installer_args: list[str],
    installer_cmd_hook: str | None = None,
) -> list[str]:
    """Construct command argument list for subprocess.run without shell."""
    if installer_cmd_hook:
        tokens = shlex.split(installer_cmd_hook, posix=False)
        base = []
        for t in tokens:
            if (t.startswith('"') and t.endswith('"')) or (
                t.startswith("'") and t.endswith("'")
            ):
                base.append(t[1:-1])
            else:
                base.append(t)
        return [*base, *installer_args]

    if ecosystem == Ecosystem.PYPI:
        return [sys.executable, "-m", "pip", "install", *installer_args]
    elif ecosystem == Ecosystem.NPM:
        npm_bin = _resolve_npm_executable()
        return [npm_bin, "install", *installer_args]
    raise UnsupportedEcosystem(f"Unsupported ecosystem: {ecosystem}")


def _render_verdicts(
    verdict_results: list[tuple[Candidate, Verdict | Exception]],
    json_output: bool = False,
) -> None:
    """Print verdicts ordered HIGH, REVIEW, LOW per APP_FLOW F6.2."""
    for cand, res in verdict_results:
        if isinstance(res, Verdict):
            if json_output:
                print(format_verdict_json(res, cand))
            else:
                print(format_verdict_text(res, cand))
        elif isinstance(res, Exception):
            if json_output:
                err_dict = {"error": {"code": "MODEL_NOT_AVAILABLE", "message": str(res)}}
                import json
                print(json.dumps(err_dict))
            else:
                print(f"▲ REVIEW {cand.raw} ({cand.ecosystem.value})\n  Pipeline error: {res}")


def _record_cancelled_feedback(
    engine: Engine,
    verdict_results: list[tuple[Candidate, Verdict | Exception]],
) -> None:
    """Record 'cancelled' feedback for all candidate verdicts on decline/block."""
    fb_repo = FeedbackRepository(engine)
    for _, res in verdict_results:
        if isinstance(res, Verdict) and res.id is not None:
            try:
                fb_repo.create(verdict_id=res.id, action="cancelled", source="cli")
            except Exception as exc:
                logger.warning(
                    "Could not record cancelled feedback for verdict %s: %s", res.id, exc
                )
