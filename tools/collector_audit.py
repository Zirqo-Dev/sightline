"""Read-only coverage counts for collector series. No network. No writes.

Counts manifest and pool-snap rows. A priced row has numeric sol and token
reserves. Death logs are not opened. Rows whose type is obs, label, skip, or
death are not coverage outcomes.

Book, ledger, and fill names are refused before they are opened. Any path
under lst-count-data is refused, except lst_status(), which opens only a
file named status.json and does not walk that tree.

The locked-field check is the same pattern as tools.replay.load. No flag,
environment variable, or caller clock can skip a refuse.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from tools.replay.load import BANNED_NAMES, ReplayRefused, _LOCKED_FIELD

_SKIP_TYPES = frozenset({"obs", "label", "skip", "death"})
_BOOK_NAMES = BANNED_NAMES


def _finite(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value == value


def _count(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _resolved(row: dict, key: str):
    if _finite(row.get(key)):
        return row.get(key)
    inputs = row.get("inputs")
    if isinstance(inputs, dict) and _finite(inputs.get(key)):
        return inputs.get(key)
    reserve = row.get("reserve")
    if isinstance(reserve, dict) and _finite(reserve.get(key)):
        return reserve.get(key)
    return None


def _priced(row: dict) -> bool:
    return _resolved(row, "sol") is not None and _resolved(row, "token") is not None


def _quantile(values: list[float], q: float):
    """Linear rank on the sorted values. q is 0..1. Empty is None."""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * q
    lo = int(rank)
    hi = min(lo + 1, len(ordered) - 1)
    frac = rank - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def _share(numer: int, denom: int):
    if denom <= 0:
        return None
    return numer / denom


def _resolved_path(path: Path) -> Path:
    try:
        return Path(os.path.realpath(path))
    except OSError as exc:
        raise ReplayRefused("refused: path cannot be resolved") from exc


def _refuse_series(path: Path) -> None:
    """Book names and lst-count-data, before the file is opened."""
    if path.name in _BOOK_NAMES:
        raise ReplayRefused(f"refused: {path.name} is not a coverage source")
    if "lst-count-data" in path.parts:
        raise ReplayRefused("refused: lst-count-data is not a coverage source")
    resolved = _resolved_path(path)
    if resolved.name in _BOOK_NAMES:
        raise ReplayRefused(f"refused: {resolved.name} is not a coverage source")
    if "lst-count-data" in resolved.parts:
        raise ReplayRefused("refused: lst-count-data is not a coverage source")


def _read_text(path: Path) -> str:
    with path.open("r", encoding="utf-8") as handle:
        text = handle.read()
    if _LOCKED_FIELD.search(text):
        raise ReplayRefused(f"refused: {path.name} contains a locked field")
    return text


def _rows(path: Path) -> list[dict]:
    text = _read_text(path)
    rows = []
    for n, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ReplayRefused(f"refused: {path.name} line {n} is not json") from exc
        if not isinstance(row, dict):
            raise ReplayRefused(f"refused: {path.name} line {n} is not an object")
        rows.append(row)
    return rows


def _kind(path: Path) -> str | None:
    name = path.name
    if name.startswith("death-"):
        return "death"
    if name.startswith("manifest-") and name.endswith(".jsonl"):
        return "manifest"
    if name.startswith("pool-snaps-") and name.endswith(".jsonl"):
        return "snap"
    if name.startswith("universe-snaps-") and name.endswith(".jsonl"):
        return "universe"
    if name.startswith("long-follow-") and name.endswith(".jsonl"):
        return "long"
    if name.startswith("ext-run-") and name.endswith(".jsonl"):
        return "ext_run"
    return None


def _empty_mint_window() -> dict:
    return {
        "mints": 0,
        "no_reserve_24h": 0,
        "no_price_24h": 0,
        "with_fallback_24h": 0,
        "never_looked_up_24h": 0,
        "never_looked_up_60m": 0,
        "no_reserve_share": None,
        "no_price_share": None,
    }


def _empty_ext() -> dict:
    return {
        "rows": 0,
        "b2_read": 0,
        "b3_read": 0,
        "b3_shape_fail": 0,
        "b4_fallback_present": 0,
        "b4_fallback_absent": 0,
        "stopped": 0,
        "flag_rejected": 0,
        "no_v2_header": 0,
    }


def _empty_series() -> dict:
    return {
        "candidate_rows": 0,
        "not_attempted_rows": 0,
        "not_attempted_share": None,
        "candidate_rows_without_reserves": 0,
        "snap_rows": 0,
        "null_reserve_rows": 0,
        "null_reserve_share": None,
        "priced_snap_rows": 0,
        "universe_rows": 0,
        "long_follow_rows": 0,
        "obs_span": {"mints": 0, "median_h": None, "p90_h": None},
        "priced_share": {"snap_rows": 0, "priced_rows": 0, "share": None},
        "mint_24h": _empty_mint_window(),
        "ext_passes": _empty_ext(),
        "skipped_death_files": 0,
        "skipped_rows": 0,
        "scan_headers": 0,
    }


def _series_files(path: Path) -> list[Path]:
    """The path itself is refused when it is a book or lst-count-data.

    A book file sitting next to a series is not opened. A child that resolves
    into lst-count-data is refused before it is opened.
    """
    _refuse_series(path)
    given = Path(path)
    resolved = _resolved_path(given)
    if resolved.is_file():
        return [given]
    if not resolved.is_dir():
        raise ReplayRefused("refused: series path is not a file or directory")
    found = []
    for child in sorted(resolved.iterdir()):
        if child.name in _BOOK_NAMES:
            continue
        if "lst-count-data" in child.parts:
            raise ReplayRefused("refused: lst-count-data is not a coverage source")
        child_resolved = _resolved_path(child)
        if child_resolved.name in _BOOK_NAMES:
            continue
        if "lst-count-data" in child_resolved.parts:
            raise ReplayRefused("refused: lst-count-data is not a coverage source")
        if not child_resolved.is_file():
            continue
        found.append(child)
    return found


def _row_time(row: dict):
    for key in ("t_s", "fetched_at_s"):
        stamp = _count(row.get(key))
        if stamp is not None:
            return stamp
    return None


def _has_fallback(row: dict) -> bool:
    return _finite(row.get("fallback_price_native")) or _finite(row.get("fallback_price_usd"))


def _reserve_read(row: dict) -> bool:
    """Priced snap with no error. A fallback quote is not a reserve read."""
    return _priced(row) and not row.get("error")


def _mint_window(first: dict, lookups: dict, reserves: dict, fallbacks: dict) -> dict:
    """Counts only. Mint ids stay in the local maps and are not copied out.

    First seen is the earliest manifest candidate t_s. A reserve read is a
    pool-snap in the next 24 h with numeric sol and token and no error. A
    fallback is a numeric fallback price on a universe or long-follow row in
    that same window. Never looked up means no candidate in the window whose
    pool_lookup is anything other than not_attempted.
    """
    out = _empty_mint_window()
    day = 24 * 3600
    hour = 3600
    for mint, t0 in first.items():
        out["mints"] += 1
        reserve_hit = any(t0 <= t <= t0 + day for t in reserves.get(mint, ()))
        fallback_hit = any(t0 <= t <= t0 + day for t in fallbacks.get(mint, ()))
        looked_24 = any(t0 <= t <= t0 + day for t in lookups.get(mint, ()))
        looked_60 = any(t0 <= t <= t0 + hour for t in lookups.get(mint, ()))
        if not reserve_hit:
            out["no_reserve_24h"] += 1
        if not reserve_hit and not fallback_hit:
            out["no_price_24h"] += 1
        if fallback_hit:
            out["with_fallback_24h"] += 1
        if not looked_24:
            out["never_looked_up_24h"] += 1
        if not looked_60:
            out["never_looked_up_60m"] += 1
    out["no_reserve_share"] = _share(out["no_reserve_24h"], out["mints"])
    out["no_price_share"] = _share(out["no_price_24h"], out["mints"])
    return out


def _add_ext(report: dict, row: dict) -> None:
    block = report["ext_passes"]
    block["rows"] += 1
    for key in ("b2_read", "b3_read", "b3_shape_fail", "b4_fallback_present", "b4_fallback_absent"):
        count = _count(row.get(key))
        if count is not None:
            block[key] += count
    if row.get("stopped"):
        block["stopped"] += 1
    if row.get("flag_parse") == "rejected":
        block["flag_rejected"] += 1
    if row.get("no_v2_header"):
        block["no_v2_header"] += 1


def audit_series(path) -> dict:
    """Counts for manifest, pool-snap, and group (b) files, or a directory of them.

    Does not open book files, death logs, ext-follow-state, or anything under
    lst-count-data. The mint window is counts only.
    """
    path = Path(path)
    report = _empty_series()
    spans: dict[str, list[int]] = {}
    first: dict[str, int] = {}
    lookups: dict[str, list[int]] = {}
    reserves: dict[str, list[int]] = {}
    fallbacks: dict[str, list[int]] = {}
    for item in _series_files(path):
        kind = _kind(item)
        if kind == "death":
            report["skipped_death_files"] += 1
            continue
        if kind not in {"manifest", "snap", "universe", "long", "ext_run"}:
            continue
        for row in _rows(item):
            row_type = row.get("type")
            if row_type in _SKIP_TYPES:
                report["skipped_rows"] += 1
                continue
            if kind == "ext_run":
                _add_ext(report, row)
                continue
            if kind in {"universe", "long"}:
                if kind == "universe":
                    report["universe_rows"] += 1
                else:
                    report["long_follow_rows"] += 1
                mint = row.get("mint")
                stamp = _row_time(row)
                if isinstance(mint, str) and mint and stamp is not None and _has_fallback(row):
                    fallbacks.setdefault(mint, []).append(stamp)
                continue
            if kind == "manifest":
                if row_type == "scan":
                    report["scan_headers"] += 1
                    continue
                report["candidate_rows"] += 1
                if row.get("pool_lookup") == "not_attempted":
                    report["not_attempted_rows"] += 1
                if not _priced(row):
                    report["candidate_rows_without_reserves"] += 1
                mint = row.get("mint")
                stamp = _count(row.get("t_s"))
                if isinstance(mint, str) and mint and stamp is not None:
                    prev = first.get(mint)
                    if prev is None or stamp < prev:
                        first[mint] = stamp
                    if row.get("pool_lookup") != "not_attempted":
                        lookups.setdefault(mint, []).append(stamp)
                continue
            report["snap_rows"] += 1
            priced = _priced(row)
            if priced:
                report["priced_snap_rows"] += 1
            else:
                report["null_reserve_rows"] += 1
            mint = row.get("mint")
            t_s = row.get("t_s")
            if isinstance(mint, str) and mint and _count(t_s) is not None:
                spans.setdefault(mint, []).append(int(t_s))
                if _reserve_read(row):
                    reserves.setdefault(mint, []).append(int(t_s))
    hours = []
    for stamps in spans.values():
        hours.append((max(stamps) - min(stamps)) / 3600.0)
    report["not_attempted_share"] = _share(report["not_attempted_rows"], report["candidate_rows"])
    report["null_reserve_share"] = _share(report["null_reserve_rows"], report["snap_rows"])
    report["obs_span"] = {
        "mints": len(hours),
        "median_h": _quantile(hours, 0.5),
        "p90_h": _quantile(hours, 0.9),
    }
    report["priced_share"] = {
        "snap_rows": report["snap_rows"],
        "priced_rows": report["priced_snap_rows"],
        "share": _share(report["priced_snap_rows"], report["snap_rows"]),
    }
    report["mint_24h"] = _mint_window(first, lookups, reserves, fallbacks)
    return report


def _lst_counts(doc: dict) -> dict:
    captured = _count(doc.get("captured"))
    coverage = doc.get("coverage")
    if captured is None and isinstance(coverage, dict):
        captured = _count(coverage.get("captured"))
    elapsed = _count(doc.get("elapsed"))
    if elapsed is None:
        elapsed = _count(doc.get("elapsed_slots"))
    if elapsed is None:
        elapsed = _count(doc.get("slot"))
    window = _count(doc.get("window"))
    if window is None:
        window = _count(doc.get("window_slots"))
    if window is None:
        window = _count(doc.get("expected_slots"))
    if window is None and isinstance(coverage, dict):
        window = _count(coverage.get("expected"))
    if captured is None or elapsed is None or window is None:
        raise ReplayRefused("refused: status.json has no coverage counts")
    return {
        "status": "ok",
        "captured": captured,
        "elapsed_slots": elapsed,
        "window_slots": window,
        "elapsed_coverage": f"{captured}/{elapsed}",
        "window_coverage": f"{captured}/{window}",
        "elapsed_share": _share(captured, elapsed),
        "window_share": _share(captured, window),
    }


def lst_status(path) -> dict:
    """Elapsed and full-window coverage from one status.json. Nothing else.

    A missing file is MISSING. Sibling files are not listed and not opened.
    Token identifiers, capture payloads, and locked fields are not copied out.
    """
    given = Path(path)
    if given.name != "status.json":
        raise ReplayRefused("refused: lst coverage reads only status.json")
    if given.name in _BOOK_NAMES:
        raise ReplayRefused(f"refused: {given.name} is not a coverage source")
    if not given.exists():
        return {"status": "MISSING"}
    if not given.is_file():
        raise ReplayRefused("refused: status.json is not a file")
    resolved = _resolved_path(given)
    if resolved.name != "status.json" or resolved.name in _BOOK_NAMES:
        raise ReplayRefused("refused: lst coverage reads only status.json")
    text = _read_text(given)
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ReplayRefused("refused: status.json is not json") from exc
    if not isinstance(doc, dict):
        raise ReplayRefused("refused: status.json is not an object")
    return _lst_counts(doc)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read-only collector coverage counts.")
    parser.add_argument("--series", help="manifest and pool-snap file or directory")
    parser.add_argument("--lst-status", help="one status.json; a missing file is MISSING")
    args = parser.parse_args(argv)
    if not args.series and not args.lst_status:
        parser.error("pass --series or --lst-status")
    try:
        report = {}
        if args.series:
            report["series"] = audit_series(args.series)
        if args.lst_status:
            report["lst"] = lst_status(args.lst_status)
    except (ReplayRefused, OSError) as exc:
        print(f"coverage: {exc}", file=sys.stderr)
        return 2
    json.dump(report, sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
