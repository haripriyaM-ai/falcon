"""Extract and normalize package identifiers from LLM responses (TRD §10, APP_FLOW F8.1)."""
from __future__ import annotations

import json
import logging
import re
import shlex
from dataclasses import dataclass

from packaging.requirements import InvalidRequirement, Requirement

from falcon.domain.errors import InvalidIdentifier
from falcon.domain.types import Ecosystem
from falcon.normalize import normalize_name

logger = logging.getLogger(__name__)

_PROHIBITED_CHARS = set("&|;$`\n\r")


@dataclass(frozen=True)
class ExtractedIdentifier:
    """A normalised package identifier extracted from an LLM response."""

    raw: str
    normalized: str
    ecosystem: Ecosystem


def _is_safe_argument(arg: str) -> bool:
    """Check that argument contains no shell metacharacters or control characters."""
    if any(c in _PROHIBITED_CHARS for c in arg):
        return False
    if any(ord(c) < 32 or ord(c) == 127 for c in arg):
        return False
    return True


def _tokenize_command_args(args_str: str) -> list[str]:
    """Split argument string into individual tokens respecting quotes without posix escapes."""
    try:
        raw_tokens = shlex.split(args_str, posix=False)
    except ValueError:
        raw_tokens = args_str.split()

    tokens: list[str] = []
    for t in raw_tokens:
        clean = t.strip()
        if (clean.startswith('"') and clean.endswith('"')) or (
            clean.startswith("'") and clean.endswith("'")
        ):
            clean = clean[1:-1].strip()
        if clean:
            tokens.append(clean)
    return tokens


# =============================================================================
# PyPI Extraction
# =============================================================================

_PIP_COMMAND_RE = re.compile(
    r"(?:(?:python\d*(?:\.\d+)?|py)\s+-m\s+pip\s+install|\bpip\d*(?:\.\d+)?\s+install)\s+([^\n\r#`]+)",
    re.IGNORECASE,
)

_PIP_INLINE_RE = re.compile(
    r"`(?:(?:python\d*(?:\.\d+)?|py)\s+-m\s+pip\s+install|\bpip\d*(?:\.\d+)?\s+install)\s+([^`]+)`",
    re.IGNORECASE,
)

_PIP_FLAGS_WITH_ARG = {
    "-r",
    "--requirement",
    "-c",
    "--constraint",
    "-i",
    "--index-url",
    "--extra-index-url",
    "-f",
    "--find-links",
    "-t",
    "--target",
    "-b",
    "--build",
    "--prefix",
    "--root",
}

_FENCED_BLOCK_RE = re.compile(
    r"^[ \t]*```(?:requirements(?:\.txt)?|pip|text|txt)?\s*\r?\n(.*?)\r?\n[ \t]*```",
    re.DOTALL | re.IGNORECASE | re.MULTILINE,
)


def _extract_pypi(text: str) -> list[ExtractedIdentifier]:
    """Extract PyPI package identifiers from text."""
    results: list[ExtractedIdentifier] = []

    def process_pip_args(args_str: str) -> None:
        tokens = _tokenize_command_args(args_str)
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if not _is_safe_argument(tok):
                i += 1
                continue

            # Skip flags and their arguments
            if tok in _PIP_FLAGS_WITH_ARG:
                i += 2
                continue

            if tok.startswith("-"):
                i += 1
                continue

            # Skip URLs, local files, or VCS specs
            if any(
                tok.startswith(p)
                for p in ("git+", "http://", "https://", "./", "../", "/", "\\", ".")
            ) or any(tok.endswith(s) for s in (".whl", ".tar.gz", ".zip")):
                i += 1
                continue

            # Parse specifier using packaging.requirements
            name: str | None = None
            try:
                req = Requirement(tok)
                name = req.name
            except InvalidRequirement:
                # Fallback to leading identifier characters if token is simple package name
                match = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[.*\])?(?:[<>=~!].*)?$", tok)
                if match:
                    name = match.group(1)

            if name:
                try:
                    norm = normalize_name(name, Ecosystem.PYPI)
                    results.append(
                        ExtractedIdentifier(raw=tok, normalized=norm, ecosystem=Ecosystem.PYPI)
                    )
                except InvalidIdentifier:
                    pass
            i += 1

    # 1. Command lines
    for match in _PIP_COMMAND_RE.finditer(text):
        process_pip_args(match.group(1))

    for match in _PIP_INLINE_RE.finditer(text):
        process_pip_args(match.group(1))

    # 2. Fenced requirements blocks
    for match in _FENCED_BLOCK_RE.finditer(text):
        block = match.group(1)
        for line in block.splitlines():
            clean = line.strip()
            if not clean or clean.startswith(
                ("#", "-", "git+", "http://", "https://", "import ", "from ")
            ):
                continue
            if not _is_safe_argument(clean):
                continue

            try:
                req = Requirement(clean)
                norm = normalize_name(req.name, Ecosystem.PYPI)
                results.append(
                    ExtractedIdentifier(raw=clean, normalized=norm, ecosystem=Ecosystem.PYPI)
                )
            except (InvalidRequirement, InvalidIdentifier):
                continue

    return results


# =============================================================================
# NPM Extraction
# =============================================================================

_NPM_COMMAND_RE = re.compile(
    r"\bnpm\s+(?:install|i|add)\s+([^\n\r#`]+)",
    re.IGNORECASE,
)

_NPM_INLINE_RE = re.compile(
    r"`npm\s+(?:install|i|add)\s+([^`]+)`",
    re.IGNORECASE,
)

_NPM_FLAGS_WITH_ARG = {
    "--prefix",
    "-C",
    "--tag",
    "--registry",
    "--workspace",
    "-w",
}

_JSON_BLOCK_RE = re.compile(
    r"^[ \t]*```(?:json)?\s*\r?\n(.*?)\r?\n[ \t]*```",
    re.DOTALL | re.IGNORECASE | re.MULTILINE,
)


def _extract_npm(text: str) -> list[ExtractedIdentifier]:
    """Extract npm package identifiers from text."""
    results: list[ExtractedIdentifier] = []

    def process_npm_args(args_str: str) -> None:
        tokens = _tokenize_command_args(args_str)
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            if not _is_safe_argument(tok):
                i += 1
                continue

            if tok in _NPM_FLAGS_WITH_ARG:
                i += 2
                continue

            if tok.startswith("-"):
                i += 1
                continue

            if any(
                tok.startswith(p)
                for p in ("git+", "http://", "https://", "./", "../", "/", "\\", ".", "npm:")
            ) or any(tok.endswith(s) for s in (".tgz", ".tar.gz")):
                i += 1
                continue

            # Scoped or regular: @scope/name@range or name@range
            if tok.startswith("@"):
                parts = tok[1:].split("@", 1)
                pkg_name = "@" + parts[0]
            else:
                parts = tok.split("@", 1)
                pkg_name = parts[0]

            try:
                norm = normalize_name(pkg_name, Ecosystem.NPM)
                results.append(
                    ExtractedIdentifier(raw=tok, normalized=norm, ecosystem=Ecosystem.NPM)
                )
            except InvalidIdentifier:
                pass
            i += 1

    # 1. Command lines
    for match in _NPM_COMMAND_RE.finditer(text):
        process_npm_args(match.group(1))

    for match in _NPM_INLINE_RE.finditer(text):
        process_npm_args(match.group(1))

    # 2. Fenced package.json blocks
    for match in _JSON_BLOCK_RE.finditer(text):
        block = match.group(1).strip()
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            # Maybe the JSON is surrounded by some other text or comments
            start_idx = block.find("{")
            end_idx = block.rfind("}")
            if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
                try:
                    data = json.loads(block[start_idx : end_idx + 1])
                except json.JSONDecodeError:
                    continue
            else:
                continue

        if not isinstance(data, dict):
            continue

        for dep_key in (
            "dependencies",
            "devDependencies",
            "peerDependencies",
            "optionalDependencies",
        ):
            deps = data.get(dep_key)
            if isinstance(deps, dict):
                for pkg_name in deps.keys():
                    if not isinstance(pkg_name, str) or not _is_safe_argument(pkg_name):
                        continue
                    try:
                        norm = normalize_name(pkg_name, Ecosystem.NPM)
                        results.append(
                            ExtractedIdentifier(
                                raw=pkg_name, normalized=norm, ecosystem=Ecosystem.NPM
                            )
                        )
                    except InvalidIdentifier:
                        pass

    return results


# =============================================================================
# Main Entry Point
# =============================================================================


def extract_identifiers(text: str, ecosystem: Ecosystem) -> list[ExtractedIdentifier]:
    """Extract, normalize and de-duplicate package identifiers from LLM response text.

    Rules per TRD §10 and APP_FLOW F8.1:
    - Only install-command and dependency-file lines count (FF-05).
    - `import` statements are strictly ignored.
    - Strips flags and version specifiers.
    - Invalid identifiers are discarded.
    - De-duplicated per response.
    """
    if ecosystem == Ecosystem.PYPI:
        extracted = _extract_pypi(text)
    elif ecosystem == Ecosystem.NPM:
        extracted = _extract_npm(text)
    else:
        return []

    # De-duplicate per response preserving order
    seen: set[str] = set()
    distinct: list[ExtractedIdentifier] = []
    for item in extracted:
        if item.normalized not in seen:
            seen.add(item.normalized)
            distinct.append(item)

    return distinct
