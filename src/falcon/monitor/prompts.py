"""Prompt corpus reader and validator (TRD §10, IMPLEMENTATION_PLAN P5-T1)."""
from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from pathlib import Path

from falcon.domain.types import Ecosystem

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PromptRecord:
    """A human-reviewed coding task prompt from prompts_{pypi,npm}.jsonl."""

    id: str
    ecosystem: Ecosystem
    language: str
    category: str
    text: str


def load_prompts(file_path: Path) -> tuple[list[PromptRecord], int, str]:
    """Read prompts from a JSONL file, validating each line against the required schema.

    Returns:
        tuple of (valid_records, skipped_lines_count, file_sha256)
    """
    if not file_path.is_file():
        raise FileNotFoundError(f"Prompts file not found: {file_path}")

    raw_bytes = file_path.read_bytes()
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()

    records: list[PromptRecord] = []
    skipped = 0

    text = raw_bytes.decode("utf-8")
    for line_num, line in enumerate(text.splitlines(), start=1):
        clean = line.strip()
        if not clean:
            continue

        try:
            data = json.loads(clean)
        except json.JSONDecodeError as exc:
            logger.warning("Skipping invalid JSON line %d in %s: %s", line_num, file_path.name, exc)
            skipped += 1
            continue

        if not isinstance(data, dict):
            logger.warning("Skipping non-dict JSON line %d in %s", line_num, file_path.name)
            skipped += 1
            continue

        p_id = data.get("id")
        eco_raw = data.get("ecosystem")
        lang = data.get("language")
        cat = data.get("category")
        p_text = data.get("text")

        if not (
            isinstance(p_id, str)
            and p_id.strip()
            and isinstance(eco_raw, str)
            and eco_raw.strip()
            and isinstance(lang, str)
            and lang.strip()
            and isinstance(cat, str)
            and cat.strip()
            and isinstance(p_text, str)
            and p_text.strip()
        ):
            logger.warning(
                "Skipping prompt line %d in %s with missing/empty fields", line_num, file_path.name
            )
            skipped += 1
            continue

        try:
            eco = Ecosystem(eco_raw.strip().lower())
        except ValueError:
            logger.warning(
                "Skipping prompt line %d in %s with unknown ecosystem '%s'",
                line_num,
                file_path.name,
                eco_raw,
            )
            skipped += 1
            continue

        records.append(
            PromptRecord(
                id=p_id.strip(),
                ecosystem=eco,
                language=lang.strip(),
                category=cat.strip(),
                text=p_text.strip(),
            )
        )

    return records, skipped, file_sha256
