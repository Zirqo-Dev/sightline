"""Read-only paper-book return and drawdown tear sheet.

Stdlib-only. Inspired by the public quantstats metrics, without pandas,
numpy, or quantstats. Reads a fixture or an explicit input path and writes
JSON plus a Markdown summary only when those output paths are given.

Does not open live books, change a desk, or write a workflow. Open tickets
are ignored: trade stats use closed results, and equity is either the
supplied series or a realized reconstruction from closed PnL.

Writer-shaped paper books do not emit start_equity or an equity series.
Pass --start-equity to reconstruct a realized path. trades.csv is the
complete close history; paper.json closed lists cap at 200 rows per book.
Multi-book inputs need --book, or --pool to opt into pooling.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import statistics
import sys
from collections import defaultdict
from datetime import datetime, timezone

SCHEMA = "sightline.tearsheet.v1"
SECONDS_PER_DAY = 86400.0
DAYS_PER_YEAR = 365.25
SECONDS_PER_YEAR = DAYS_PER_YEAR * SECONDS_PER_DAY
MIN_CAGR_SECONDS = SECONDS_PER_DAY
DEFAULT_PERIODS_PER_YEAR = DAYS_PER_YEAR
START_EQUITY_EPS = 1e-9

TIME_KEYS = ("at", "ts", "time", "t", "closed_at", "opened_at")
EQUITY_KEYS = ("equity", "equity_sol", "value", "nav")
PNL_KEYS = ("pnl", "net_pnl", "realized_pnl")
PCT_KEYS = ("pct", "return_pct", "net_pct")
_MD_SPECIAL = re.compile(r"([\\`*_{}\[\]()#+|<>])")


def _finite(value):
    if isinstance(value, bool) or value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number


def _first_number(row, keys):
    if not isinstance(row, dict):
        return None
    for key in keys:
        if key in row:
            number = _finite(row.get(key))
            if number is not None:
                return number
    result = row.get("result")
    if isinstance(result, dict):
        for key in keys:
            if key in result:
                number = _finite(result.get(key))
                if number is not None:
                    return number
    return None


def parse_time(value):
    """Parse an ISO-8601 stamp or a unix epoch into aware UTC datetime."""
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not math.isfinite(float(value)):
            return None
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        epoch = _finite(text)
        if epoch is None:
            return None
        return datetime.fromtimestamp(epoch, tz=timezone.utc)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def isoformat(stamp):
    if stamp is None:
        return None
    return stamp.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _row_time(row, keys=TIME_KEYS):
    if not isinstance(row, dict):
        return None
    for key in keys:
        if key in row:
            stamp = parse_time(row.get(key))
            if stamp is not None:
                return stamp
    return None


def _looks_like_equity_row(row):
    return isinstance(row, dict) and _first_number(row, EQUITY_KEYS) is not None


def _looks_like_trade_row(row):
    if not isinstance(row, dict):
        return False
    if _first_number(row, PNL_KEYS) is not None or _first_number(row, PCT_KEYS) is not None:
        return True
    result = row.get("result")
    return isinstance(result, dict) and (
        _finite(result.get("pnl")) is not None or _finite(result.get("pct")) is not None
    )


def escape_md(value):
    """Escape Markdown syntax in book names, units, and free text."""
    text = "" if value is None else str(value)
    text = text.replace("\r", " ").replace("\n", " ")
    return _MD_SPECIAL.sub(r"\\\1", text)


def normalize_equity_points(rows):
    """Return equity points sorted by time, keeping every row.

    Duplicate timestamps stay in input order. Dropping an earlier row can
    hide a peak and distort max drawdown.
    """
    points = []
    for index, row in enumerate(rows or []):
        if isinstance(row, (int, float)) and not isinstance(row, bool):
            equity = _finite(row)
            stamp = None
        elif isinstance(row, dict):
            equity = _first_number(row, EQUITY_KEYS)
            stamp = _row_time(row, ("at", "ts", "time", "t"))
        else:
            continue
        if equity is None:
            continue
        points.append({"stamp": stamp, "equity": equity, "index": index})
    timed = [p for p in points if p["stamp"] is not None]
    untimed = [p for p in points if p["stamp"] is None]
    timed.sort(key=lambda p: (p["stamp"], p["index"]))
    out = []
    for point in timed + untimed:
        out.append(
            {
                "at": isoformat(point["stamp"]),
                "stamp": point["stamp"],
                "equity": point["equity"],
            }
        )
    return out


def _closed_status(row):
    """Keep unlabeled rows and explicit closed rows. Drop open/stale/cancelled."""
    status = str(row.get("status") or "").strip().lower()
    return status in ("", "closed")


def normalize_trades(rows, book=None):
    """Closed trades with pnl and/or pct. Optional book filter."""
    trades = []
    for index, row in enumerate(rows or []):
        if not isinstance(row, dict):
            continue
        if book is not None and row.get("book") != book:
            continue
        if not _closed_status(row):
            continue
        pnl = _first_number(row, PNL_KEYS)
        pct = _first_number(row, PCT_KEYS)
        if pnl is None and pct is None:
            continue
        stamp = _row_time(row, ("closed_at", "at", "ts", "time", "t"))
        opened = _row_time(row, ("opened_at",))
        trades.append(
            {
                "id": row.get("id") or f"trade-{index + 1}",
                "book": row.get("book"),
                "closed_at": isoformat(stamp),
                "opened_at": isoformat(opened),
                "stamp": stamp,
                "opened_stamp": opened,
                "pnl": pnl,
                "pct": pct,
                "index": index,
            }
        )
    timed = [t for t in trades if t["stamp"] is not None]
    untimed = [t for t in trades if t["stamp"] is None]
    timed.sort(key=lambda t: (t["stamp"], t["index"]))
    return timed + untimed


def _csv_looks_like_fills(rows):
    if not rows:
        return False
    keys = {str(k).strip().lower() for k in rows[0].keys()}
    return "action" in keys and ("mint" in keys or "symbol" in keys)


def lots_from_fills(rows, book=None, ticket_size=None):
    """Closed lots from append-only trades.csv. Partial sells stay one lot.

    Returns (trades, info) where info counts skipped refill rows and lots
    that never reached a full close.
    """
    lots = defaultdict(list)
    built = []
    ticket = _finite(ticket_size)
    skipped_refill = 0
    for index, row in enumerate(rows or []):
        action = str(row.get("action") or "").strip().lower()
        row_book = (row.get("book") or "").strip()
        if action == "refill":
            if book is None or row_book == book:
                skipped_refill += 1
            continue
        if action not in ("buy", "sell"):
            continue
        if book is not None and row_book != book:
            continue
        mint = row.get("mint") or row.get("symbol") or ""
        stamp = parse_time(row.get("time") or row.get("closed_at") or row.get("at"))
        if stamp is None:
            continue
        key = (row_book, mint)
        if action == "buy":
            lots[key].append(
                {
                    "book": row_book or None,
                    "mint": mint,
                    "opened_stamp": stamp,
                    "stamp": None,
                    "pnl": 0.0,
                    "frac": 0.0,
                    "index": index,
                }
            )
            continue
        if not lots[key]:
            continue
        lot = lots[key][0]
        pnl = _finite(row.get("pnl"))
        frac = _finite(row.get("frac"))
        if pnl is None:
            pnl = 0.0
        if frac is None:
            frac = 0.0
        lot["pnl"] += pnl
        lot["frac"] += frac
        lot["stamp"] = stamp
        if lot["frac"] >= 1 - 1e-4:
            closed = lots[key].pop(0)
            pct = None
            if ticket not in (None, 0):
                pct = closed["pnl"] / ticket * 100.0
            built.append(
                {
                    "id": f"{closed['book'] or 'book'}-{closed['mint']}-{closed['index']}",
                    "book": closed["book"],
                    "closed_at": isoformat(closed["stamp"]),
                    "opened_at": isoformat(closed["opened_stamp"]),
                    "stamp": closed["stamp"],
                    "opened_stamp": closed["opened_stamp"],
                    "pnl": closed["pnl"],
                    "pct": pct,
                    "index": closed["index"],
                }
            )
    built.sort(key=lambda t: (t["stamp"] or datetime.min.replace(tzinfo=timezone.utc), t["index"]))
    open_partial = 0
    open_lots = 0
    for pending in lots.values():
        for lot in pending:
            open_lots += 1
            if lot.get("frac", 0) > 0:
                open_partial += 1
    info = {
        "skipped_refill": skipped_refill,
        "open_lots": open_lots,
        "open_partial_lots": open_partial,
    }
    return built, info


def reconstruct_equity(start_equity, trades, start_at=None):
    """Realized equity path: start, then start + cumulative closed PnL."""
    start = _finite(start_equity)
    if start is None:
        return []
    usable = [t for t in trades if t.get("pnl") is not None]
    if not usable and start_at is None:
        return [{"at": None, "stamp": None, "equity": start}]
    first_stamp = start_at
    if first_stamp is None and usable:
        opened = [t.get("opened_stamp") for t in usable if t.get("opened_stamp")]
        first_stamp = min(opened) if opened else usable[0].get("stamp")
    points = [{"at": isoformat(first_stamp), "stamp": first_stamp, "equity": start}]
    equity = start
    for trade in usable:
        equity += trade["pnl"]
        stamp = trade.get("stamp") or first_stamp
        points.append({"at": isoformat(stamp), "stamp": stamp, "equity": equity})
    return points


def _read_json(path):
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _read_jsonl(path):
    rows = []
    with open(path, encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            text = line.strip()
            if not text:
                continue
            try:
                rows.append(json.loads(text))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{line_no}: invalid JSONL ({exc})") from exc
    return rows


def _read_csv(path):
    with open(path, newline="", encoding="utf-8") as handle:
        return list(csv.DictReader(handle))


def load_equity_file(path):
    if path.endswith(".jsonl"):
        return normalize_equity_points(_read_jsonl(path))
    data = _read_json(path)
    if isinstance(data, list):
        return normalize_equity_points(data)
    if isinstance(data, dict):
        if isinstance(data.get("equity"), list):
            return normalize_equity_points(data["equity"])
        if isinstance(data.get("points"), list):
            return normalize_equity_points(data["points"])
    raise ValueError(f"{path}: expected an equity list, JSON object, or JSONL")


def _select_closed_trades(trades_rows, closed_rows, book=None):
    """Prefer closed trades. Fall through when trades[] yields no closed rows."""
    if isinstance(trades_rows, list) and trades_rows:
        trades = normalize_trades(trades_rows, book=book)
        if trades:
            return trades
        if isinstance(closed_rows, list) and closed_rows:
            return normalize_trades(closed_rows, book=book)
        return []
    if isinstance(closed_rows, list):
        return normalize_trades(closed_rows, book=book)
    if isinstance(trades_rows, list):
        return []
    return []


def load_trades_file(path, book=None, ticket_size=None):
    trades, _info = load_trades_file_with_info(path, book=book, ticket_size=ticket_size)
    return trades


def load_trades_file_with_info(path, book=None, ticket_size=None):
    info = {"skipped_refill": 0, "open_lots": 0, "open_partial_lots": 0}
    if path.endswith(".csv"):
        rows = _read_csv(path)
        if _csv_looks_like_fills(rows):
            return lots_from_fills(rows, book=book, ticket_size=ticket_size)
        return normalize_trades(rows, book=book), info
    if path.endswith(".jsonl"):
        return normalize_trades(_read_jsonl(path), book=book), info
    data = _read_json(path)
    if isinstance(data, list):
        return normalize_trades(data, book=book), info
    if isinstance(data, dict):
        _reject_unrecognized_books_wrapper(data, path)
        return _select_closed_trades(data.get("trades"), data.get("closed"), book=book), info
    raise ValueError(f"{path}: expected a trade list, paper book, CSV, or JSONL")


def _trades_from_book(data, book=None):
    return _select_closed_trades(data.get("trades"), data.get("closed"), book=book)


def _reject_unrecognized_books_wrapper(data, path):
    if not isinstance(data.get("books"), dict):
        return
    usable = False
    if isinstance(data.get("closed"), list) or isinstance(data.get("trades"), list):
        usable = True
    if isinstance(data.get("equity"), list) or isinstance(data.get("open"), list):
        usable = True
    if data.get("schema_version") is not None:
        usable = True
    if not usable:
        raise ValueError(f"{path}: unrecognized books wrapper")


def source_basename(path):
    if not path:
        return None
    return os.path.basename(path)


def _start_at_for(data, trades):
    start_at = parse_time(data.get("start_at")) if isinstance(data, dict) else None
    if start_at is not None:
        return start_at
    opened = [t.get("opened_stamp") for t in trades if t.get("opened_stamp")]
    closed = [t.get("stamp") for t in trades if t.get("stamp")]
    candidates = opened or closed
    if candidates:
        return min(candidates)
    if isinstance(data, dict):
        return parse_time(data.get("generated_at"))
    return None


def distinct_books(trades):
    names = []
    seen = set()
    for trade in trades or []:
        name = trade.get("book")
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def load_payload(path, book=None):
    """Load a combined fixture, paper book, equity file, trades.csv, or JSONL."""
    if path.endswith(".csv"):
        trades, csv_info = load_trades_file_with_info(path, book=book)
        return {
            "book": book,
            "unit": None,
            "start_equity": None,
            "equity": [],
            "trades": trades,
            "source": source_basename(path),
            "reconstructed_equity": False,
            "ticket_size": None,
            "spacing": "trade",
            "csv_skipped_refill": csv_info.get("skipped_refill", 0),
            "csv_open_lots": csv_info.get("open_lots", 0),
            "csv_open_partial_lots": csv_info.get("open_partial_lots", 0),
        }

    if path.endswith(".jsonl"):
        rows = _read_jsonl(path)
        if rows and _looks_like_equity_row(rows[0]) and not _looks_like_trade_row(rows[0]):
            return {
                "book": None,
                "unit": None,
                "start_equity": None,
                "equity": normalize_equity_points(rows),
                "trades": [],
                "source": source_basename(path),
                "reconstructed_equity": False,
                "ticket_size": None,
                "spacing": "mark",
                "supplied_equity": True,
            }
        return {
            "book": book,
            "unit": None,
            "start_equity": None,
            "equity": [],
            "trades": normalize_trades(rows, book=book),
            "source": source_basename(path),
            "reconstructed_equity": False,
            "ticket_size": None,
            "spacing": "trade",
        }

    data = _read_json(path)
    if isinstance(data, list):
        if data and _looks_like_equity_row(data[0]) and not _looks_like_trade_row(data[0]):
            return {
                "book": None,
                "unit": None,
                "start_equity": None,
                "equity": normalize_equity_points(data),
                "trades": [],
                "source": source_basename(path),
                "reconstructed_equity": False,
                "ticket_size": None,
                "spacing": "mark",
            }
        return {
            "book": book,
            "unit": None,
            "start_equity": None,
            "equity": [],
            "trades": normalize_trades(data, book=book),
            "source": source_basename(path),
            "reconstructed_equity": False,
            "ticket_size": None,
            "spacing": "trade",
        }
    if not isinstance(data, dict):
        raise ValueError(f"{path}: expected a JSON object or list")
    _reject_unrecognized_books_wrapper(data, path)

    trades = _trades_from_book(data, book=book)
    equity_rows = data.get("equity")
    equity = normalize_equity_points(equity_rows) if isinstance(equity_rows, list) else []
    start_equity = _finite(data.get("start_equity"))
    ticket_size = _finite(data.get("ticket_size"))
    reconstructed = False
    spacing = "mark" if equity else "trade"
    if not equity and start_equity is not None and trades:
        equity = reconstruct_equity(
            start_equity, trades, start_at=_start_at_for(data, trades)
        )
        reconstructed = True
        spacing = "trade"
    elif equity and start_equity is None:
        start_equity = equity[0]["equity"]

    label = book if book else data.get("book")
    return {
        "book": label,
        "unit": data.get("unit"),
        "start_equity": start_equity,
        "equity": equity,
        "trades": trades,
        "source": source_basename(path),
        "reconstructed_equity": reconstructed,
        "desk": data.get("desk"),
        "ticket_size": ticket_size,
        "spacing": spacing,
        "generated_at": data.get("generated_at"),
        "start_at": data.get("start_at"),
        "books_wrapper": data.get("books") if isinstance(data.get("books"), dict) else None,
        "supplied_equity": bool(equity) and not reconstructed,
    }


def apply_start_equity(payload, start_equity=None):
    """Reconcile CLI/JSON start equity and reconstruct when no series exists."""
    json_start = _finite(payload.get("start_equity"))
    cli_start = _finite(start_equity)
    if (
        cli_start is not None
        and json_start is not None
        and abs(cli_start - json_start) > START_EQUITY_EPS
    ):
        raise ValueError("start_equity mismatch between input and --start-equity")
    start = cli_start if cli_start is not None else json_start
    if payload.get("pool") and start is not None:
        n_books = len(payload.get("pooled_books") or [])
        if n_books < 1:
            n_books = 1
        payload["per_book_start_equity"] = start
        payload["start_equity_scope"] = "per-book"
        start = start * n_books
        payload["pooled_start_equity"] = start
    elif start is not None:
        payload["start_equity_scope"] = "single-book"
    points = list(payload.get("equity") or [])
    if points and start is not None:
        first = points[0]["equity"]
        if abs(first - start) > START_EQUITY_EPS:
            raise ValueError("start_equity does not match the first equity mark")
    if points and start is None:
        start = points[0]["equity"]
    payload["start_equity"] = start
    trades = payload.get("trades") or []
    if not points and start is not None and trades:
        start_at = parse_time(payload.get("start_at"))
        if start_at is None:
            opened = [t.get("opened_stamp") for t in trades if t.get("opened_stamp")]
            closed = [t.get("stamp") for t in trades if t.get("stamp")]
            candidates = opened or closed
            start_at = min(candidates) if candidates else parse_time(payload.get("generated_at"))
        payload["equity"] = reconstruct_equity(start, trades, start_at=start_at)
        payload["reconstructed_equity"] = True
        payload["spacing"] = "trade"
    return payload


def _wrapper_book_names(payload):
    wrapper = payload.get("books_wrapper")
    if isinstance(wrapper, dict):
        return [name for name in wrapper.keys() if name]
    label = payload.get("book")
    if isinstance(label, str) and "," in label:
        return [part.strip() for part in label.split(",") if part.strip()]
    return []


def resolve_book_scope(payload, book=None, pool=False):
    """Require --book or --pool when more than one book is present."""
    if book and pool:
        raise ValueError("pass --book or --pool, not both")
    names = distinct_books(payload.get("trades") or [])
    wrapper_names = _wrapper_book_names(payload)
    source_label = payload.get("book")
    multi_label = isinstance(source_label, str) and "," in source_label
    multi = len(names) > 1 or multi_label or len(wrapper_names) > 1
    supplied_equity = bool(payload.get("supplied_equity")) and not payload.get(
        "reconstructed_equity"
    )
    if book:
        payload["trades"] = [
            trade
            for trade in (payload.get("trades") or [])
            if trade.get("book") == book
        ]
        payload["book"] = book
        if supplied_equity and multi:
            payload["ignored_combined_equity"] = True
            payload["equity"] = []
            payload["reconstructed_equity"] = False
            payload["supplied_equity"] = False
            payload["start_equity"] = None
        elif payload.get("reconstructed_equity") or not payload.get("equity"):
            payload["equity"] = []
            payload["reconstructed_equity"] = False
        return payload
    if pool:
        pooled = names or wrapper_names
        payload["book"] = "pooled"
        payload["pooled_books"] = pooled
        payload["pool"] = True
        return payload
    if multi:
        raise ValueError("multiple books present; pass --book or --pool")
    if names and not payload.get("book"):
        payload["book"] = names[0]
    return payload


def periodic_returns(points):
    """Simple returns between consecutive equity marks.

    A zero or negative base is invalid: the ratio would invert signs.
    """
    returns = []
    skipped = 0
    invalid = 0
    for prev, cur in zip(points, points[1:]):
        base = prev["equity"]
        if base is None or base <= 0:
            invalid += 1
            continue
        if cur["equity"] is None:
            skipped += 1
            continue
        returns.append(cur["equity"] / base - 1.0)
    return returns, skipped, invalid


def infer_periods_per_year(points):
    stamps = [p["stamp"] for p in points if p.get("stamp") is not None]
    if len(stamps) < 2:
        return DEFAULT_PERIODS_PER_YEAR, "default_calendar_year"
    deltas = []
    for prev, cur in zip(stamps, stamps[1:]):
        delta = (cur - prev).total_seconds()
        if delta > 0:
            deltas.append(delta)
    if not deltas:
        return DEFAULT_PERIODS_PER_YEAR, "default_calendar_year"
    median = statistics.median(deltas)
    return SECONDS_PER_YEAR / median, "median_mark_interval"


def _window(points, trades):
    stamps = [p["stamp"] for p in points if p.get("stamp") is not None]
    stamps.extend(t["stamp"] for t in trades if t.get("stamp") is not None)
    if not stamps:
        return {
            "start": None,
            "end": None,
            "seconds": None,
            "days": None,
        }
    start = min(stamps)
    end = max(stamps)
    seconds = (end - start).total_seconds()
    return {
        "start": isoformat(start),
        "end": isoformat(end),
        "seconds": seconds,
        "days": seconds / SECONDS_PER_DAY,
    }


def _cagr(start_equity, end_equity, seconds):
    if start_equity is None or end_equity is None:
        return None, False, "missing start or end equity"
    if start_equity <= 0:
        return None, False, "start equity must be positive"
    if end_equity < 0:
        return None, False, "end equity is negative"
    if seconds is None:
        return None, False, "window timestamps missing"
    if seconds < MIN_CAGR_SECONDS:
        return None, False, "window shorter than 1 day"
    years = seconds / SECONDS_PER_YEAR
    if years <= 0:
        return None, False, "window shorter than 1 day"
    wealth = end_equity / start_equity
    if wealth == 0:
        return -1.0, True, None
    try:
        value = wealth ** (1.0 / years) - 1.0
    except (OverflowError, ValueError):
        return None, False, "annualized return overflow"
    if not math.isfinite(value):
        return None, False, "annualized return overflow"
    return value, True, None


def _calmar(cagr, max_drawdown):
    if cagr is None or max_drawdown is None:
        return None, "CAGR or max drawdown unavailable"
    if max_drawdown == 0:
        return None, "max drawdown is zero"
    if max_drawdown > 0:
        return None, "max drawdown sign invalid"
    ratio = cagr / abs(max_drawdown)
    if not math.isfinite(ratio):
        return None, "calmar overflow"
    return ratio, None


def equity_path_invalid(points, start_equity=None):
    if start_equity is not None and start_equity < 0:
        return "start equity is negative"
    for point in points or []:
        if point.get("equity") is not None and point["equity"] < 0:
            return "equity path contains a negative mark"
    return None


def drawdown_stats(points):
    """Peak-to-trough drawdown on the equity path."""
    empty = {
        "max_drawdown": None,
        "max_drawdown_start": None,
        "max_drawdown_trough": None,
        "max_drawdown_recovery": None,
        "max_drawdown_recovered": None,
        "max_drawdown_duration_seconds": None,
        "max_drawdown_duration_periods": None,
        "longest_drawdown_duration_seconds": None,
        "longest_drawdown_duration_periods": None,
        "current_drawdown": None,
        "current_drawdown_duration_seconds": None,
        "episodes": [],
    }
    if not points:
        return empty

    peak = points[0]["equity"]
    peak_stamp = points[0].get("stamp")
    peak_index = 0
    series = []
    for index, point in enumerate(points):
        equity = point["equity"]
        if equity >= peak:
            peak = equity
            peak_stamp = point.get("stamp")
            peak_index = index
        if peak > 0:
            dd = equity / peak - 1.0
        elif peak == 0 and equity == 0:
            dd = 0.0
        else:
            dd = None
        series.append(
            {
                "index": index,
                "stamp": point.get("stamp"),
                "at": point.get("at"),
                "equity": equity,
                "peak": peak,
                "peak_stamp": peak_stamp,
                "peak_index": peak_index,
                "drawdown": dd,
            }
        )

    episodes = []
    current = None
    for row in series:
        underwater = row["drawdown"] is not None and row["drawdown"] < 0
        if underwater:
            if current is None:
                current = {
                    "start": row["peak_stamp"],
                    "start_at": isoformat(row["peak_stamp"]),
                    "start_index": row["peak_index"],
                    "trough": row["stamp"],
                    "trough_at": row["at"],
                    "trough_index": row["index"],
                    "trough_equity": row["equity"],
                    "drawdown": row["drawdown"],
                    "end": None,
                    "end_at": None,
                    "end_index": None,
                    "recovered": False,
                }
            elif row["drawdown"] < current["drawdown"]:
                current["drawdown"] = row["drawdown"]
                current["trough"] = row["stamp"]
                current["trough_at"] = row["at"]
                current["trough_index"] = row["index"]
                current["trough_equity"] = row["equity"]
        elif current is not None:
            current["end"] = row["stamp"]
            current["end_at"] = row["at"]
            current["end_index"] = row["index"]
            current["recovered"] = True
            episodes.append(current)
            current = None
    if current is not None:
        last = series[-1]
        current["end"] = last["stamp"]
        current["end_at"] = last["at"]
        current["end_index"] = last["index"]
        current["recovered"] = False
        episodes.append(current)

    def _duration_seconds(episode):
        start = episode["start"]
        end = episode["end"]
        if start is None or end is None:
            return None
        return (end - start).total_seconds()

    def _duration_periods(episode):
        if episode["start_index"] is None or episode["end_index"] is None:
            return None
        return episode["end_index"] - episode["start_index"]

    public_episodes = []
    for episode in episodes:
        public_episodes.append(
            {
                "start": episode["start_at"],
                "trough": episode["trough_at"],
                "end": episode["end_at"],
                "recovered": episode["recovered"],
                "drawdown": episode["drawdown"],
                "duration_seconds": _duration_seconds(episode),
                "duration_periods": _duration_periods(episode),
            }
        )

    max_dd = 0.0
    max_episode = None
    numbered = [row["drawdown"] for row in series if row["drawdown"] is not None]
    if numbered:
        max_dd = min(numbered)
    for episode in episodes:
        if max_episode is None or episode["drawdown"] < max_episode["drawdown"]:
            max_episode = episode

    longest_seconds = None
    longest_periods = None
    for episode in public_episodes:
        seconds = episode["duration_seconds"]
        periods = episode["duration_periods"]
        if seconds is not None and (longest_seconds is None or seconds > longest_seconds):
            longest_seconds = seconds
        if periods is not None and (longest_periods is None or periods > longest_periods):
            longest_periods = periods

    last = series[-1]
    current_dd = last["drawdown"] if last["drawdown"] is not None else 0.0
    current_duration = None
    if current_dd < 0 and last["peak_stamp"] is not None and last["stamp"] is not None:
        current_duration = (last["stamp"] - last["peak_stamp"]).total_seconds()

    max_duration_seconds = _duration_seconds(max_episode) if max_episode else 0.0
    max_duration_periods = _duration_periods(max_episode) if max_episode else 0
    if max_episode is None:
        max_duration_seconds = 0.0
        max_duration_periods = 0
        longest_seconds = 0.0
        longest_periods = 0

    return {
        "max_drawdown": max_dd if numbered else None,
        "max_drawdown_start": None if max_episode is None else max_episode["start_at"],
        "max_drawdown_trough": None if max_episode is None else max_episode["trough_at"],
        "max_drawdown_recovery": None
        if max_episode is None or not max_episode["recovered"]
        else max_episode["end_at"],
        "max_drawdown_recovered": None if max_episode is None else max_episode["recovered"],
        "max_drawdown_duration_seconds": max_duration_seconds,
        "max_drawdown_duration_periods": max_duration_periods,
        "longest_drawdown_duration_seconds": longest_seconds
        if longest_seconds is not None
        else (0.0 if not public_episodes else None),
        "longest_drawdown_duration_periods": longest_periods
        if longest_periods is not None
        else (0 if not public_episodes else None),
        "current_drawdown": current_dd,
        "current_drawdown_duration_seconds": current_duration if current_dd < 0 else 0.0,
        "episodes": public_episodes,
    }


def _sharpe(returns, periods_per_year, rf):
    if len(returns) < 2:
        return None, "need at least 2 periodic returns"
    excess = list(returns)
    if rf:
        if not periods_per_year:
            return None, "periods_per_year required when rf is non-zero"
        excess = [r - (rf / periods_per_year) for r in returns]
    sigma = statistics.stdev(excess)
    if sigma == 0:
        return None, "periodic return volatility is zero"
    ratio = statistics.fmean(excess) / sigma
    if periods_per_year:
        ratio *= math.sqrt(periods_per_year)
    if not math.isfinite(ratio):
        return None, "sharpe overflow"
    return ratio, None


def _sortino(returns, periods_per_year, rf):
    if len(returns) < 2:
        return None, "need at least 2 periodic returns"
    excess = list(returns)
    if rf:
        if not periods_per_year:
            return None, "periods_per_year required when rf is non-zero"
        excess = [r - (rf / periods_per_year) for r in returns]
    downside = math.sqrt(sum(r * r for r in excess if r < 0) / len(excess))
    if downside == 0:
        return None, "downside deviation is zero"
    ratio = statistics.fmean(excess) / downside
    if periods_per_year:
        ratio *= math.sqrt(periods_per_year)
    if not math.isfinite(ratio):
        return None, "sortino overflow"
    return ratio, None


def _streaks(pnls):
    max_win = 0
    max_loss = 0
    win = 0
    loss = 0
    for pnl in pnls:
        if pnl > 0:
            win += 1
            loss = 0
        elif pnl < 0:
            loss += 1
            win = 0
        else:
            win = 0
            loss = 0
        max_win = max(max_win, win)
        max_loss = max(max_loss, loss)
    return max_win, max_loss


def trade_stats(trades):
    pnls = [t["pnl"] for t in trades if t.get("pnl") is not None]
    pcts = [t["pct"] for t in trades if t.get("pct") is not None]
    count = len(trades)
    empty = {
        "count": count,
        "with_pnl": len(pnls),
        "wins": 0,
        "losses": 0,
        "breakeven": 0,
        "win_rate": None,
        "profit_factor": None,
        "profit_factor_unbounded": False,
        "average_win": None,
        "average_loss": None,
        "gross_profit": 0.0,
        "gross_loss": 0.0,
        "net_pnl": 0.0 if pnls else None,
        "expectancy": None,
        "max_win_streak": 0,
        "max_loss_streak": 0,
        "average_win_pct": None,
        "average_loss_pct": None,
    }
    if count == 0:
        empty["net_pnl"] = None
        return empty
    if not pnls:
        win_pcts = [p for p in pcts if p > 0]
        loss_pcts = [p for p in pcts if p < 0]
        empty.update(
            {
                "wins": len(win_pcts),
                "losses": len(loss_pcts),
                "breakeven": len([p for p in pcts if p == 0]),
                "win_rate": (len(win_pcts) / len(pcts)) if pcts else None,
                "average_win_pct": statistics.fmean(win_pcts) if win_pcts else None,
                "average_loss_pct": statistics.fmean(loss_pcts) if loss_pcts else None,
            }
        )
        return empty

    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    flats = [p for p in pnls if p == 0]
    gross_profit = sum(wins)
    gross_loss = abs(sum(losses))
    unbounded = gross_loss == 0 and gross_profit > 0
    if gross_loss == 0:
        profit_factor = None if unbounded or gross_profit == 0 else 0.0
        if gross_profit == 0:
            profit_factor = None
    else:
        profit_factor = gross_profit / gross_loss
    max_win, max_loss = _streaks(pnls)
    win_pcts = [p for p in pcts if p > 0]
    loss_pcts = [p for p in pcts if p < 0]
    return {
        "count": count,
        "with_pnl": len(pnls),
        "wins": len(wins),
        "losses": len(losses),
        "breakeven": len(flats),
        "win_rate": len(wins) / len(pnls),
        "profit_factor": profit_factor,
        "profit_factor_unbounded": unbounded,
        "average_win": statistics.fmean(wins) if wins else None,
        "average_loss": statistics.fmean(losses) if losses else None,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "net_pnl": sum(pnls),
        "expectancy": statistics.fmean(pnls),
        "max_win_streak": max_win,
        "max_loss_streak": max_loss,
        "average_win_pct": statistics.fmean(win_pcts) if win_pcts else None,
        "average_loss_pct": statistics.fmean(loss_pcts) if loss_pcts else None,
    }


def _spacing_label(spacing):
    if spacing == "trade":
        return "trade-spaced"
    return "mark-spaced"


def build_tearsheet(payload, periods_per_year=None, rf=0.0):
    """Compute the structured tear sheet from a loaded payload."""
    notes = []
    points = list(payload.get("equity") or [])
    trades = list(payload.get("trades") or [])
    start_equity = _finite(payload.get("start_equity"))
    if start_equity is None and points:
        start_equity = points[0]["equity"]
    if (
        points
        and start_equity is not None
        and abs(points[0]["equity"] - start_equity) > START_EQUITY_EPS
    ):
        raise ValueError("start_equity does not match the first equity mark")
    end_equity = points[-1]["equity"] if points else None
    spacing = payload.get("spacing") or ("trade" if payload.get("reconstructed_equity") else "mark")
    spacing_label = _spacing_label(spacing)

    if payload.get("reconstructed_equity"):
        notes.append(
            "Equity reconstructed from closed-trade PnL. Open marks are excluded."
        )
    if payload.get("pooled_books"):
        names = ", ".join(payload.get("pooled_books") or [])
        per_book = payload.get("per_book_start_equity")
        pooled_start = payload.get("pooled_start_equity") or start_equity
        notes.append(
            "Pooled books: "
            + names
            + ". --start-equity is per-book"
            + (
                f" ({per_book}); pooled total start equity {pooled_start}."
                if per_book is not None
                else "."
            )
        )
    if payload.get("ignored_combined_equity"):
        notes.append(
            "Ignored the combined equity series for --book and reconstructed from that book's closed trades."
        )
    skipped_refill = int(payload.get("csv_skipped_refill") or 0)
    if skipped_refill:
        notes.append(f"Skipped {skipped_refill} cash refill row(s) in trades.csv.")
    open_partial = int(payload.get("csv_open_partial_lots") or 0)
    open_lots = int(payload.get("csv_open_lots") or 0)
    if open_partial:
        notes.append(
            f"{open_partial} trades.csv lot(s) have partial sells and never reached a full close."
        )
    elif open_lots:
        notes.append(f"{open_lots} trades.csv lot(s) are still open and were excluded.")
    if not points:
        notes.append("No equity series. Return, drawdown, Sharpe, and Sortino are unavailable.")
        if start_equity is None and trades:
            notes.append("Pass --start-equity to reconstruct a realized path from closed PnL.")
    if not trades:
        notes.append("No closed trades. Trade count is 0.")

    invalid_reason = equity_path_invalid(points, start_equity)
    window = _window(points, trades)
    returns, skipped, invalid_bases = periodic_returns(points)
    if skipped:
        notes.append(f"Skipped {skipped} periodic return(s) with a missing equity mark.")
    if invalid_bases:
        notes.append(
            f"Skipped {invalid_bases} periodic return(s) with a non-positive equity base."
        )

    inferred_periods, periods_source = infer_periods_per_year(points)
    if periods_per_year is None:
        periods_used = inferred_periods
    else:
        periods_used = float(periods_per_year)
        periods_source = "cli"

    total = None
    cagr = None
    cagr_ok = False
    cagr_reason = None
    dd = drawdown_stats([])
    sharpe = None
    sortino = None
    sharpe_reason = None
    sortino_reason = None
    calmar = None
    calmar_reason = None

    if invalid_reason:
        notes.append(f"Return metrics invalid: {invalid_reason}.")
        cagr_reason = invalid_reason
        sharpe_reason = invalid_reason
        sortino_reason = invalid_reason
        calmar_reason = invalid_reason
        returns = []
    else:
        if start_equity not in (None, 0) and end_equity is not None and start_equity > 0:
            if end_equity < 0:
                notes.append("End equity is negative. Total return is invalid.")
            else:
                total = end_equity / start_equity - 1.0
        elif start_equity == 0:
            notes.append("Start equity is zero. Total return is unavailable.")
        elif start_equity is not None and start_equity < 0:
            notes.append("Start equity is negative. Total return is invalid.")

        cagr, cagr_ok, cagr_reason = _cagr(start_equity, end_equity, window["seconds"])
        if not cagr_ok and points:
            notes.append(f"CAGR unavailable: {cagr_reason}.")

        dd = drawdown_stats(points)

        sharpe, sharpe_reason = _sharpe(returns, periods_used, rf or 0.0)
        sortino, sortino_reason = _sortino(returns, periods_used, rf or 0.0)
        if sharpe is None and returns:
            notes.append(f"Sharpe unavailable: {sharpe_reason}.")
        elif sharpe is None and points:
            notes.append("Sharpe unavailable: need at least 2 periodic returns.")
        if sortino is None and returns:
            notes.append(f"Sortino unavailable: {sortino_reason}.")
        elif sortino is None and points:
            notes.append("Sortino unavailable: need at least 2 periodic returns.")

        calmar, calmar_reason = _calmar(cagr if cagr_ok else None, dd.get("max_drawdown"))
        if calmar is None and points:
            notes.append(f"Calmar unavailable: {calmar_reason}.")

    trades_out = trade_stats(trades)
    if trades_out["profit_factor_unbounded"]:
        notes.append("Profit factor is unbounded: winning trades and no losing trades.")

    result = {
        "schema": SCHEMA,
        "book": payload.get("book"),
        "desk": payload.get("desk"),
        "unit": payload.get("unit"),
        "source": source_basename(payload.get("source")),
        "read_only": True,
        "start_equity_scope": payload.get("start_equity_scope"),
        "per_book_start_equity": payload.get("per_book_start_equity"),
        "pooled_start_equity": payload.get("pooled_start_equity"),
        "pooled_books": payload.get("pooled_books"),
        "csv_skipped_refill": int(payload.get("csv_skipped_refill") or 0),
        "csv_open_lots": int(payload.get("csv_open_lots") or 0),
        "csv_open_partial_lots": int(payload.get("csv_open_partial_lots") or 0),
        "window": window,
        "equity": {
            "points": len(points),
            "start": start_equity,
            "end": end_equity,
            "reconstructed": bool(payload.get("reconstructed_equity")),
            "invalid": bool(invalid_reason),
            "invalid_reason": invalid_reason,
        },
        "returns": {
            "total": total,
            "cumulative": total,
            "cagr": cagr,
            "annualized": cagr,
            "cagr_available": cagr_ok,
            "cagr_reason": cagr_reason,
            "periodic_count": len(returns),
        },
        "drawdown": dd,
        "risk": {
            "sharpe": sharpe,
            "sortino": sortino,
            "calmar": calmar,
            "sharpe_reason": sharpe_reason,
            "sortino_reason": sortino_reason,
            "calmar_reason": calmar_reason,
            "spacing": spacing,
            "spacing_label": spacing_label,
            "sharpe_label": f"{spacing_label} Sharpe",
            "sortino_label": f"{spacing_label} Sortino",
            "periods_per_year": periods_used,
            "periods_source": periods_source,
            "risk_free_rate": rf or 0.0,
            "periodic_return_count": len(returns),
        },
        "trades": trades_out,
        "notes": notes,
    }
    return result


def _fmt_pct(value):
    if value is None:
        return "n/a"
    return f"{value * 100:.2f}%"


def _fmt_num(value, digits=4):
    if value is None:
        return "n/a"
    if isinstance(value, bool):
        return "yes" if value else "no"
    return f"{value:.{digits}f}"


def _fmt_seconds(value):
    if value is None:
        return "n/a"
    seconds = float(value)
    days = seconds / SECONDS_PER_DAY
    if abs(days) >= 1:
        return f"{days:.2f} days"
    hours = seconds / 3600.0
    if abs(hours) >= 1:
        return f"{hours:.2f} hours"
    return f"{seconds:.0f} seconds"


def render_markdown(result):
    """Clean Markdown summary of a tear-sheet result."""
    book = escape_md(result.get("book") or "unnamed book")
    unit = escape_md(result.get("unit") or "units")
    window = result.get("window") or {}
    equity = result.get("equity") or {}
    returns = result.get("returns") or {}
    drawdown = result.get("drawdown") or {}
    risk = result.get("risk") or {}
    trades = result.get("trades") or {}
    spacing_label = escape_md(risk.get("spacing_label") or "mark-spaced")
    lines = [
        f"# Tear sheet: {book}",
        "",
        "Paper-book research only. Read-only. Not advice.",
        "",
        f"- Window: {escape_md(window.get('start') or 'n/a')} to {escape_md(window.get('end') or 'n/a')}",
        f"- Window length: {_fmt_num(window.get('days'), 2)} days",
        f"- Equity points: {equity.get('points', 0)}",
        f"- Start equity: {_fmt_num(equity.get('start'))} {unit}",
        f"- Start equity scope: {escape_md(result.get('start_equity_scope') or 'n/a')}",
        f"- End equity: {_fmt_num(equity.get('end'))} {unit}",
        f"- Closed trades: {trades.get('count', 0)}",
        "",
        "## Returns",
        "",
        f"- Total return: {_fmt_pct(returns.get('total'))}",
        f"- Cumulative return: {_fmt_pct(returns.get('cumulative'))}",
        f"- CAGR: {_fmt_pct(returns.get('cagr'))}",
        f"- Calmar: {_fmt_num(risk.get('calmar'))}",
        "",
        "## Drawdown",
        "",
        f"- Max drawdown: {_fmt_pct(drawdown.get('max_drawdown'))}",
        f"- Max drawdown duration: {_fmt_seconds(drawdown.get('max_drawdown_duration_seconds'))}",
        f"- Longest drawdown duration: {_fmt_seconds(drawdown.get('longest_drawdown_duration_seconds'))}",
        f"- Current drawdown: {_fmt_pct(drawdown.get('current_drawdown'))}",
        f"- Recovered from max drawdown: {_fmt_num(drawdown.get('max_drawdown_recovered'))}",
        "",
        "## Risk",
        "",
        f"- Sharpe ({spacing_label}): {_fmt_num(risk.get('sharpe'))}",
        f"- Sortino ({spacing_label}): {_fmt_num(risk.get('sortino'))}",
        f"- Spacing: {spacing_label}, not time-spaced daily bars",
        f"- Periods per year: {_fmt_num(risk.get('periods_per_year'), 2)}",
        f"- Periodic returns: {risk.get('periodic_return_count', 0)}",
        "",
        "## Trades",
        "",
        f"- Trade count: {trades.get('count', 0)}",
        f"- Win rate: {_fmt_pct(trades.get('win_rate'))}",
        f"- Profit factor: {'unbounded' if trades.get('profit_factor_unbounded') else _fmt_num(trades.get('profit_factor'))}",
        f"- Average win: {_fmt_num(trades.get('average_win'))} {unit}",
        f"- Average loss: {_fmt_num(trades.get('average_loss'))} {unit}",
        f"- Expectancy: {_fmt_num(trades.get('expectancy'))} {unit}",
        f"- Max win streak: {trades.get('max_win_streak', 0)}",
        f"- Max loss streak: {trades.get('max_loss_streak', 0)}",
        "",
    ]
    notes = result.get("notes") or []
    if notes:
        lines.extend(["## Notes", ""])
        for note in notes:
            lines.append(f"- {escape_md(note)}")
        lines.append("")
    return "\n".join(lines)


def dumps_json(result):
    public = json.loads(json.dumps(result, default=str))
    return json.dumps(public, indent=2, sort_keys=True) + "\n"


def merge_inputs(
    primary,
    equity_path=None,
    trades_path=None,
    book=None,
    pool=False,
    start_equity=None,
):
    payload = {
        "book": book,
        "unit": None,
        "start_equity": None,
        "equity": [],
        "trades": [],
        "source": source_basename(primary),
        "reconstructed_equity": False,
        "ticket_size": None,
        "spacing": "mark",
        "supplied_equity": False,
    }
    if primary:
        payload = load_payload(primary, book=None)
    ticket_size = payload.get("ticket_size")
    if equity_path:
        payload["equity"] = load_equity_file(equity_path)
        payload["reconstructed_equity"] = False
        payload["supplied_equity"] = True
        payload["spacing"] = "mark"
        if payload["equity"] and payload.get("start_equity") is None:
            payload["start_equity"] = payload["equity"][0]["equity"]
        if not payload.get("source"):
            payload["source"] = source_basename(equity_path)
    if trades_path:
        trades, csv_info = load_trades_file_with_info(
            trades_path, book=None, ticket_size=ticket_size
        )
        payload["trades"] = trades
        payload["csv_skipped_refill"] = csv_info.get("skipped_refill", 0)
        payload["csv_open_lots"] = csv_info.get("open_lots", 0)
        payload["csv_open_partial_lots"] = csv_info.get("open_partial_lots", 0)
        if not payload.get("equity"):
            payload["spacing"] = "trade"
        if not payload.get("source"):
            payload["source"] = source_basename(trades_path)
    payload = resolve_book_scope(payload, book=book, pool=pool)
    csv_path = None
    if primary and str(primary).endswith(".csv"):
        csv_path = primary
    elif trades_path and str(trades_path).endswith(".csv"):
        csv_path = trades_path
    if csv_path:
        trades, csv_info = load_trades_file_with_info(
            csv_path, book=book, ticket_size=payload.get("ticket_size")
        )
        if book:
            payload["trades"] = trades
        payload["csv_skipped_refill"] = csv_info.get("skipped_refill", 0)
        payload["csv_open_lots"] = csv_info.get("open_lots", 0)
        payload["csv_open_partial_lots"] = csv_info.get("open_partial_lots", 0)
    if payload.get("ignored_combined_equity") and start_equity is None:
        raise ValueError(
            "--book cannot use a combined equity series; pass --start-equity to reconstruct that book's trades"
        )
    payload = apply_start_equity(payload, start_equity=start_equity)
    if book:
        payload["book"] = book
    return payload


def write_text(path, text):
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Read-only paper-book tear sheet. Stdlib only. Fixtures or explicit paths."
    )
    parser.add_argument(
        "input",
        nargs="?",
        help="Combined JSON, paper book, equity file, trades.csv, or JSONL",
    )
    parser.add_argument("--equity", help="Equity JSON, JSON list, or JSONL")
    parser.add_argument("--trades", help="Trades JSON, paper book, trades.csv, or JSONL")
    parser.add_argument("--book", help="Keep trades for this book id only")
    parser.add_argument(
        "--pool",
        action="store_true",
        help="Explicitly pool every book. --start-equity stays per-book and is multiplied by the pooled book count.",
    )
    parser.add_argument(
        "--start-equity",
        "--per-book-start-equity",
        dest="start_equity",
        type=float,
        default=None,
        help="Per-book starting equity. With --pool this is multiplied by the number of pooled books.",
    )
    parser.add_argument("--periods-per-year", type=float, default=None)
    parser.add_argument("--rf", type=float, default=0.0, help="Annual risk-free rate")
    parser.add_argument("--json", dest="json_out", help="Write structured JSON here")
    parser.add_argument("--markdown", dest="md_out", help="Write Markdown summary here")
    parser.add_argument(
        "--format",
        choices=("markdown", "json", "both"),
        default="markdown",
        help="Stdout format when printing",
    )
    args = parser.parse_args(argv)
    if not args.input and not args.equity and not args.trades:
        parser.error("need an input path, --equity, or --trades")
    if args.periods_per_year is not None and args.periods_per_year <= 0:
        parser.error("--periods-per-year must be positive")
    if args.book and args.pool:
        parser.error("pass --book or --pool, not both")

    try:
        payload = merge_inputs(
            args.input,
            equity_path=args.equity,
            trades_path=args.trades,
            book=args.book,
            pool=args.pool,
            start_equity=args.start_equity,
        )
        result = build_tearsheet(
            payload, periods_per_year=args.periods_per_year, rf=args.rf
        )
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        print(f"tearsheet: {exc}", file=sys.stderr)
        return 2

    markdown = render_markdown(result)
    encoded = dumps_json(result)
    if args.json_out:
        write_text(args.json_out, encoded)
    if args.md_out:
        write_text(args.md_out, markdown if markdown.endswith("\n") else markdown + "\n")

    if args.format == "json":
        sys.stdout.write(encoded)
    elif args.format == "both":
        sys.stdout.write(markdown if markdown.endswith("\n") else markdown + "\n")
        sys.stdout.write(encoded)
    else:
        sys.stdout.write(markdown if markdown.endswith("\n") else markdown + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
