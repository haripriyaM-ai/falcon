"""External positive-list importer for P6-T2 (TRD §12.1, APP_FLOW F9 step 2, A21, A32).

Supports importing locally held external hallucinated-name lists (such as
request-only Spracklen et al. lists or verified DepScope datasets) via:
    falcon data import --source external --file FILE

Imported entries are tagged ``external_spracklen`` or ``external_depscope`` and
kept strictly local under ``<db_dir>/external/`` (never committed or redistributed).
PyPI and npm records remain strictly separated by ecosystem.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from falcon.domain.errors import InvalidIdentifier
from falcon.domain.types import Ecosystem
from falcon.normalize import normalize_name

VALID_EXTERNAL_SOURCE_KINDS: frozenset[str] = frozenset(
    {"external_spracklen", "external_depscope"}
)

_ECOSYSTEM_ALIASES: dict[str, Ecosystem] = {
    "pypi": Ecosystem.PYPI,
    "python": Ecosystem.PYPI,
    "pip": Ecosystem.PYPI,
    "npm": Ecosystem.NPM,
    "node": Ecosystem.NPM,
    "js": Ecosystem.NPM,
}


def _now_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class ExternalImportRecord:
    """One validated, normalized external positive candidate kept locally."""

    ecosystem: Ecosystem
    normalized_name: str
    raw_name: str
    source_kind: str
    role: str = "A"
    label: int = 1
    imported_at: str = field(default_factory=_now_utc)
    source_file_sha256: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "source_kind": self.source_kind,
            "role": self.role,
            "ecosystem": self.ecosystem.value,
            "normalized_name": self.normalized_name,
            "raw_name": self.raw_name,
            "label": self.label,
            "imported_at": self.imported_at,
            "source_file_sha256": self.source_file_sha256,
        }


@dataclass(frozen=True)
class ExternalParseResult:
    """Parsed external list with per-ecosystem counts and skipped diagnostics."""

    source_kind: str
    records: list[ExternalImportRecord]
    file_sha256: str
    skipped_invalid: int
    duplicates_skipped: int
    pypi_count: int
    npm_count: int


@dataclass(frozen=True)
class ExternalImportSummary:
    """Summary returned after persisting staged external positive records."""

    source_kind: str
    staging_file: Path
    file_sha256: str
    imported_from_file: int
    newly_added: int
    total_staged: int
    pypi_count: int
    npm_count: int
    skipped_invalid: int
    duplicates_skipped: int


def resolve_external_source_kind(source: str, kind: str | None = None) -> str:
    """Resolve CLI ``--source`` and optional ``--kind`` to a canonical ``external_*`` tag."""
    src_clean = source.strip().lower()
    kind_clean = kind.strip().lower() if kind is not None else None

    alias_map = {
        "external_spracklen": "external_spracklen",
        "spracklen": "external_spracklen",
        "external_depscope": "external_depscope",
        "depscope": "external_depscope",
    }

    if src_clean == "external":
        if kind_clean is None:
            return "external_spracklen"
        if kind_clean in alias_map:
            return alias_map[kind_clean]
        raise ValueError(
            f"Invalid --kind '{kind}'. Expected 'external_spracklen' or 'external_depscope'."
        )

    if src_clean in alias_map:
        resolved = alias_map[src_clean]
        if kind_clean is not None:
            kind_resolved = alias_map.get(kind_clean)
            if kind_resolved != resolved:
                raise ValueError(
                    f"Conflicting --source '{source}' and --kind '{kind}'."
                )
        return resolved

    raise ValueError(
        f"Unsupported --source '{source}'. Expected 'external', "
        "'external_spracklen', or 'external_depscope'."
    )


def _parse_eco(val: Any) -> Ecosystem | None:
    if not isinstance(val, str):
        return None
    return _ECOSYSTEM_ALIASES.get(val.strip().lower())


def _extract_dict_entry(
    obj: dict[str, Any], default_ecosystem: Ecosystem | None
) -> tuple[Ecosystem | None, str] | None:
    raw_name = obj.get("normalized_name") or obj.get("name") or obj.get("package") or ""
    if not isinstance(raw_name, str):
        return None
    raw_name = raw_name.strip()
    if not raw_name:
        return None
    row_eco = _parse_eco(obj.get("ecosystem")) or default_ecosystem
    return row_eco, raw_name


def parse_external_file(
    file_path: Path | str,
    source_kind: str,
    ecosystem: Ecosystem | None = None,
) -> ExternalParseResult:
    """Parse an external hallucinated-package file (.txt, .csv, .jsonl, .json).

    Normalizes names per ecosystem (TRD §6.1), skips invalid identifiers,
    deduplicates by ``(ecosystem, normalized_name)``, and keeps PyPI and npm
    records strictly separate.
    """
    if source_kind not in VALID_EXTERNAL_SOURCE_KINDS:
        raise ValueError(f"Invalid external source_kind: '{source_kind}'")

    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"External list file not found: {path}")

    raw_bytes = path.read_bytes()
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    text = raw_bytes.decode("utf-8")
    now = _now_utc()

    raw_items: list[tuple[Ecosystem | None, str]] = []
    skipped_invalid = 0

    stripped_all = text.lstrip()
    if stripped_all.startswith("["):
        # JSON array format
        try:
            loaded = json.loads(stripped_all)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Malformed JSON file {path}: {exc}") from exc
        if not isinstance(loaded, list):
            raise ValueError(f"Expected JSON array in {path}")
        for entry in loaded:
            if isinstance(entry, dict):
                parsed = _extract_dict_entry(entry, ecosystem)
                if parsed is None:
                    skipped_invalid += 1
                else:
                    raw_items.append(parsed)
            elif isinstance(entry, str):
                clean_s = entry.strip()
                if clean_s:
                    raw_items.append((ecosystem, clean_s))
            else:
                skipped_invalid += 1
    elif path.suffix.lower() == ".csv":
        reader = csv.reader(io.StringIO(text))
        rows_list = [r for r in reader if r and any(c.strip() for c in r)]
        if rows_list:
            header = [c.strip().lower() for c in rows_list[0]]
            has_header = any(
                h in header for h in ("name", "normalized_name", "package", "ecosystem")
            )
            if has_header:
                name_idx = next(
                    (
                        i
                        for i, h in enumerate(header)
                        if h in ("normalized_name", "name", "package", "identifier")
                    ),
                    None,
                )
                eco_idx = next(
                    (i for i, h in enumerate(header) if h == "ecosystem"),
                    None,
                )
                if name_idx is None:
                    raise ValueError(
                        f"CSV header in {path} must include a name/package column"
                    )
                for row in rows_list[1:]:
                    if name_idx >= len(row):
                        skipped_invalid += 1
                        continue
                    row_name = row[name_idx].strip()
                    row_eco = (
                        _parse_eco(row[eco_idx])
                        if eco_idx is not None and eco_idx < len(row)
                        else ecosystem
                    )
                    if (
                        eco_idx is not None
                        and eco_idx < len(row)
                        and _parse_eco(row[eco_idx]) is None
                    ):
                        skipped_invalid += 1
                        continue
                    if not row_name:
                        skipped_invalid += 1
                        continue
                    raw_items.append((row_eco, row_name))
            else:
                for row in rows_list:
                    if len(row) >= 2:
                        first_eco = _parse_eco(row[0])
                        second_eco = _parse_eco(row[1])
                        if first_eco is not None:
                            raw_items.append((first_eco, row[1].strip()))
                        elif second_eco is not None:
                            raw_items.append((second_eco, row[0].strip()))
                        else:
                            skipped_invalid += 1
                    else:
                        raw_items.append((ecosystem, row[0].strip()))
    else:
        # Line-oriented (.jsonl, .txt, or mixed)
        for line in text.splitlines():
            clean = line.strip()
            if not clean or clean.startswith("#"):
                continue
            if clean.startswith("{"):
                try:
                    obj = json.loads(clean)
                except json.JSONDecodeError:
                    skipped_invalid += 1
                    continue
                if not isinstance(obj, dict):
                    skipped_invalid += 1
                    continue
                parsed = _extract_dict_entry(obj, ecosystem)
                if parsed is None:
                    skipped_invalid += 1
                else:
                    raw_items.append(parsed)
            elif "," in clean:
                parts = [p.strip() for p in clean.split(",", 1)]
                first_eco = _parse_eco(parts[0])
                second_eco = _parse_eco(parts[1])
                if first_eco is not None:
                    raw_items.append((first_eco, parts[1]))
                elif second_eco is not None:
                    raw_items.append((second_eco, parts[0]))
                else:
                    skipped_invalid += 1
            else:
                raw_items.append((ecosystem, clean))

    records: list[ExternalImportRecord] = []
    seen: set[tuple[str, str]] = set()
    duplicates_skipped = 0
    pypi_count = 0
    npm_count = 0

    for row_eco, raw_name in raw_items:
        if row_eco is None:
            skipped_invalid += 1
            continue
        if ecosystem is not None and row_eco != ecosystem:
            skipped_invalid += 1
            continue
        try:
            norm = normalize_name(raw_name, row_eco)
        except InvalidIdentifier:
            skipped_invalid += 1
            continue

        key = (row_eco.value, norm)
        if key in seen:
            duplicates_skipped += 1
            continue
        seen.add(key)

        if row_eco == Ecosystem.PYPI:
            pypi_count += 1
        elif row_eco == Ecosystem.NPM:
            npm_count += 1

        records.append(
            ExternalImportRecord(
                ecosystem=row_eco,
                normalized_name=norm,
                raw_name=raw_name,
                source_kind=source_kind,
                role="A",
                label=1,
                imported_at=now,
                source_file_sha256=file_sha256,
            )
        )

    return ExternalParseResult(
        source_kind=source_kind,
        records=records,
        file_sha256=file_sha256,
        skipped_invalid=skipped_invalid,
        duplicates_skipped=duplicates_skipped,
        pypi_count=pypi_count,
        npm_count=npm_count,
    )


def get_external_staging_dir(db_path: Path | str) -> Path:
    """Return local staging directory ``<db_dir>/external`` (kept local, gitignored)."""
    p = Path(db_path)
    if str(p) == ":memory:":
        return Path("./var/external")
    return p.parent / "external"


def read_staged_records(staging_file: Path) -> list[ExternalImportRecord]:
    """Read existing staged external positive records from a local JSONL file."""
    if not staging_file.is_file():
        return []
    records: list[ExternalImportRecord] = []
    for line in staging_file.read_text(encoding="utf-8").splitlines():
        clean = line.strip()
        if not clean:
            continue
        try:
            obj = json.loads(clean)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        eco = _parse_eco(obj.get("ecosystem"))
        norm = obj.get("normalized_name")
        kind = obj.get("source_kind")
        if eco is None or not isinstance(norm, str) or kind not in VALID_EXTERNAL_SOURCE_KINDS:
            continue
        records.append(
            ExternalImportRecord(
                ecosystem=eco,
                normalized_name=norm,
                raw_name=str(obj.get("raw_name") or norm),
                source_kind=kind,
                role="A",
                label=1,
                imported_at=str(obj.get("imported_at") or _now_utc()),
                source_file_sha256=str(obj.get("source_file_sha256") or ""),
            )
        )
    return records


def import_external_list(
    file_path: Path | str,
    *,
    source: str = "external",
    kind: str | None = None,
    ecosystem: Ecosystem | None = None,
    staging_dir: Path | str = Path("./var/external"),
) -> ExternalImportSummary:
    """Validate, normalize, tag (``external_*``), and stage an external positive list locally.

    Raises:
        ValueError: On invalid source/kind, malformed input, or zero valid records.
        FileNotFoundError: If ``file_path`` does not exist.
    """
    source_kind = resolve_external_source_kind(source, kind=kind)
    parsed = parse_external_file(file_path, source_kind=source_kind, ecosystem=ecosystem)
    if not parsed.records:
        raise ValueError(
            f"No valid external records found in {file_path} "
            f"(skipped_invalid={parsed.skipped_invalid})."
        )

    out_dir = Path(staging_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    staging_file = out_dir / f"{source_kind}.jsonl"

    existing = read_staged_records(staging_file)
    merged: dict[tuple[str, str], ExternalImportRecord] = {
        (rec.ecosystem.value, rec.normalized_name): rec for rec in existing
    }
    newly_added = 0
    for rec in parsed.records:
        key = (rec.ecosystem.value, rec.normalized_name)
        if key not in merged:
            newly_added += 1
            merged[key] = rec

    ordered = sorted(merged.values(), key=lambda r: (r.ecosystem.value, r.normalized_name))
    lines = [json.dumps(r.to_dict(), sort_keys=True) for r in ordered]
    staging_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    pypi_total = sum(1 for r in ordered if r.ecosystem == Ecosystem.PYPI)
    npm_total = sum(1 for r in ordered if r.ecosystem == Ecosystem.NPM)

    return ExternalImportSummary(
        source_kind=source_kind,
        staging_file=staging_file,
        file_sha256=parsed.file_sha256,
        imported_from_file=len(parsed.records),
        newly_added=newly_added,
        total_staged=len(ordered),
        pypi_count=pypi_total,
        npm_count=npm_total,
        skipped_invalid=parsed.skipped_invalid,
        duplicates_skipped=parsed.duplicates_skipped,
    )
