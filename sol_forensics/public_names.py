"""Public ids for Solana forensics. Token mints stay.

Public files are aggregate totals only. This module does not publish per-wallet
ids, transaction signatures, or a funding cache. Raw addresses stay in memory
for tracing. The private repo receives the raw funding cache when its token is set.
"""
import hashlib
import json
import pathlib
import re

_SOL = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")


def public_id(addr):
    return "w-" + hashlib.sha256(addr.encode()).hexdigest()[:8]


def cache_is_public(data):
    """True when a funding cache has no raw wallet keys left to trace with."""
    if not isinstance(data, dict) or not data:
        return True
    for key, rec in data.items():
        if isinstance(key, str) and _SOL.fullmatch(key):
            return False
        if not isinstance(rec, dict):
            continue
        for field in ("wallet", "funder"):
            value = rec.get(field)
            if isinstance(value, str) and _SOL.fullmatch(value):
                return False
    return True


def _write(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")


def drop_public_cache(path):
    """Delete a public funding cache. A raw map is remembered for the private flush."""
    path = pathlib.Path(path)
    if not path.is_file():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = None
    if isinstance(data, dict) and not cache_is_public(data):
        from sol_forensics.private_cache import current, remember
        if current(path) is None:
            remember(path, data)
    path.unlink()


def redact_public_tree(base):
    """Rewrite reports and panel notes to totals. Delete the public funding cache.

    Config is left alone: the scanner matches known infrastructure by raw address.
    A raw cache is remembered for a private-repo flush before the public file is removed.
    """
    base = pathlib.Path(base)
    reports = base / "reports"
    if reports.is_dir():
        from sol_forensics.engine import _write_panel, public_report
        for path in sorted(reports.glob("*.json")):
            try:
                doc = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if isinstance(doc, dict):
                _write(path, public_report(doc))
        _write_panel(base / "panel.json", reports)
    drop_public_cache(base / "cache" / "funding.json")
