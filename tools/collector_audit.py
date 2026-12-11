"""Read-only coverage counts for collector series. No network. No writes.

Counts manifest and pool-snap rows. A priced row has numeric sol and token
reserves. Death logs are not opened. Rows whose type is obs, label, skip, or
death are not coverage outcomes.

Book, ledger, and fill names are refused before they are opened. Any path
under lst-count-data is refused, except lst_status(), which opens only a
file named status.json and does not walk that tree.

The locked-field check is the same pattern as tools.replay.load. No flag,
environment variable, or caller clock can skip a refuse.

Slot coverage is the 48 scheduled HHMM ids in a UTC day. That denominator
does not follow ext-run rows or commit counts.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import date, timedelta
from pathlib import Path

from tools.replay.load import BANNED_NAMES, ReplayRefused, _LOCKED_FIELD
from tools.slot_redispatch import EXPECTED_SLOT_IDS, SLOT_DENOMINATOR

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
        "hook_errors": 0,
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
        "ext_days": {},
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
    if row.get("outcome") == "hook_error":
        block["hook_errors"] += 1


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
        if kind == "ext_run":
            rows, _skipped = _read_ext(item)
            for row in rows:
                _add_ext(report, row)
            continue
        for row in _rows(item):
            row_type = row.get("type")
            if row_type in _SKIP_TYPES:
                report["skipped_rows"] += 1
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
    report["ext_days"] = _ext_days(path)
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


def _utc_day(stamp):
    count = _count(stamp)
    if count is None:
        return None
    try:
        return time.strftime("%Y%m%d", time.gmtime(int(count)))
    except (OverflowError, OSError, ValueError):
        return None


def _name_day(name: str):
    stem = name[:-6] if name.endswith(".jsonl") else name
    for prefix in ("ext-run-", "manifest-"):
        if not stem.startswith(prefix):
            continue
        day = stem[len(prefix):].split("-", 1)[0]
        if len(day) == 8 and day.isdigit():
            return day
    return None


def _empty_ext_day() -> dict:
    return {
        "scans": 0,
        "mints": {"b2": 0, "b3": 0},
        "cap_left": 0,
        "stops": {"size": 0, "size_unknown": 0, "other": 0},
        "flag_rejected": 0,
        "hook_errors": 0,
        "no_v2_header": 0,
        "v2_bytes": None,
        "skipped_lines": 0,
    }


def _empty_v2_day() -> dict:
    return {"headers": 0, "follow_stop": 0, "follow_skipped_budget": 0, "extra_calls": []}


def _add_ext_day(days: dict, day: str, row: dict) -> None:
    bucket = days.setdefault(day, _empty_ext_day())
    bucket["scans"] += 1
    b2 = _count(row.get("b2_read"))
    b3 = _count(row.get("b3_read"))
    left = _count(row.get("cap_left"))
    if b2 is not None:
        bucket["mints"]["b2"] += b2
    if b3 is not None:
        bucket["mints"]["b3"] += b3
    if left is not None:
        bucket["cap_left"] += left
    reason = row.get("stopped")
    if reason in ("size", "size_unknown"):
        bucket["stops"][reason] += 1
    elif reason:
        bucket["stops"]["other"] += 1
    if row.get("flag_parse") == "rejected":
        bucket["flag_rejected"] += 1
    if row.get("outcome") == "hook_error":
        bucket["hook_errors"] += 1
    if row.get("no_v2_header"):
        bucket["no_v2_header"] += 1
    size = row.get("v2_bytes")
    if _finite(size) and not isinstance(size, bool) and size >= 0:
        current = bucket["v2_bytes"]
        bucket["v2_bytes"] = size if current is None else max(current, size)


def _add_v2_day(days: dict, day: str, row: dict) -> None:
    bucket = days.setdefault(day, _empty_v2_day())
    bucket["headers"] += 1
    if row.get("follow_stop"):
        bucket["follow_stop"] += 1
    skipped = _count(row.get("follow_skipped_budget"))
    if skipped is not None:
        bucket["follow_skipped_budget"] += skipped
    extra = row.get("extra_calls")
    if _finite(extra) and not isinstance(extra, bool) and extra >= 0:
        bucket["extra_calls"].append(extra)


def _plain_id(value):
    """A run id short enough to be a scan slot, not a mint."""
    if not isinstance(value, str) or not value or len(value) > 32:
        return None
    allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"
    if any(ch not in allowed for ch in value):
        return None
    return value


def _header_id(row: dict):
    for key in ("scan_id", "run_id"):
        found = _plain_id(row.get(key))
        if found is not None:
            return found
    return None


def _bad_ext_counter(row: dict) -> bool:
    for key in ("b2_read", "b3_read", "cap_left"):
        if key not in row or row[key] is None:
            continue
        if _count(row[key]) is None:
            return True
    return False


def _read_ext(path: Path):
    """(good rows, skipped day hints). A bad ext-run line is skipped.

    A hint is the row's UTC day when the line parsed that far, else None.
    A locked field still refuses. This does not raise for malformed JSON.
    """
    text = _read_text(path)
    rows = []
    skipped = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            skipped.append(None)
            continue
        if not isinstance(row, dict) or row.get("type") != "ext_run" or _bad_ext_counter(row):
            day = _utc_day(row.get("t_s")) if isinstance(row, dict) else None
            skipped.append(day)
            continue
        rows.append(row)
    return rows, skipped


def _day_bundle(path):
    """(ext totals, v2 stats, header ids, ext ids, unscoped bad lines). Counts only."""
    ext: dict = {}
    v2: dict = {}
    headers: dict = {}
    ext_ids: dict = {}
    unscoped = 0
    for item in _series_files(path):
        kind = _kind(item)
        if kind not in {"ext_run", "manifest"}:
            continue
        file_day = _name_day(item.name)
        if kind == "ext_run":
            rows, skipped = _read_ext(item)
            for hint in skipped:
                mark = hint or file_day
                if not mark:
                    unscoped += 1
                    continue
                bucket = ext.setdefault(mark, _empty_ext_day())
                bucket["skipped_lines"] += 1
            for row in rows:
                day = _utc_day(row.get("t_s")) or file_day
                if not day:
                    unscoped += 1
                    continue
                _add_ext_day(ext, day, row)
                rid = _header_id(row)
                if rid is not None:
                    ext_ids.setdefault(day, set()).add(rid)
            continue
        for row in _rows(item):
            if row.get("type") != "scan":
                continue
            day = _utc_day(row.get("t_s")) or file_day
            if not day:
                continue
            _add_v2_day(v2, day, row)
            slot = headers.setdefault(day, {"ids": [], "gap": False})
            rid = _header_id(row)
            if rid is None:
                slot["gap"] = True
                slot["ids"].append(None)
            else:
                slot["ids"].append(rid)
    return ext, v2, headers, ext_ids, unscoped


def _ext_days(path) -> dict:
    ext, _v2, _headers, _ids, _unscoped = _day_bundle(path)
    return {day: ext[day] for day in sorted(ext)}


def _prior_days(day: str):
    if not isinstance(day, str) or len(day) != 8 or not day.isdigit():
        return None
    try:
        start = date(int(day[:4]), int(day[4:6]), int(day[6:8]))
    except ValueError:
        return None
    if start.strftime("%Y%m%d") != day:
        return None
    return [(start - timedelta(days=i)).strftime("%Y%m%d") for i in range(1, 8)]


def _commit_ratio(commits, day):
    if not isinstance(commits, dict):
        return None
    rec = commits.get(day)
    if not isinstance(rec, dict):
        return None
    logged = _count(rec.get("v2"))
    scans = _count(rec.get("scan"))
    if logged is None or scans is None or scans == 0:
        return None
    return logged / scans


def _status_item(status: str, **fields) -> dict:
    item = {"status": status}
    item.update(fields)
    return item


def _verdict(items: dict) -> str:
    statuses = [item["status"] for item in items.values()]
    if "FAIL" in statuses:
        return "FAIL"
    if "UNKNOWN" in statuses:
        return "UNKNOWN"
    return "PASS"


def _ext_match(day, headers, ext_ids, ext_bucket, unscoped) -> dict:
    """Each scan header needs an ext-run row with the same run id.

    A shortfall is FAIL. A header id that cannot be read, or a skipped
    ext-run line, is UNKNOWN. Neither is PASS.
    """
    slot = headers.get(day, {"ids": [], "gap": False}) if isinstance(day, str) else {"ids": [], "gap": False}
    ids = slot["ids"]
    known = ext_ids.get(day, set()) if isinstance(day, str) else set()
    matched = sum(1 for rid in ids if rid is not None and rid in known)
    n_ext = 0 if ext_bucket is None else ext_bucket["scans"]
    skipped = 0 if ext_bucket is None else ext_bucket["skipped_lines"]
    fields = {"headers": len(ids), "ext_rows": n_ext, "matched": matched}
    if unscoped or skipped or slot["gap"]:
        return _status_item("UNKNOWN", **fields)
    if not ids:
        return _status_item("PASS", **fields)
    if matched < len(ids) or n_ext < len(ids):
        return _status_item("FAIL", **fields)
    return _status_item("PASS", **fields)


def _refuse_coverage_root(path: Path) -> None:
    if path.name in _BOOK_NAMES or path.name == "captures.jsonl":
        raise ReplayRefused(f"refused: {path.name} is not a coverage source")
    if "lst-count-data" in path.parts:
        raise ReplayRefused("refused: lst-count-data is not a coverage source")


def _coverage_dirs(path: Path) -> list[Path]:
    """Directories that may hold scan timing. Does not list their children."""
    _refuse_coverage_root(path)
    found = []
    if path.is_file():
        found.append(path.parent)
    else:
        found.append(path)
        if path.name == "v2":
            found.append(path.parent)
        found.append(path / "solana-desk")
    unique = []
    for item in found:
        if item not in unique:
            unique.append(item)
    return unique


def _first_named(dirs: list[Path], name: str):
    for directory in dirs:
        candidate = directory / name
        if "lst-count-data" in candidate.parts or candidate.name in _BOOK_NAMES:
            raise ReplayRefused("refused: path is not a coverage source")
        if candidate.is_file():
            return candidate
    return None


def _hhmm_for_day(run_id, day: str):
    if not isinstance(run_id, str) or len(day) != 8:
        return None
    if len(run_id) != 13 or run_id[8] != "T":
        return None
    if run_id[:8] != day:
        return None
    hhmm = run_id[9:]
    if hhmm not in EXPECTED_SLOT_IDS:
        return None
    return hhmm


def _row_hhmm(row, day: str):
    if not isinstance(row, dict):
        return None
    found = _hhmm_for_day(row.get("run_id"), day)
    if found:
        return found
    text = row.get("scheduled_utc")
    if not isinstance(text, str) or len(text) < 16 or text[4] != "-" or text[7] != "-":
        return None
    compact = text[0:4] + text[5:7] + text[8:10]
    hhmm = text[11:13] + text[14:16]
    if compact == day and hhmm in EXPECTED_SLOT_IDS:
        return hhmm
    return None


# Counting-only. The redispatch workflow does not stop at this number.
RECOVERED_CAP = 2


def slot_coverage(day: str, rows, marked=(), v2_dropped=()) -> dict:
    """Present, missing, re-dispatched, and v2_dropped over the 48 slots.

    `rows` are scan-timing objects. `marked` are run ids listed as
    re-dispatches. `v2_dropped` are slots whose v2 log did not commit.
    A v2_dropped slot is not re-dispatched and is not recovered.
    A mark with no row stays missing. The denominator is 48.
    The recovered cap is a count in this report. It does not change the
    clean-day verdict and the workflow does not enforce it.
    """
    present = set()
    flagged = set()
    dropped = set()
    for row in rows or []:
        hhmm = _row_hhmm(row, day)
        if hhmm is None:
            continue
        present.add(hhmm)
        if isinstance(row, dict) and row.get("redispatch") is True:
            flagged.add(hhmm)
    for item in marked or []:
        hhmm = _hhmm_for_day(item, day)
        if hhmm is not None:
            flagged.add(hhmm)
    for item in v2_dropped or []:
        hhmm = _hhmm_for_day(item, day)
        if hhmm is not None:
            dropped.add(hhmm)
    slots = []
    n_present = n_missing = n_re = n_v2 = 0
    for hhmm in EXPECTED_SLOT_IDS:
        if hhmm in present and hhmm in dropped:
            status = "v2_dropped"
            n_v2 += 1
        elif hhmm in present and hhmm in flagged:
            status = "re-dispatched"
            n_re += 1
        elif hhmm in present:
            status = "present"
            n_present += 1
        else:
            status = "missing"
            n_missing += 1
        slots.append({"id": hhmm, "status": status})
    covered = n_present + n_re
    return {
        "day": day if isinstance(day, str) else None,
        "expected": SLOT_DENOMINATOR,
        "denominator": SLOT_DENOMINATOR,
        "present": n_present,
        "missing": n_missing,
        "redispatched": n_re,
        "v2_dropped": n_v2,
        "recovered": n_re,
        "recovered_cap": RECOVERED_CAP,
        "recovered_cap_counting_only": True,
        "recovered_over_cap": n_re > RECOVERED_CAP,
        "line": (
            f"slots {covered}/{SLOT_DENOMINATOR} covered, "
            f"{n_missing} missing, {n_re} re-dispatched, {n_v2} v2_dropped"
        ),
        "slots": slots,
    }


def _timing_rows(path: Path) -> list:
    text = _read_text(path)
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _state_slot_rows(path: Path, day: str) -> list:
    """Slot ids still stored for this UTC day. A locked file is skipped."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return []
    if _LOCKED_FIELD.search(text):
        return []
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        return []
    if not isinstance(doc, dict):
        return []
    slots = doc.get("slots")
    if not isinstance(slots, list):
        return []
    rows = []
    for item in slots:
        if _hhmm_for_day(item, day):
            rows.append({"run_id": item})
    return rows


def _id_list(path: Path, day: str, key: str) -> list:
    text = _read_text(path)
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        return []
    if not isinstance(doc, dict):
        return []
    raw = doc.get(key)
    if not isinstance(raw, list):
        return []
    return [item for item in raw if _hhmm_for_day(item, day)]


def coverage_for_path(path, day: str) -> dict:
    """Slot coverage from scan timing, state.json slots, and re-dispatch marks.

    Opens only those names. Does not walk the tree and does not open captures.
    """
    root = Path(path)
    dirs = _coverage_dirs(root)
    rows = []
    timing = _first_named(dirs, "scan_timing.jsonl")
    if timing is not None:
        rows.extend(_timing_rows(timing))
    state = _first_named(dirs, "state.json")
    if state is not None:
        rows.extend(_state_slot_rows(state, day))
    marked = []
    dropped = []
    note = _first_named(dirs, "slot_redispatch.json")
    if note is not None:
        marked.extend(_id_list(note, day, "redispatches"))
        dropped.extend(_id_list(note, day, "v2_dropped"))
    return slot_coverage(day, rows, marked, dropped)


def clean_day(path, day, commits=None) -> dict:
    """One UTC day's clean-day verdict. Counts only.

    commits maps YYYYMMDD to {"v2": n, "scan": n} when those commit counts
    exist. Missing comparison data is UNKNOWN and is never reported as PASS.
    """
    prior = _prior_days(day)
    ext, v2, headers, ext_ids, unscoped = _day_bundle(path)
    today_ext = ext.get(day) if isinstance(day, str) else None
    items = {}
    skipped_today = 0 if today_ext is None else today_ext["skipped_lines"]
    if unscoped or skipped_today:
        items["ext_parse"] = _status_item("UNKNOWN", skipped=skipped_today + unscoped)
    else:
        items["ext_parse"] = _status_item("PASS", skipped=0)
    items["ext_match"] = _ext_match(day, headers, ext_ids, today_ext, unscoped)
    if today_ext is None or today_ext["scans"] == 0:
        for key in ("hook_errors", "stopped", "flag_rejected", "no_v2_header"):
            items[key] = _status_item("UNKNOWN")
    else:
        items["hook_errors"] = _status_item(
            "PASS" if today_ext["hook_errors"] == 0 else "FAIL",
            value=today_ext["hook_errors"],
        )
        stopped = sum(today_ext["stops"].values())
        items["stopped"] = _status_item("PASS" if stopped == 0 else "FAIL", value=stopped)
        items["flag_rejected"] = _status_item(
            "PASS" if today_ext["flag_rejected"] == 0 else "FAIL",
            value=today_ext["flag_rejected"],
        )
        items["no_v2_header"] = _status_item(
            "PASS" if today_ext["no_v2_header"] == 0 else "FAIL",
            value=today_ext["no_v2_header"],
        )
    prior_headers = 0
    if prior:
        prior_headers = sum(v2.get(one, _empty_v2_day())["headers"] for one in prior)
    if not prior or prior_headers == 0:
        items["follow_stop"] = _status_item("UNKNOWN")
        items["follow_skipped_budget"] = _status_item("UNKNOWN")
        items["extra_calls_max"] = _status_item("UNKNOWN")
    else:
        stop_max = max(v2.get(one, _empty_v2_day())["follow_stop"] for one in prior)
        skip_max = max(v2.get(one, _empty_v2_day())["follow_skipped_budget"] for one in prior)
        today_v2 = v2.get(day, _empty_v2_day())
        items["follow_stop"] = _status_item(
            "PASS" if today_v2["follow_stop"] <= stop_max + 1 else "FAIL",
            value=today_v2["follow_stop"],
            limit=stop_max + 1,
        )
        items["follow_skipped_budget"] = _status_item(
            "PASS" if today_v2["follow_skipped_budget"] <= skip_max + 1 else "FAIL",
            value=today_v2["follow_skipped_budget"],
            limit=skip_max + 1,
        )
        daily = []
        for one in prior:
            calls = v2.get(one, _empty_v2_day())["extra_calls"]
            if calls:
                daily.append(max(calls))
        today_calls = list(today_v2["extra_calls"])
        today_max = max(today_calls) if today_calls else None
        if not daily or today_max is None:
            items["extra_calls_max"] = _status_item("UNKNOWN")
        else:
            limit = max(daily) + 1
            items["extra_calls_max"] = _status_item(
                "PASS" if today_max <= limit else "FAIL",
                value=today_max,
                limit=limit,
            )
    ratios = []
    ratio_known = prior is not None
    if prior:
        for one in prior:
            ratio = _commit_ratio(commits, one)
            if ratio is None:
                ratio_known = False
                break
            ratios.append(ratio)
    today_ratio = _commit_ratio(commits, day) if prior else None
    if not ratio_known or today_ratio is None or not ratios:
        items["commit_ratio"] = _status_item("UNKNOWN")
    else:
        floor = min(ratios)
        items["commit_ratio"] = _status_item(
            "PASS" if today_ratio >= floor else "FAIL",
            value=today_ratio,
            prior_min=floor,
        )
    return {
        "day": day if isinstance(day, str) else None,
        "verdict": _verdict(items),
        "items": items,
        "ext": today_ext if today_ext is not None else _empty_ext_day(),
        "coverage": coverage_for_path(path, day if isinstance(day, str) else ""),
    }


def _commit_kind(subject: str):
    text = subject.strip()
    if text.startswith("desk scan v2 log"):
        return "v2"
    if text.startswith("desk scan "):
        return "scan"
    return None


def _subject_day(subject: str, committer: str):
    """UTC day from the subject timestamp, else the committer date."""
    for token in subject.replace("T", " ").split():
        if len(token) < 10 or token[4] != "-" or token[7] != "-":
            continue
        compact = token[:4] + token[5:7] + token[8:10]
        if _prior_days(compact) is not None:
            return compact
    if len(committer) >= 10 and committer[4] == "-" and committer[7] == "-":
        compact = committer[:4] + committer[5:7] + committer[8:10]
        if _prior_days(compact) is not None:
            return compact
    return None


def commit_counts(data_root):
    """v2-log commits and v6.5 scan commits per UTC day.

    Subjects that start with "desk scan v2 log" are v2. Subjects that start
    with "desk scan " and are not v2 are the v6.5 scan commits. None when
    git cannot be read. The subjects themselves are not returned.
    """
    try:
        proc = subprocess.run(
            ["git", "-C", str(data_root), "log", "--format=%cI%x09%s"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    counts: dict = {}
    for line in proc.stdout.splitlines():
        if "\t" not in line:
            continue
        when, subject = line.split("\t", 1)
        kind = _commit_kind(subject)
        if kind is None:
            continue
        day = _subject_day(subject, when)
        if day is None:
            continue
        bucket = counts.setdefault(day, {"v2": 0, "scan": 0})
        bucket[kind] += 1
    return counts


def _series_root(data_root: Path) -> Path:
    nested = Path(data_root) / "solana-desk" / "v2"
    if nested.is_dir():
        return nested
    return Path(data_root)


def _cli_day(text):
    if not isinstance(text, str) or len(text) != 10 or text[4] != "-" or text[7] != "-":
        return None
    compact = text[:4] + text[5:7] + text[8:10]
    if _prior_days(compact) is None:
        return None
    return compact


def _clean_day_cli(argv) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.collector_audit clean-day",
        description="One UTC day's clean-day verdict. Read-only.",
    )
    parser.add_argument("--date", required=True, help="UTC day YYYY-MM-DD")
    parser.add_argument("--data-root", default=".", help="desk-data git checkout")
    args = parser.parse_args(argv)
    day = _cli_day(args.date)
    if day is None:
        print("coverage: date must be YYYY-MM-DD", file=sys.stderr)
        return 2
    root = Path(args.data_root)
    try:
        report = clean_day(_series_root(root), day, commits=commit_counts(root))
    except (ReplayRefused, OSError) as exc:
        print(f"coverage: {exc}", file=sys.stderr)
        return 2
    json.dump(report, sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")
    return 0


def _coverage_cli(argv) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.collector_audit coverage",
        description="48 scheduled slots for one UTC day. Read-only.",
    )
    parser.add_argument("--date", required=True, help="UTC day YYYY-MM-DD")
    parser.add_argument("--data-root", default=".", help="desk-data git checkout")
    args = parser.parse_args(argv)
    day = _cli_day(args.date)
    if day is None:
        print("coverage: date must be YYYY-MM-DD", file=sys.stderr)
        return 2
    root = Path(args.data_root)
    try:
        report = coverage_for_path(_series_root(root), day)
    except (ReplayRefused, OSError) as exc:
        print(f"coverage: {exc}", file=sys.stderr)
        return 2
    json.dump(report, sys.stdout, indent=1, sort_keys=True)
    sys.stdout.write("\n")
    return 0


def main(argv=None) -> int:
    args_in = list(sys.argv[1:] if argv is None else argv)
    if args_in and args_in[0] == "clean-day":
        return _clean_day_cli(args_in[1:])
    if args_in and args_in[0] == "coverage":
        return _coverage_cli(args_in[1:])
    parser = argparse.ArgumentParser(description="Read-only collector coverage counts.")
    parser.add_argument("--series", help="manifest and pool-snap file or directory")
    parser.add_argument("--lst-status", help="one status.json; a missing file is MISSING")
    args = parser.parse_args(args_in)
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
