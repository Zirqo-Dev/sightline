#!/usr/bin/env python3
"""Daily status for the Sightline desks. No AI and no network.

Reads ledgers that are already in a checkout and writes
reports/status/daily_status_<YYYY-MM-DD>.json plus daily_status_latest.json.
A missing input is null with a reason. Numbers are copied or computed from
those files only.

  python3 scripts/status/daily_status.py --repo . --data /path/to/desk-data

--repo is the code checkout (config, the day-14 clock, the test log).
--data is the evidence checkout. When omitted, evidence is read from --repo.
Evidence files are taken from --data first.
"""
import argparse
import ast
import csv
import glob
import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from zoneinfo import ZoneInfo

BOOKS = ("F", "R", "S")
TRADE_NEED = ("time", "book", "action", "frac", "pnl", "mint")
SELL_WHYS = ("pool_gone", "no_route_3x", "hard_stop", "liquidity_pulled", "time_stop", "trailing_stop")
HEALTH_INT = ("runs", "expected_runs", "checks", "leads_this_run", "eligibility_skips")
HEALTH_NUM = ("error_rate", "data_failure_rate", "max_gap_min")
HEALTH_BOOL = ("loop_ran", "void_day", "ai")
FAIL_SOURCES = ("rugcheck", "jupiter", "dexscreener")
CLOSED_STATUS = ("closed", "exited", "cancelled", "canceled")
PLACES = Decimal("0.000000001")
BANNED = re.compile(
    r"@[A-Za-z0-9_]{2,}"
    r"|stake(?:_test)?1[0-9a-z]{10,}"
    r"|addr(?:_test)?1[0-9a-z]{10,}"
    r"|0x[0-9a-fA-F]{8,}"
    r"|\bfounder\b",
    re.I,
)
CODE = re.compile(r"[A-Za-z0-9_.:-]{1,80}")
SYMBOL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,31}")
MINT = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,48}")
RUN_ID = re.compile(r"\d{8}T\d{4}")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
TWIN_NAME = re.compile(r"random_twin_(\d{4}-\d{2}-\d{2})\.json")
# 14 days after day14_verdict.CUTOFF_DEFAULT, same 15:00Z clock.
# The pre-registration names Nov 25 and does not store a clock. This constant is the checkpoint.
DAY28_AT = "2026-11-25T15:00:00Z"
TICKET_ASSUMPTION = (
    "The ticket is the buy row's sol when that cell is a positive number. "
    "A blank or non-positive sol uses TICKET_SOL from solana-desk/desk/config.py."
)
TORONTO = ZoneInfo("America/Toronto")


def gap(reason):
    return {"value": None, "reason": reason, "source": None}


def measured(value, source):
    return {"value": value, "reason": None, "source": source}


def sha256_file(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh), None
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return None, type(exc).__name__


def public_code(value):
    if not isinstance(value, str):
        return None
    text = value.strip()
    if CODE.fullmatch(text) and not BANNED.search(text):
        return text
    return None


def public_symbol(value):
    if not isinstance(value, str):
        return None
    text = value.strip()
    if SYMBOL.fullmatch(text) and not BANNED.search(text):
        return text
    return None


def public_mint(value):
    if isinstance(value, str) and MINT.fullmatch(value):
        return value
    return None


def public_text(value, limit=400):
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not text or len(text) > limit or BANNED.search(text):
        return None
    return text


def assigned(path, name):
    """Read one module-level constant with ast.parse.

    This does not import the file and does not call exec_module. EXIT is a dict
    with arithmetic, so load_exit_program reads that one file with exec_module.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            tree = ast.parse(fh.read())
    except (OSError, UnicodeError, SyntaxError):
        return None
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == name and isinstance(node.value, ast.Constant):
                return node.value.value
    return None


def parse_time(value):
    """UTC epoch seconds, or None when the cell is not a time we can read."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if RUN_ID.fullmatch(text):
        return _gm(text, "%Y%m%dT%H%M")
    if text.endswith("Z"):
        body = text[:-1]
        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M"):
            got = _gm(body, fmt)
            if got is not None:
                return got
        return None
    match = re.fullmatch(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})([+-]\d{2}):(\d{2})", text)
    if not match:
        return None
    base = _gm(match.group(1), "%Y-%m-%dT%H:%M:%S")
    if base is None:
        return None
    hours = int(match.group(2))
    minutes = int(match.group(3))
    offset = hours * 3600 + (minutes if hours >= 0 else -minutes) * 60
    return base - offset


def _gm(text, fmt):
    try:
        return float(calendar_timegm(text, fmt))
    except (ValueError, OverflowError):
        return None


def calendar_timegm(text, fmt):
    import calendar
    return calendar.timegm(time.strptime(text, fmt))


def fmt_time(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(epoch)))


def quant(value):
    return str(Decimal(value).quantize(PLACES, rounding=ROUND_HALF_UP))


def repo_file(repo, rel):
    path = os.path.join(repo, rel)
    return path if os.path.isfile(path) else None


class Roots:
    def __init__(self, repo, data):
        self.repo = os.path.abspath(repo)
        self.data = os.path.abspath(data) if data else self.repo
        self.used = {}
        self.missing = []

    def evidence(self, rel):
        """Data checkout first, then the code checkout."""
        order = [(self.data, "data")]
        if self.data != self.repo:
            order.append((self.repo, "repo"))
        for root, label in order:
            path = os.path.join(root, rel)
            if os.path.isfile(path):
                self._used(rel, label, path)
                return path
        self._miss(rel, "not in the data checkout or the repo")
        return None

    def code(self, rel):
        path = repo_file(self.repo, rel)
        if path:
            self._used(rel, "repo", path)
            return path
        self._miss(rel, "not in the repo")
        return None

    def _used(self, rel, label, path):
        if rel not in self.used:
            self.used[rel] = {"path": rel, "root": label, "sha256": sha256_file(path)}

    def _miss(self, rel, reason):
        if not any(item["path"] == rel for item in self.missing):
            self.missing.append({"path": rel, "reason": reason})

    def sources(self):
        rows = [dict(self.used[key], used=True) for key in sorted(self.used)]
        for item in self.missing:
            if item["path"] not in self.used:
                rows.append({"path": item["path"], "root": None, "sha256": None, "used": False, "reason": item["reason"]})
        rows.sort(key=lambda row: row["path"])
        return rows


def load_exit_program(roots):
    config_path = roots.code("solana-desk/desk/config.py")
    exits_path = roots.code("solana-desk/desk/exits.py")
    if not config_path or not exits_path:
        reason = "solana-desk/desk/config.py or solana-desk/desk/exits.py is missing"
        return None, gap(reason)
    ticket = assigned(config_path, "TICKET_SOL")
    if isinstance(ticket, bool) or not isinstance(ticket, (int, float)) or ticket <= 0:
        return None, gap("TICKET_SOL is not a positive number in solana-desk/desk/config.py")
    try:
        with open(exits_path, encoding="utf-8") as fh:
            text = fh.read()
    except (OSError, UnicodeError):
        return None, gap("solana-desk/desk/exits.py could not be read")
    present = [code for code in SELL_WHYS if ('"%s"' % code) in text or ("'%s'" % code) in text]
    if "take_profit_" not in text:
        present_take = False
    else:
        present_take = True
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("sightline_desk_config_status", config_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        raw = mod.EXIT
    except Exception:
        return None, gap("solana-desk/desk/config.py EXIT could not be read")
    if not isinstance(raw, dict):
        return None, gap("solana-desk/desk/config.py EXIT is not a dict")
    ladder = raw.get("ladder")
    levels = []
    if isinstance(ladder, (list, tuple)):
        for item in ladder:
            if isinstance(item, (list, tuple)) and item and isinstance(item[0], (int, float)) and not isinstance(item[0], bool):
                levels.append(item[0])
    program = {
        "source": "solana-desk/desk/config.py",
        "exits_source": "solana-desk/desk/exits.py",
        "ticket_sol": quant(str(ticket)),
        "sell_whys": present,
        "take_profit": present_take,
        "ladder": [quant(str(level)) for level in levels],
        "hard_stop": _num_field(raw, "hard_stop"),
        "trail": _num_field(raw, "trail"),
        "liq_drop": _num_field(raw, "liq_drop"),
        "time_stop_min": _num_field(raw, "time_stop_min"),
        "time_stop_keep_if_up": _num_field(raw, "time_stop_keep_if_up"),
        "no_route_kill_checks": _num_field(raw, "no_route_kill_checks"),
    }
    return program, None


def _num_field(raw, key):
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return gap("EXIT.%s is not a number" % key)
    return measured(quant(str(value)), "solana-desk/desk/config.py EXIT")


def armed_exits(steps, program):
    if program is None:
        return None, "exit program was not read"
    try:
        step = int(steps)
    except (TypeError, ValueError):
        return None, "position steps is missing, so the armed exit codes are not known"
    codes = [code for code in ("pool_gone", "no_route_3x", "hard_stop", "liquidity_pulled", "time_stop") if code in program["sell_whys"]]
    if program["take_profit"] and step < len(program["ladder"]):
        level = Decimal(program["ladder"][step])
        codes.append("take_profit_%d" % int((level * 100).to_integral_value(rounding=ROUND_HALF_UP)))
    if step >= 1 and "trailing_stop" in program["sell_whys"]:
        codes.append("trailing_stop")
    return codes, None


def read_trades(path):
    try:
        with open(path, newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            header = reader.fieldnames or []
            rows = list(reader)
    except (OSError, UnicodeError, csv.Error) as exc:
        return None, None, type(exc).__name__
    missing = [name for name in TRADE_NEED if name not in header]
    if missing:
        return None, None, "missing columns " + ",".join(missing)
    return header, rows, None


def positive_decimal(cell):
    if cell in (None, ""):
        return None
    try:
        value = Decimal(str(cell))
    except Exception:
        return None
    if value > 0:
        return value
    return None


def book_closes(rows, book):
    """Fully closed lots from append-only trades. pnl is the logged net. Blank pnl is incomplete.

    The buy row's sol, when positive, is that lot's ticket. Sell rows carry proceeds in sol, not the ticket.
    A lot is post-v3 when every sell row's cost_model is non-blank, matching scripts/analysis/random_twin_check.py.
    """
    from collections import defaultdict
    lots = defaultdict(list)
    closed = []
    incomplete = 0
    for row in rows:
        if row.get("book") != book or row.get("action") not in ("buy", "sell"):
            continue  # refill is a cash top-up, not a lot
        mint = row.get("mint") or ""
        try:
            ts = int(float(row.get("time") or ""))
        except (TypeError, ValueError):
            incomplete += 1
            continue
        if row.get("action") == "buy":
            lots[mint].append({
                "pnl": Decimal("0"), "frac": Decimal("0"), "opened": ts, "closed": None,
                "mint": mint, "ticket": positive_decimal(row.get("sol")), "models": [],
            })
            continue
        if row.get("pnl") in ("", None):
            incomplete += 1
            continue
        if not lots[mint]:
            incomplete += 1
            continue
        lot = lots[mint][0]
        try:
            lot["pnl"] += Decimal(row["pnl"])
            lot["frac"] += Decimal(row.get("frac") or "0")
        except Exception:
            incomplete += 1
            continue
        lot["closed"] = ts
        lot["models"].append((row.get("cost_model") or "").strip())
        if lot["frac"] >= 1 - Decimal("0.0001"):
            closed.append(lots[mint].pop(0))
    return closed, incomplete


def median_decimal(values):
    ordered = sorted(values)
    count = len(ordered)
    mid = count // 2
    if count % 2:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def returns_block(lots, fallback, source, note):
    """n, mean, and median of pnl/ticket. fallback is config TICKET_SOL when the buy row has no sol."""
    if not lots:
        return {
            "n": measured(0, source),
            "mean": gap("no closes in " + source),
            "median": gap("no closes in " + source),
            "ticket_logged_lots": measured(0, source),
            "ticket_assumed_lots": measured(0, source),
            "ticket_assumption": TICKET_ASSUMPTION,
            "note": note,
        }
    returns = []
    logged = assumed = 0
    for lot in lots:
        if lot.get("ticket") is not None:
            ticket = lot["ticket"]
            logged += 1
        elif fallback is not None:
            ticket = fallback
            assumed += 1
        else:
            why = "a buy row has no positive sol and TICKET_SOL was not read"
            return {
                "n": measured(len(lots), source),
                "mean": gap(why),
                "median": gap(why),
                "ticket_logged_lots": measured(logged, source),
                "ticket_assumed_lots": gap(why),
                "ticket_assumption": TICKET_ASSUMPTION,
                "note": note,
            }
        returns.append(lot["pnl"] / ticket)
    mean = sum(returns, Decimal("0")) / len(returns)
    med = median_decimal(returns)
    return {
        "n": measured(len(returns), source),
        "mean": {
            "value": quant(mean),
            "percent": quant(mean * 100),
            "unit": "fraction of that lot's ticket; percent is the fraction times 100",
            "reason": None,
            "source": source,
        },
        "median": {
            "value": quant(med),
            "percent": quant(med * 100),
            "unit": "fraction of that lot's ticket; percent is the fraction times 100",
            "reason": None,
            "source": source,
        },
        "total_pnl_sol": measured(quant(sum((lot["pnl"] for lot in lots), Decimal("0"))), source),
        "ticket_logged_lots": measured(logged, source + " buy sol"),
        "ticket_assumed_lots": measured(assumed, "solana-desk/desk/config.py TICKET_SOL"),
        "ticket_assumption": TICKET_ASSUMPTION,
        "note": note,
    }


def is_post_v3(lot, cost_model):
    labels = lot.get("models") or []
    return bool(labels) and all(label == cost_model for label in labels)


def is_twin_post_v3(lot):
    """Same post-v3 test as random_twin_check.build_closes: every sell cost_model is non-blank."""
    labels = lot.get("models") or []
    return bool(labels) and "" not in labels


def lot_window(lots):
    if not lots:
        return {"opened_first": None, "opened_last": None, "closed_last": None, "n": 0}
    closed_times = [lot["closed"] for lot in lots if lot.get("closed") is not None]
    return {
        "opened_first": fmt_time(min(lot["opened"] for lot in lots)),
        "opened_last": fmt_time(max(lot["opened"] for lot in lots)),
        "closed_last": fmt_time(max(closed_times)) if closed_times else None,
        "n": len(lots),
    }


def twin_books_match(twin, closed, incomplete, trade_err, books=None, cost_model=None):
    """Compare the twin snapshot window and sample count with the paper books. Diagnostic only."""
    note = (
        "Diagnostic only. Compares the twin file's sample count and book window with "
        "paper-book closes. A mismatch does not drop the twin and does not change scoring."
    )
    if not isinstance(twin, dict) or twin.get("value") is None:
        why = "the twin file was not used, so the twin-to-books match was not checked"
        if isinstance(twin, dict) and twin.get("reason"):
            why = twin["reason"]
        return mark_diagnostic(gap(why), note)
    if trade_err == "absent":
        return mark_diagnostic(gap("solana-desk/trades.csv is missing, so the twin-to-books match was not checked"), note)
    if trade_err:
        return mark_diagnostic(gap("solana-desk/trades.csv " + trade_err + ", so the twin-to-books match was not checked"), note)
    if any(incomplete.get(book) for book in BOOKS):
        return mark_diagnostic(
            gap("solana-desk/trades.csv is incomplete, so the twin-to-books match was not checked"),
            note,
        )
    doc = twin["value"]
    sample = doc.get("sample") if isinstance(doc.get("sample"), dict) else {}
    twin_books = doc.get("books") if isinstance(doc.get("books"), dict) else {}
    scans = doc.get("scans") if isinstance(doc.get("scans"), dict) else {}
    paper = {}
    sample_books = 0
    n_match = True
    window_match = True
    reasons = []
    for book in BOOKS:
        lots = [lot for lot in (closed.get(book) or []) if is_twin_post_v3(lot)]
        paper[book] = lot_window(lots)
        sample_books += len(lots)
        twin_book = twin_books.get(book) if isinstance(twin_books.get(book), dict) else {}
        twin_n = twin_book.get("n")
        n_ok = isinstance(twin_n, int) and not isinstance(twin_n, bool) and twin_n == len(lots)
        if not n_ok:
            n_match = False
            reasons.append("%s n twin %s books %d" % (book, twin_n, len(lots)))
        twin_window = {
            "opened_first": twin_book.get("opened_first"),
            "opened_last": twin_book.get("opened_last"),
            "closed_last": twin_book.get("closed_last"),
        }
        window_ok = all(twin_window[key] == paper[book][key] for key in ("opened_first", "opened_last", "closed_last"))
        if not lots and twin_n == 0:
            window_ok = True
        if not window_ok:
            window_match = False
            reasons.append("%s window does not match the paper book" % book)
        paper[book]["twin_n"] = twin_n
        paper[book]["n_match"] = n_ok
        paper[book]["twin_window"] = twin_window
        paper[book]["window_match"] = window_ok
        status_n = None
        if isinstance(books, dict):
            post = (books.get(book) or {}).get("post_v3")
            if isinstance(post, dict) and isinstance(post.get("n"), dict):
                status_n = post["n"].get("value")
        paper[book]["status_post_v3_n"] = status_n
        if cost_model:
            paper[book]["status_post_v3_lots"] = sum(
                1 for lot in (closed.get(book) or []) if is_post_v3(lot, cost_model)
            )
    twin_sample = sample.get("post_v3")
    sample_ok = isinstance(twin_sample, int) and not isinstance(twin_sample, bool) and twin_sample == sample_books
    if not sample_ok:
        reasons.append("sample.post_v3 twin %s books %d" % (twin_sample, sample_books))
    scans_last = scans.get("last_t") if isinstance(scans.get("last_t"), str) else None
    books_closed = None
    for book in BOOKS:
        stamp = paper[book]["closed_last"]
        if stamp and (books_closed is None or stamp > books_closed):
            books_closed = stamp
    past_scan = bool(scans_last and books_closed and books_closed > scans_last)
    match = n_match and window_match and sample_ok
    return {
        "diagnostic_only": True,
        "diagnostic_note": note,
        "match": match,
        "n_match": n_match,
        "window_match": window_match,
        "sample_match": sample_ok,
        "reason": None if match else "; ".join(reasons),
        "twin_sample_post_v3": twin_sample,
        "books_sample_post_v3": sample_books,
        "scans": {
            "first_t": scans.get("first_t"),
            "last_t": scans_last,
            "books_closed_last": books_closed,
            "books_extend_past_scan_end": past_scan,
        },
        "books": paper,
        "source": "reports twin file and solana-desk/trades.csv post-v3 closes with a non-blank cost_model",
    }


def apply_void(lots, window):
    """Same split as day14_verdict.select_closes: void-window entries out, closes after the cutoff out."""
    kept, voided, late = [], [], []
    for lot in lots:
        if window["start"] <= lot["opened"] < window["end"]:
            voided.append(lot)
            continue
        if lot["closed"] is None or lot["closed"] > window["cutoff"]:
            late.append(lot)
            continue
        kept.append(lot)
    return kept, voided, late


def fallback_ticket(program):
    if not program or not program.get("ticket_sol"):
        return None
    try:
        value = Decimal(program["ticket_sol"])
    except Exception:
        return None
    return value if value > 0 else None


def solana_book(trade_err, closed, incomplete, positions, pos_err, book, program, void, cost_model):
    source = "solana-desk/trades.csv"
    pos_source = "solana-desk/positions.json"
    out = {"id": book}
    fallback = fallback_ticket(program)
    if trade_err == "absent":
        why = "solana-desk/trades.csv is missing. positions.json keeps a capped closed list and is not used as the count"
        out["all_closes"] = gap(why)
        out["post_v3"] = gap(why)
    elif trade_err:
        why = "solana-desk/trades.csv " + trade_err
        out["all_closes"] = gap(why)
        out["post_v3"] = gap(why)
    else:
        out["incomplete_rows"] = measured(incomplete, source)
        if incomplete:
            why = "%d sell or buy rows for %s could not be matched or had a blank pnl" % (incomplete, book)
            out["complete_lots"] = measured(len(closed), source)
            out["all_closes"] = gap(why + "; the mean is not taken from a partial ledger")
            out["post_v3"] = gap(why)
        else:
            out["all_closes"] = returns_block(
                closed, fallback, source,
                "Every realized close in trades.csv, pre-v3 and post-v3 together. The day-14 void window is not applied. pnl is the logged net.",
            )
            out["post_v3"] = post_v3_block(closed, fallback, source, void, cost_model)
    if program:
        out["ticket_sol"] = measured(program["ticket_sol"], "solana-desk/desk/config.py TICKET_SOL")
    else:
        out["ticket_sol"] = gap("solana-desk/desk/config.py TICKET_SOL was not read")
    out["open_positions"] = open_positions(positions, pos_err, book, program)
    if isinstance(out["open_positions"], list):
        out["open_count"] = measured(len(out["open_positions"]), pos_source)
    else:
        out["open_count"] = gap(out["open_positions"]["reason"])
    return out


def post_v3_block(closed, fallback, source, void, cost_model):
    if not cost_model:
        return gap("COST_MODEL was not read from solana-desk/desk/config.py")
    if void is None:
        return gap("the day-14 void window was not read from solana-desk/specs/day14_verdict.py")
    labelled = [lot for lot in closed if is_post_v3(lot, cost_model)]
    kept, voided, late = apply_void(labelled, void)
    block = returns_block(
        kept, fallback, source,
        "Post-v3 closes only: every sell row's cost_model is %s. "
        "Entries in [%s, %s) are excluded, and closes after %s are excluded, "
        "the same split as day14_verdict.select_closes."
        % (cost_model, void["start_text"], void["end_text"], void["cutoff_text"]),
    )
    block["cost_model"] = cost_model
    block["excluded_void_entry"] = measured(len(voided), source)
    block["excluded_after_cutoff"] = measured(len(late), source)
    block["void_window"] = {
        "start": void["start_text"],
        "end": void["end_text"],
        "cutoff": void["cutoff_text"],
        "source": "solana-desk/specs/day14_verdict.py VOID_START, VOID_END, CUTOFF_DEFAULT",
    }
    return block


def mark_diagnostic(block, note):
    """Label a status field as diagnostic only. Scoring and frozen studies do not read it."""
    if not isinstance(block, dict):
        return block
    block["diagnostic_only"] = True
    block["diagnostic_note"] = note
    return block


def not_overlapping_f(f_lots, r_lots, fallback):
    """R closes whose mint and open time are not also an F close. Cheap set difference, not the sampler replay."""
    keys = {(lot["mint"], lot["opened"]) for lot in f_lots}
    kept = [lot for lot in r_lots if (lot["mint"], lot["opened"]) not in keys]
    block = returns_block(
        kept, fallback, "solana-desk/trades.csv",
        "Diagnostic only. Realized R closes whose mint and open time are not also an F close. "
        "The day-14 void window is not applied. This field is not a scored book result.",
    )
    block["overlapping_f"] = measured(len(r_lots) - len(kept), "solana-desk/trades.csv")
    return mark_diagnostic(
        block,
        "Diagnostic only. Not used by paper-book trading, frozen studies, or scoring.",
    )


def open_positions(positions, pos_err, book, program):
    if pos_err == "absent":
        return gap("solana-desk/positions.json is missing")
    if pos_err:
        return gap("solana-desk/positions.json " + pos_err)
    blob = ((positions.get("books") or {}).get(book) or {})
    raw = blob.get("open") if isinstance(blob, dict) else None
    if raw is None:
        return gap("solana-desk/positions.json has no books.%s.open" % book)
    if not isinstance(raw, dict):
        return gap("books.%s.open is not an object" % book)
    rows = []
    for pid in sorted(raw):
        pos = raw[pid]
        if not isinstance(pos, dict):
            continue
        ident = public_code(pid)
        if not ident:
            continue
        codes, why = armed_exits(pos.get("steps"), program)
        opened = pos.get("opened")
        opened_at = fmt_time(opened) if isinstance(opened, (int, float)) and not isinstance(opened, bool) else None
        item = {
            "id": ident,
            "symbol": public_symbol(pos.get("symbol") or ""),
            "mint": public_mint(pos.get("mint")),
            "opened_at": opened_at,
            "frac": pos.get("frac") if isinstance(pos.get("frac"), (int, float)) and not isinstance(pos.get("frac"), bool) else None,
            "steps": pos.get("steps") if isinstance(pos.get("steps"), int) and not isinstance(pos.get("steps"), bool) else None,
            "entry_code": public_code(str(pos.get("why") or "")),
            "exit_codes": codes,
            "exit_codes_source": "solana-desk/desk/exits.py why strings still armed for this steps value, thresholds from solana-desk/desk/config.py EXIT" if codes is not None else None,
        }
        if why:
            item["reason"] = why
        if item["symbol"] is None and pos.get("symbol"):
            item["symbol_reason"] = "symbol failed the public-text check"
        if item["entry_code"] is None and pos.get("why"):
            item["entry_code_reason"] = "entry code failed the public-text check"
        rows.append(item)
    return rows


def is_closed_ticket(ticket):
    if not isinstance(ticket, dict):
        return False
    if ticket.get("closed_at"):
        return True
    return str(ticket.get("status") or "").lower() in CLOSED_STATUS


def ticket_pct(ticket):
    result = ticket.get("result") if isinstance(ticket, dict) else None
    if not isinstance(result, dict) or "pct" not in result:
        return None
    value = result.get("pct")
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def mean_pct(closed, source):
    if not closed:
        return (
            measured(0, source),
            gap("no closed tickets in " + source),
            gap("no closed tickets in " + source),
        )
    pcts = []
    missing = 0
    for ticket in closed:
        pct = ticket_pct(ticket)
        if pct is None:
            missing += 1
        else:
            pcts.append(pct)
    count = measured(len(closed), source)
    if missing:
        why = "%d of %d closed tickets in %s have no result.pct" % (missing, len(closed), source)
        return count, gap(why), gap(why + "; result.pct is also not labeled after costs")
    mean = sum(pcts, Decimal("0")) / len(pcts)
    stored = {
        "value": quant(mean),
        "unit": "result.pct points, as stored",
        "reason": None,
        "source": source + " closed result.pct",
    }
    after = gap("result.pct is stored but the file does not label it as after costs")
    return count, stored, after


def position_from_ticket(ticket, exit_rule, rule_source):
    ident = public_code(str(ticket.get("id") or ""))
    if not ident:
        return None
    item = {
        "id": ident,
        "ticker": public_symbol(str(ticket.get("ticker") or "")),
        "opened_at": public_text(ticket.get("opened_at") or "", 40),
        "exit_codes": None,
    }
    code = public_code(str(ticket.get("exit_reason") or ticket.get("why") or ""))
    if code:
        item["exit_codes"] = [code]
        item["exit_codes_source"] = "ticket exit_reason"
        item["reason"] = None
    else:
        rule = public_text(exit_rule or "")
        item["reason"] = "no exit code is stored on this open ticket"
        if rule:
            item["exit_rule"] = rule
            item["exit_rule_source"] = rule_source
        elif exit_rule:
            item["exit_rule"] = None
            item["exit_rule_reason"] = "exit rule failed the public-text check"
    return item


def ledger_from_paper(doc, source):
    closed = [row for row in (doc.get("closed") or []) if is_closed_ticket(row)]
    count, stored, after = mean_pct(closed, source)
    exit_rule = doc.get("exit") if isinstance(doc.get("exit"), str) else None
    if exit_rule is None:
        for rule in doc.get("rules") or []:
            if isinstance(rule, dict) and rule.get("id") == "exit" and isinstance(rule.get("rule"), str):
                exit_rule = rule["rule"]
                break
    opens = []
    withheld = 0
    for ticket in doc.get("open") or []:
        if not isinstance(ticket, dict) or is_closed_ticket(ticket):
            continue
        item = position_from_ticket(ticket, exit_rule, source + " exit rule")
        if item is None:
            withheld += 1
        else:
            opens.append(item)
    return {
        "source": source,
        "desk": public_code(str(doc.get("desk") or "")) or public_text(str(doc.get("desk") or ""), 80),
        "book": public_text(str(doc.get("book") or ""), 40),
        "unit": public_code(str(doc.get("unit") or "")),
        "close_count": count,
        "mean_stored_pct": stored,
        "mean_return_after_costs": after,
        "open_count": measured(len(opens), source + " open"),
        "open_withheld": withheld,
        "open_positions": opens,
    }


def registered_from_tests(doc, source):
    tests = doc.get("tests")
    if tests is None:
        return []
    if not isinstance(tests, list):
        return [gap(source + " tests is not a list")]
    out = []
    for test in tests:
        if not isinstance(test, dict):
            continue
        ident = public_code(str(test.get("id") or ""))
        if not ident:
            continue
        tickets = [row for row in (test.get("tickets") or []) if isinstance(row, dict)]
        closed = [row for row in tickets if is_closed_ticket(row)]
        count, stored, after = mean_pct(closed, source + " tests " + ident)
        rule = test.get("exit") if isinstance(test.get("exit"), str) else None
        if rule is None and isinstance(test.get("action"), str):
            rule = test.get("action")
        opens = []
        for ticket in tickets:
            if is_closed_ticket(ticket):
                continue
            item = position_from_ticket(ticket, rule, source + " tests " + ident)
            if item:
                opens.append(item)
        out.append({
            "id": ident,
            "title": public_text(test.get("title") or ""),
            "status": public_code(str(test.get("status") or "")),
            "registered_at": public_text(test.get("registered_at") or "", 40),
            "source": source,
            "close_count": count,
            "mean_stored_pct": stored,
            "mean_return_after_costs": after,
            "open_count": measured(len(opens), source),
            "open_positions": opens,
        })
    return out


def tests_log(path):
    source = "solana-desk/specs/tests-log.csv"
    if not path:
        return gap(source + " is missing")
    try:
        with open(path, newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            header = reader.fieldnames or []
            rows = list(reader)
    except (OSError, UnicodeError, csv.Error) as exc:
        return gap(source + " " + type(exc).__name__)
    need = ["date", "id", "family", "metric", "result", "planned"]
    if header != need and any(name not in header for name in need):
        return gap(source + " header is not date,id,family,metric,result,planned")
    clean = []
    withheld = 0
    for row in rows:
        item = {key: public_text(row.get(key) or "", 120) for key in need}
        if any(row.get(key) and item[key] is None for key in need):
            withheld += 1
            continue
        clean.append(item)
    return {
        "source": source,
        "rows": clean,
        "row_count": measured(len(clean), source),
        "withheld": withheld,
    }


def load_void(roots):
    """VOID_START, VOID_END, and CUTOFF_DEFAULT from the day-14 script. No execution."""
    path = roots.code("solana-desk/specs/day14_verdict.py")
    if not path:
        return None
    values = {}
    for name in ("VOID_START", "VOID_END", "CUTOFF_DEFAULT"):
        text = assigned(path, name)
        epoch = parse_time(text) if isinstance(text, str) else None
        if epoch is None:
            return None
        values[name] = (text, epoch)
    return {
        "start_text": values["VOID_START"][0],
        "end_text": values["VOID_END"][0],
        "cutoff_text": values["CUTOFF_DEFAULT"][0],
        "start": values["VOID_START"][1],
        "end": values["VOID_END"][1],
        "cutoff": values["CUTOFF_DEFAULT"][1],
    }


def cost_model_name(roots):
    path = roots.code("solana-desk/desk/config.py")
    if not path:
        return None
    value = assigned(path, "COST_MODEL")
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def checkpoints(roots, date):
    cut_path = roots.code("solana-desk/specs/day14_verdict.py")
    report = _date(date)
    day14 = {"label": "day-14 verdict"}
    if not cut_path:
        day14["at"] = gap("solana-desk/specs/day14_verdict.py is missing")
        day14["days"] = gap("day-14 clock was not read")
    else:
        cutoff = assigned(cut_path, "CUTOFF_DEFAULT")
        if not isinstance(cutoff, str) or parse_time(cutoff) is None or not cutoff.endswith("Z"):
            day14["at"] = gap("CUTOFF_DEFAULT is not a Z timestamp in solana-desk/specs/day14_verdict.py")
            day14["days"] = gap("day-14 clock was not read")
        else:
            day14["at"] = measured(cutoff, "solana-desk/specs/day14_verdict.py CUTOFF_DEFAULT")
            if report is None:
                day14["days"] = gap("report date is not YYYY-MM-DD")
            else:
                target = datetime.strptime(cutoff[:10], "%Y-%m-%d").date()
                day14["days"] = measured((target - report).days, "report date to the UTC date of CUTOFF_DEFAULT")
    day28 = {"label": "day-28 checkpoint"}
    if parse_time(DAY28_AT) is None or not DAY28_AT.endswith("Z"):
        day28["at"] = gap("DAY28_AT is not a Z timestamp")
        day28["days"] = gap("day-28 clock was not read")
    else:
        day28["at"] = measured(DAY28_AT, "scripts/status/daily_status.py DAY28_AT")
        day28["date"] = measured(DAY28_AT[:10], "scripts/status/daily_status.py DAY28_AT")
        if report is None:
            day28["days"] = gap("report date is not YYYY-MM-DD")
        else:
            target = datetime.strptime(DAY28_AT[:10], "%Y-%m-%d").date()
            day28["days"] = measured((target - report).days, "report date to the UTC date of DAY28_AT")
    return {"day14_verdict": day14, "day28_checkpoint": day28}


def expected_evening(report):
    """19:00 America/Toronto on the Toronto date of the 00:40 UTC status slot."""
    slot = datetime(report.year, report.month, report.day, 0, 40, tzinfo=timezone.utc)
    local = slot.astimezone(TORONTO)
    return local.replace(hour=19, minute=0, second=0, microsecond=0)


def freshness(report_date, desk_epoch, desk_source):
    report = _date(report_date)
    if report is None:
        return gap("report date is not YYYY-MM-DD")
    evening = expected_evening(report)
    expected = fmt_time(evening.timestamp())
    body = {
        "expected_evening": expected,
        "expected_evening_local": evening.isoformat(),
        "rule": "stale when the newest Solana desk timestamp is older than 19:00 America/Toronto on the Toronto date of 00:40 UTC on the report date",
        "source": "scripts/status/daily_status.py expected evening; Solana desk files for the timestamp",
    }
    if desk_epoch is None:
        body["stale"] = None
        body["reason"] = "no Solana desk timestamp was read"
        body["desk_as_of"] = None
        body["desk_as_of_source"] = None
        return body
    stale = desk_epoch < evening.timestamp()
    body["stale"] = stale
    body["reason"] = None if not stale else "the newest Solana desk timestamp is older than the expected evening run"
    body["desk_as_of"] = fmt_time(desk_epoch)
    body["desk_as_of_source"] = desk_source
    return body


def usable_diagnostic_epoch(epoch):
    """True when a diagnostic timestamp is finite and fmt_time can format it."""
    if isinstance(epoch, bool) or not isinstance(epoch, (int, float)):
        return False
    try:
        number = float(epoch)
    except OverflowError:
        return False
    if number != number or number in (float("inf"), float("-inf")):
        return False
    try:
        time.gmtime(int(number))
    except (OverflowError, OSError, ValueError):
        return False
    return True


def diagnostic_epoch(value):
    """Read a timestamp for a new diagnostic block. Unusable values stay unread."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        try:
            epoch = float(value)
        except OverflowError:
            return None
    elif isinstance(value, float):
        epoch = value
    else:
        epoch = parse_time(value)
        if epoch is None:
            return None
    if not usable_diagnostic_epoch(epoch):
        return None
    return float(epoch)


def diagnostic_horizon(explicit_as_of):
    """Default reports use the current time. An explicit --as-of is the historical cutoff."""
    if explicit_as_of is None:
        return time.time()
    epoch = diagnostic_epoch(explicit_as_of)
    if epoch is None:
        return time.time()
    return epoch


def stamp_freshness(report_date, epoch, source, missing_reason, horizon=None):
    """One input against the same 19:00 America/Toronto evening rule. Diagnostic only."""
    report = _date(report_date)
    if report is None:
        return {
            "stale": None,
            "as_of": None,
            "as_of_source": source,
            "reason": "report date is not YYYY-MM-DD",
            "diagnostic_only": True,
        }
    evening = expected_evening(report).timestamp()
    if epoch is None or not usable_diagnostic_epoch(epoch):
        return {
            "stale": None,
            "as_of": None,
            "as_of_source": source,
            "reason": missing_reason,
            "diagnostic_only": True,
        }
    limit = time.time() if horizon is None else horizon
    if epoch > limit:
        return {
            "stale": None,
            "as_of": fmt_time(epoch),
            "as_of_source": source,
            "reason": "this input timestamp is in the future and is not treated as fresh",
            "diagnostic_only": True,
        }
    stale = epoch < evening
    return {
        "stale": stale,
        "as_of": fmt_time(epoch),
        "as_of_source": source,
        "reason": None if not stale else "this input timestamp is older than the expected evening run",
        "diagnostic_only": True,
    }


def paper_activity(doc):
    """Newest opened_at or closed_at on a paper book. Ticket times, not a desk-run clock."""
    latest = None
    field = None
    if not isinstance(doc, dict):
        return None, None
    for key in ("open", "closed"):
        rows = doc.get(key)
        if not isinstance(rows, list):
            continue
        for ticket in rows:
            if not isinstance(ticket, dict):
                continue
            for stamp_key in ("closed_at", "opened_at"):
                epoch = diagnostic_epoch(ticket.get(stamp_key))
                if epoch is not None and (latest is None or epoch > latest):
                    latest = epoch
                    field = stamp_key
    return latest, field


def read_stamp(roots, rel, field):
    path = roots.evidence(rel)
    if not path:
        return None, rel + " is missing"
    doc, err = load_json(path)
    if err or not isinstance(doc, dict):
        return None, rel + " " + (err or "is not an object")
    epoch = diagnostic_epoch(doc.get(field))
    if epoch is None:
        return None, rel + " " + field + " is missing or not a timestamp"
    return epoch, None


def read_paper_stamp(roots, rel):
    path = roots.evidence(rel)
    if not path:
        return None, None, rel + " is missing"
    doc, err = load_json(path)
    if err or not isinstance(doc, dict):
        return None, None, rel + " " + (err or "is not an object")
    epoch, field = paper_activity(doc)
    if epoch is None:
        return None, None, rel + " has no readable opened_at or closed_at"
    return epoch, field, None


def desk_input_freshness(report_date, rows, horizon=None):
    """Per-input and desk-level freshness. Desk stale is true when any listed input is stale or unread."""
    inputs = []
    unread = False
    any_stale = False
    newest = None
    newest_source = None
    limit = time.time() if horizon is None else horizon
    for rel, field, epoch, missing in rows:
        source = rel if not field else rel + " " + field
        item = stamp_freshness(report_date, epoch, source, missing or (source + " was not read"), limit)
        item["path"] = rel
        item["field"] = field
        inputs.append(item)
        if item["stale"] is None:
            unread = True
        elif item["stale"]:
            any_stale = True
        if usable_diagnostic_epoch(epoch) and epoch <= limit and (newest is None or epoch > newest):
            newest = epoch
            newest_source = source
    if unread:
        stale = None
        reason = "a listed input had no readable timestamp, or a timestamp was in the future"
    elif any_stale:
        stale = True
        reason = "at least one listed input is older than the expected evening run"
    else:
        stale = False
        reason = None
    return {
        "diagnostic_only": True,
        "stale": stale,
        "reason": reason,
        "as_of": None if newest is None else fmt_time(newest),
        "as_of_source": newest_source,
        "rule": (
            "each input is stale when its timestamp is older than 19:00 America/Toronto "
            "on the Toronto date of 00:40 UTC on the report date. A future timestamp is "
            "not treated as fresh. The desk flag is true when any listed input is stale, "
            "and null when any listed input is unread or in the future."
        ),
        "inputs": inputs,
    }


def solada_freshness(roots, report_date, horizon=None):
    rows = []
    epoch, missing = read_stamp(roots, "solada/pulse.json", "updated_at")
    rows.append(("solada/pulse.json", "updated_at", epoch, missing))
    epoch, missing = read_stamp(roots, "solada/log.json", "asof")
    rows.append(("solada/log.json", "asof", epoch, missing))
    epoch, field, missing = read_paper_stamp(roots, "solada/paper.json")
    rows.append(("solada/paper.json", field, epoch, missing))
    epoch, field, missing = read_paper_stamp(roots, "solada/pumpfun/paper.json")
    rows.append(("solada/pumpfun/paper.json", field, epoch, missing))
    epoch, missing = read_stamp(roots, "solada-prefilter/last-run.json", "at")
    rows.append(("solada-prefilter/last-run.json", "at", epoch, missing))
    body = desk_input_freshness(report_date, rows, horizon)
    body["desk"] = "solada"
    return body


def king_freshness(roots, report_date, horizon=None):
    rows = []
    epoch, missing = read_stamp(roots, "nft/pulse.json", "updated_at")
    rows.append(("nft/pulse.json", "updated_at", epoch, missing))
    epoch, missing = read_stamp(roots, "nft/log.json", "asof")
    rows.append(("nft/log.json", "asof", epoch, missing))
    epoch, field, missing = read_paper_stamp(roots, "nft/paper.json")
    rows.append(("nft/paper.json", field, epoch, missing))
    body = desk_input_freshness(report_date, rows, horizon)
    body["desk"] = "king"
    return body


def diagnostic_block(label, builder):
    """A diagnostic failure stays null. It does not stop the daily report."""
    try:
        return builder()
    except Exception as exc:
        return mark_diagnostic(
            gap(label + " diagnostic failed: " + type(exc).__name__),
            "Diagnostic only. A diagnostic failure does not stop the daily report.",
        )


def _date(value):
    if not isinstance(value, str) or not DAY.fullmatch(value):
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        return None


def copy_health(doc):
    source = "solana-desk/health.json"
    fields = {}
    absent = []
    if not isinstance(doc, dict):
        return gap(source + " is not an object")
    day = doc.get("day")
    if isinstance(day, str) and DAY.fullmatch(day):
        fields["day"] = day
    else:
        absent.append("day")
    for key in HEALTH_BOOL:
        if isinstance(doc.get(key), bool):
            fields[key] = doc[key]
        else:
            absent.append(key)
    for key in HEALTH_INT:
        value = doc.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            fields[key] = value
        elif key in doc:
            absent.append(key)
    for key in HEALTH_NUM:
        value = doc.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            fields[key] = value
        else:
            absent.append(key)
    last = doc.get("last_run_utc")
    if isinstance(last, str) and (RUN_ID.fullmatch(last) or parse_time(last) is not None):
        fields["last_run_utc"] = last
    else:
        absent.append("last_run_utc")
    mode = public_code(str(doc.get("mode") or ""))
    if mode:
        fields["mode"] = mode
    elif doc.get("mode"):
        absent.append("mode")
    raw = doc.get("data_fail_by_source")
    if isinstance(raw, dict):
        counts = {}
        bad = False
        for key in FAIL_SOURCES:
            if key not in raw:
                continue
            value = raw[key]
            if isinstance(value, bool) or not isinstance(value, int):
                bad = True
                break
            counts[key] = value
        if bad:
            fields["data_fail_by_source"] = None
            fields["data_fail_by_source_reason"] = "a source count was not an integer for rugcheck, jupiter, or dexscreener"
        else:
            fields["data_fail_by_source"] = counts
    else:
        absent.append("data_fail_by_source")
    return {"source": source, "fields": fields, "absent": absent}


def prefilter_health(doc):
    source = "solada-prefilter/last-run.json"
    if not isinstance(doc, dict):
        return gap(source + " is not an object")
    at = doc.get("at") if isinstance(doc.get("at"), str) and parse_time(doc.get("at")) is not None else None
    raw = doc.get("data_failures")
    failures = None
    reason = None
    if isinstance(raw, dict):
        failures = {}
        for key, value in raw.items():
            code = public_code(str(key))
            if not code or isinstance(value, bool) or not isinstance(value, int):
                failures = None
                reason = "data_failures has a key or count that is not a short code and an integer"
                break
            failures[code] = value
    elif raw is not None:
        reason = "data_failures is not an object of counts"
    out = {"source": source, "at": at, "data_failures": failures}
    if at is None:
        out["at_reason"] = "at is missing or not a timestamp"
    if reason:
        out["data_failures_reason"] = reason
    return out


def pulse_health(doc, source):
    if not isinstance(doc, dict):
        return gap(source + " is not an object")
    updated = doc.get("updated_at")
    if not isinstance(updated, str) or parse_time(updated) is None:
        return {"source": source, "updated_at": None, "reason": "updated_at is missing or not a timestamp"}
    return {"source": source, "updated_at": updated, "reason": None}


def buzz_health(doc):
    source = "x_buzz.json"
    if not isinstance(doc, dict):
        return gap(source + " is not an object")
    asof = doc.get("asof")
    if not isinstance(asof, str) or parse_time(asof) is None:
        asof_value = None
        asof_reason = "asof is missing or not a timestamp"
    else:
        asof_value = asof
        asof_reason = None
    tokens = doc.get("tokens")
    if isinstance(tokens, list):
        count = measured(len(tokens), source + " tokens")
    else:
        count = gap("tokens is not a list")
    return {"source": source, "asof": asof_value, "asof_reason": asof_reason, "token_count": count}


def twin_problems(doc, name, cost_model):
    """Reject a twin file whose own date, cost model, or universe window does not match."""
    problems = []
    match = TWIN_NAME.fullmatch(name)
    file_date = match.group(1) if match else None
    if not file_date:
        problems.append("filename is not random_twin_YYYY-MM-DD.json")
    if doc.get("analysis") != "random_twin":
        problems.append("analysis is not random_twin")
    if not cost_model:
        problems.append("COST_MODEL was not read from solana-desk/desk/config.py")
    elif doc.get("cost_model") != cost_model:
        problems.append("cost_model is not %s" % cost_model)
    sample = doc.get("sample") if isinstance(doc.get("sample"), dict) else None
    post = None if sample is None else sample.get("post_v3")
    if isinstance(post, bool) or not isinstance(post, int):
        problems.append("sample.post_v3 is not an integer count of post-v3 closes")
    scans = doc.get("scans") if isinstance(doc.get("scans"), dict) else None
    if not isinstance(scans, dict) or not scans.get("first") or not scans.get("last") or not isinstance(scans.get("n"), int):
        problems.append("scans window (n, first, last) is missing, so the universe is not identified")
    last_t = scans.get("last_t") if isinstance(scans, dict) else None
    last_epoch = parse_time(last_t) if isinstance(last_t, str) else None
    if last_epoch is None:
        problems.append("scans.last_t is not a timestamp for the universe window")
    elif file_date and fmt_time(last_epoch)[:10] != file_date:
        problems.append("scans.last_t date does not match the filename date %s" % file_date)
    data_ref = doc.get("data_ref")
    if not isinstance(data_ref, str) or "solana-desk" not in data_ref:
        problems.append("data_ref is not the solana-desk universe")
    return problems


def random_twin(roots):
    """Latest reports/random_twin_*.json. The repo checkout is searched, not only --data.

    The 2026-11-02 file lives on main (reports/) and is not on desk-data. A sample
    built from this branch before that commit, with --data pointed at desk-data,
    therefore had neither copy.
    """
    found = []
    seen = set()
    for root, label in ((roots.data, "data"), (roots.repo, "repo")):
        pattern = os.path.join(root, "reports", "random_twin_*.json")
        for path in glob.glob(pattern):
            name = os.path.basename(path)
            if not TWIN_NAME.fullmatch(name):
                continue
            key = (name, os.path.abspath(path))
            if key in seen:
                continue
            seen.add(key)
            found.append((name, label, path))
        if roots.data == roots.repo:
            break
    if not found:
        roots._miss("reports/random_twin_*.json", "no reports/random_twin_*.json in the data checkout or the repo")
        return gap("no reports/random_twin_*.json in the data checkout or the repo")
    # Latest filename wins. The same name on the data checkout beats the repo copy.
    found.sort(key=lambda item: (item[0], 1 if item[1] == "data" else 0))
    name, label, path = found[-1]
    rel = os.path.join("reports", name)
    roots._used(rel, label, path)
    doc, err = load_json(path)
    if err:
        return gap(rel + " " + err)
    if not isinstance(doc, dict):
        return gap(rel + " is not an object")
    problems = twin_problems(doc, name, cost_model_name(roots))
    if problems:
        return {
            "source": rel,
            "root": label,
            "value": None,
            "reason": rel + " was not used: " + "; ".join(problems),
        }
    try:
        body = json.dumps(doc, sort_keys=True)
    except TypeError:
        return gap(rel + " is not JSON-serializable")
    if BANNED.search(body):
        return gap(rel + " failed the public-text check and was not copied")
    scans = doc.get("scans") or {}
    return {
        "source": rel,
        "root": label,
        "value": doc,
        "reason": None,
        "checked": {
            "date": TWIN_NAME.fullmatch(name).group(1),
            "cost_model": doc.get("cost_model"),
            "post_v3": (doc.get("sample") or {}).get("post_v3"),
            "universe": "solana-desk scans %s through %s" % (scans.get("first"), scans.get("last")),
            "data_ref": doc.get("data_ref"),
        },
    }


def desk_clock(positions, rows, health_doc):
    """Newest Solana desk timestamp. Pulse and buzz files are not the desk run."""
    candidates = []

    def add(epoch, source):
        if epoch is not None:
            candidates.append((epoch, source))

    if isinstance(positions, dict):
        add(parse_time(positions.get("last_run_ts")), "solana-desk/positions.json last_run_ts")
    if isinstance(health_doc, dict):
        add(parse_time(health_doc.get("last_run_utc")), "solana-desk/health.json last_run_utc")
        times = health_doc.get("run_times_utc")
        if isinstance(times, list):
            for value in times:
                add(parse_time(value), "solana-desk/health.json run_times_utc")
    if rows:
        latest = None
        for row in rows:
            epoch = parse_time(row.get("time"))
            if epoch is not None and (latest is None or epoch > latest):
                latest = epoch
        add(latest, "solana-desk/trades.csv time")
    if not candidates:
        return None, None
    candidates.sort()
    return candidates[-1]


def evidence_as_of(roots):
    """Newest timestamp among the evidence files. The winner's field is the source."""
    candidates = []

    def add(rel, field, value):
        epoch = parse_time(value)
        if epoch is None:
            return
        candidates.append((epoch, rel, field))

    health_path = roots.evidence("solana-desk/health.json")
    if health_path:
        doc, _err = load_json(health_path)
        if isinstance(doc, dict):
            add("solana-desk/health.json", "last_run_utc", doc.get("last_run_utc"))
            times = doc.get("run_times_utc")
            if isinstance(times, list):
                for value in times:
                    add("solana-desk/health.json", "run_times_utc", value)
    pos_path = roots.evidence("solana-desk/positions.json")
    if pos_path:
        doc, _err = load_json(pos_path)
        if isinstance(doc, dict):
            add("solana-desk/positions.json", "last_run_ts", doc.get("last_run_ts"))
    paper_path = roots.evidence("solana-desk/paper.json")
    if paper_path:
        doc, _err = load_json(paper_path)
        if isinstance(doc, dict):
            add("solana-desk/paper.json", "generated_at", doc.get("generated_at"))
    last_path = roots.evidence("solada-prefilter/last-run.json")
    if last_path:
        doc, _err = load_json(last_path)
        if isinstance(doc, dict):
            add("solada-prefilter/last-run.json", "at", doc.get("at"))
    for rel in ("solada/pulse.json", "nft/pulse.json"):
        path = roots.evidence(rel)
        if not path:
            continue
        doc, _err = load_json(path)
        if isinstance(doc, dict):
            add(rel, "updated_at", doc.get("updated_at"))
    buzz_path = roots.evidence("x_buzz.json")
    if buzz_path:
        doc, _err = load_json(buzz_path)
        if isinstance(doc, dict):
            add("x_buzz.json", "asof", doc.get("asof"))
    if not candidates:
        return None, gap("no evidence file had a readable timestamp")
    candidates.sort(key=lambda item: (item[0], item[1], item[2]))
    epoch, rel, field = candidates[-1]
    return fmt_time(epoch), measured(fmt_time(epoch), rel + " " + field)


def desk_papers(roots):
    path = roots.code("desks.json")
    if not path:
        return []
    doc, err = load_json(path)
    if err or not isinstance(doc, dict):
        return []
    rows = []
    for desk in doc.get("desks") or []:
        if not isinstance(desk, dict):
            continue
        for book in desk.get("books") or []:
            if isinstance(book, dict) and isinstance(book.get("paper"), str):
                rows.append((desk.get("id"), book.get("id"), book["paper"]))
    return rows


def build(repo, data, date, as_of=None):
    roots = Roots(repo, data)
    program, ticket_gap = load_exit_program(roots)
    trade_path = roots.evidence("solana-desk/trades.csv")
    if not trade_path:
        rows, trade_err = None, "absent"
    else:
        _header, rows, err = read_trades(trade_path)
        trade_err = err
        rows = rows or []
    pos_path = roots.evidence("solana-desk/positions.json")
    if not pos_path:
        positions, pos_err = None, "absent"
    else:
        positions, err = load_json(pos_path)
        pos_err = err if err or not isinstance(positions, dict) else None
        if err:
            positions = None
        elif not isinstance(positions, dict):
            pos_err = "is not an object"
            positions = None
    void = load_void(roots)
    model = cost_model_name(roots)
    closed = {}
    incomplete = {}
    if trade_err:
        closed = {book: [] for book in BOOKS}
        incomplete = {book: 0 for book in BOOKS}
    else:
        for book in BOOKS:
            closed[book], incomplete[book] = book_closes(rows, book)
    books = {
        book: solana_book(trade_err, closed[book], incomplete[book], positions, pos_err, book, program, void, model)
        for book in BOOKS
    }
    if trade_err or incomplete.get("F") or incomplete.get("R"):
        why = "solana-desk/trades.csv is missing or incomplete, so R-versus-F overlap is not counted"
        books["R"]["not_overlapping_f"] = mark_diagnostic(
            gap(why),
            "Diagnostic only. Not used by paper-book trading, frozen studies, or scoring.",
        )
    else:
        books["R"]["not_overlapping_f"] = not_overlapping_f(closed["F"], closed["R"], fallback_ticket(program))
    ledgers = []
    registered = []
    for _desk_id, book_id, rel in desk_papers(roots):
        path = roots.evidence(rel)
        if not path:
            ledgers.append({"id": book_id, "source": rel, "value": None, "reason": rel + " is missing"})
            continue
        doc, err = load_json(path)
        if err or not isinstance(doc, dict):
            ledgers.append({"id": book_id, "source": rel, "value": None, "reason": rel + " " + (err or "is not an object")})
            continue
        item = ledger_from_paper(doc, rel)
        item["id"] = public_code(str(book_id or "")) or book_id
        ledgers.append(item)
        registered.extend(registered_from_tests(doc, rel))
    log = tests_log(roots.code("solana-desk/specs/tests-log.csv"))
    health_path = roots.evidence("solana-desk/health.json")
    health_raw = None
    if not health_path:
        health = gap("solana-desk/health.json is missing")
    else:
        health_raw, err = load_json(health_path)
        health = gap("solana-desk/health.json " + err) if err else copy_health(health_raw)
        if err:
            health_raw = None
    last_path = roots.evidence("solada-prefilter/last-run.json")
    if not last_path:
        prefilter = gap("solada-prefilter/last-run.json is missing")
    else:
        doc, err = load_json(last_path)
        prefilter = gap("solada-prefilter/last-run.json " + err) if err else prefilter_health(doc)
    pulses = []
    for rel in ("solada/pulse.json", "nft/pulse.json"):
        path = roots.evidence(rel)
        if not path:
            pulses.append(gap(rel + " is missing"))
            continue
        doc, err = load_json(path)
        pulses.append(gap(rel + " " + err) if err else pulse_health(doc, rel))
    buzz_path = roots.evidence("x_buzz.json")
    if not buzz_path:
        buzz = gap("x_buzz.json is missing")
    else:
        doc, err = load_json(buzz_path)
        buzz = gap("x_buzz.json " + err) if err else buzz_health(doc)
    derived, derived_measured = evidence_as_of(roots)
    if as_of is not None:
        if parse_time(as_of) is None:
            as_of_field = gap("--as-of is not a timestamp")
        else:
            as_of_field = measured(fmt_time(parse_time(as_of)), "cli --as-of")
    else:
        as_of_field = derived_measured
    twin = random_twin(roots)
    if isinstance(twin, dict):
        twin["books_match"] = diagnostic_block(
            "twin-to-books match",
            lambda: twin_books_match(twin, closed, incomplete, trade_err, books, model),
        )
    desk_epoch, desk_source = desk_clock(positions, rows, health_raw)
    fresh = freshness(date, desk_epoch, desk_source)
    horizon = diagnostic_horizon(as_of)
    if isinstance(fresh, dict) and "stale" in fresh:
        fresh["solana_desk"] = {
            "stale": fresh.get("stale"),
            "reason": fresh.get("reason"),
            "as_of": fresh.get("desk_as_of"),
            "as_of_source": fresh.get("desk_as_of_source"),
            "diagnostic_only": True,
        }
        fresh["solada"] = diagnostic_block("Solada freshness", lambda: solada_freshness(roots, date, horizon))
        fresh["king"] = diagnostic_block("KING freshness", lambda: king_freshness(roots, date, horizon))
    # evidence() above records misses. Drop duplicate misses that were later found via the other root.
    roots.missing = [item for item in roots.missing if item["path"] not in roots.used]
    doc = {
        "schema_version": 1,
        "kind": "sightline_daily_status",
        "ai": False,
        "date": date if _date(date) else None,
        "date_reason": None if _date(date) else "report date is not YYYY-MM-DD",
        "as_of": as_of_field,
        "freshness": fresh,
        "checkpoints": checkpoints(roots, date),
        "books": books,
        "exit_program": program if program else ticket_gap,
        "ledgers": ledgers,
        "registered_tests": registered,
        "tests_log": log,
        "feed_health": {
            "solana_desk": health,
            "solada_prefilter": prefilter,
            "pulses": pulses,
            "x_buzz": buzz,
        },
        "random_twin": twin,
        "sources": roots.sources(),
    }
    if derived and as_of is None:
        doc["as_of"] = derived_measured
    return doc


def dumps(doc):
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def privacy_failure(text):
    return BANNED.search(text) is not None


def write_report(doc, out_dir, date):
    if not _date(date):
        raise SystemExit("report date must be YYYY-MM-DD")
    text = dumps(doc)
    if privacy_failure(text):
        raise SystemExit("daily status failed the public-text check and was not written")
    os.makedirs(out_dir, exist_ok=True)
    dated = os.path.join(out_dir, "daily_status_%s.json" % date)
    latest = os.path.join(out_dir, "daily_status_latest.json")
    for path in (dated, latest):
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    return dated, latest


def main(argv=None):
    parser = argparse.ArgumentParser(description="Write the Sightline daily status JSON from files already in the checkout.")
    parser.add_argument("--repo", default=os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
    parser.add_argument("--data", default=None, help="Evidence checkout. Defaults to --repo.")
    parser.add_argument("--out", default=None, help="Output directory. Defaults to <repo>/reports/status.")
    parser.add_argument("--date", default=None, help="Report date YYYY-MM-DD. Defaults to today UTC.")
    parser.add_argument("--as-of", dest="as_of", default=None, help="Override the evidence timestamp.")
    args = parser.parse_args(argv)
    date = args.date or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out = args.out or os.path.join(args.repo, "reports", "status")
    doc = build(args.repo, args.data, date, args.as_of)
    dated, latest = write_report(doc, out, date)
    print(dated)
    print(latest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
