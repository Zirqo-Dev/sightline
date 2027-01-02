"""Shared loaders and threshold helpers for the offline research tools.

No network. Book ledgers and desk-data paths are refused before they are opened.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

BANNED_NAMES = frozenset({
    "positions.json",
    "trades.csv",
    "paper.json",
    "books.json",
    "captures.jsonl",
    "fills.csv",
    "ledger.csv",
})
BANNED_PARTS = frozenset({
    "desk-data",
    "lst-count-data",
    "races-data",
})


class ResearchError(ValueError):
    """The input cannot be scored."""


def refuse_path(path) -> Path:
    """Return a resolved path, or raise if it names a live book or desk-data file."""
    resolved = Path(path).expanduser()
    try:
        resolved = resolved.resolve()
    except OSError as exc:
        raise ResearchError(f"cannot resolve {path}") from exc
    name = resolved.name.casefold()
    if name in BANNED_NAMES:
        raise ResearchError(f"refused book file: {resolved.name}")
    parts = {part.casefold() for part in resolved.parts}
    hit = parts & BANNED_PARTS
    if hit:
        raise ResearchError(f"refused path part: {sorted(hit)[0]}")
    return resolved


def _stat_id(path):
    """Return (st_dev, st_ino) when the path exists, else None."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (info.st_dev, info.st_ino)


def refuse_log_path(path, *protected):
    """Resolve a log path. Refuse book files, desk-data, hard links, and protected inputs."""
    resolved = refuse_path(path)
    log_id = _stat_id(resolved)
    if log_id is not None:
        try:
            nlink = os.stat(resolved).st_nlink
        except OSError as exc:
            raise ResearchError(f"cannot stat {resolved}") from exc
        if nlink > 1:
            raise ResearchError("refused log path: hard link")
    for other in protected:
        if other is None:
            continue
        try:
            other_resolved = Path(other).expanduser().resolve()
        except OSError as exc:
            raise ResearchError(f"cannot resolve {other}") from exc
        if resolved == other_resolved:
            raise ResearchError("refused log path: same as input or protected file")
        other_id = _stat_id(other_resolved)
        if log_id is not None and other_id is not None and log_id == other_id:
            raise ResearchError("refused log path: hard link to input or protected file")
    return resolved


def load_json(path):
    resolved = refuse_path(path)
    try:
        text = resolved.read_text(encoding="utf-8")
    except OSError as exc:
        raise ResearchError(f"cannot read {resolved}") from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise ResearchError(f"malformed JSON in {resolved.name}") from exc


def load_records(path):
    """Load a JSON list, a JSON object with a records/transactions/signals/candidates list, or JSONL."""
    resolved = refuse_path(path)
    try:
        text = resolved.read_text(encoding="utf-8")
    except OSError as exc:
        raise ResearchError(f"cannot read {resolved}") from exc
    stripped = text.strip()
    if not stripped:
        return []
    if stripped[0] in "[{":
        try:
            payload = json.loads(stripped)
        except json.JSONDecodeError:
            payload = None
        if payload is not None:
            return _as_records(payload)
    records = []
    for line_no, line in enumerate(text.splitlines(), 1):
        row = line.strip()
        if not row:
            continue
        try:
            records.append(json.loads(row))
        except json.JSONDecodeError as exc:
            raise ResearchError(f"malformed JSONL at line {line_no}") from exc
    return records


def _as_records(payload):
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("records", "transactions", "signals", "candidates", "launches", "volumes"):
            value = payload.get(key)
            if isinstance(value, list):
                return value
        return [payload]
    raise ResearchError("input must be a JSON object, a JSON list, or JSONL")


def load_config(path, defaults, section=None):
    """Merge a JSON object of thresholds onto documented defaults.

    A combined file may nest one object per tool under wash, bundle, pit, rug,
    liquidity, or whale.
    """
    merged = dict(defaults)
    if path is None:
        return merged
    payload = load_json(path)
    if not isinstance(payload, dict):
        raise ResearchError("config must be a JSON object")
    if section and section in payload and isinstance(payload[section], dict):
        payload = payload[section]
    for key, value in payload.items():
        if key not in defaults:
            raise ResearchError(f"unknown config key: {key}")
        merged[key] = value
    return merged


def finite_number(value, name):
    if isinstance(value, bool) or value is None:
        raise ResearchError(f"{name} must be a finite number")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ResearchError(f"{name} must be a finite number") from exc
    if not math.isfinite(number):
        raise ResearchError(f"{name} must be a finite number")
    return number


def require_keys(defaults, overrides):
    merged = dict(defaults)
    for key, value in (overrides or {}).items():
        if value is None:
            continue
        if key not in defaults:
            raise ResearchError(f"unknown threshold: {key}")
        merged[key] = value
    return merged
