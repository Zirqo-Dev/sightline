"""Logging-only passes for mints the v2 follow does not price.

B2 reads manifest mints this scan did not look up and that are not yet in v2
pools. B3 keeps reading v2 pools from 2 h to 24 h after first seen. B4 stores
a DexScreener last-trade quote when a B2 or B3 pair has null reserves. Those
quotes are indicative only. They are not a reserve price, not k, and they are
never written into pools[mint]["obs"].

Off unless SOLANA_DESK_COLLECT_EXT names a pass. Every pass also requires
v2log.enabled(). No env read and no file access at import time.

Caps (Rev 6): B2 at most 2 calls per scan, B3 at most 8, at most 10 calls per
scan and 480 per UTC day. The keyless DexScreener tokens route allows 300
requests per minute (reported). This desk stays under the caps above.

The working-tree size of data_dir/v2 is measured every scan. At or over
EXT_V2_STOP_BYTES, or when that size cannot be read, every pass stops.
Pools in flight lose the rest of their 24 h coverage.
"""
import json
import os
import stat
import time

from . import observe
from . import run as scanner
from . import v2log

# Named in the Rev 6 logging note. Raising it is a separate change.
EXT_V2_STOP_BYTES = 1_000_000_000
B2_CALL_CAP = 2
B3_CALL_CAP = 8
SCAN_CALL_CAP = 10
DAY_CALL_CAP = 480
BATCH = 30
B2_DEADLINE_S = 10.0
B3_DEADLINE_S = 20.0
HOOK_DEADLINE_S = 30.0
FLAG_MAX_LEN = 64
B3_MIN_AGE_S = 2 * 3600
B3_MAX_AGE_S = 24 * 3600
GONE_AFTER = 3

UNIVERSE = "universe-snaps"
LONG_FOLLOW = "long-follow"
EXT_RUN = "ext-run"
STATE_NAME = "ext-follow-state.json"

_VALID = frozenset({"b2", "b3", "b4"})
_KILL = frozenset({"", "0", "off"})
_ERRORS = frozenset({
    None,
    "no_pool",
    "no_liquidity",
    "reserves_incomplete",
    "reserves_negative",
    "log_failed",
    "lookup_failed",
    "pool_gone",
})
_PASS_KEYS = (
    "v", "type", "scan_id", "mint", "pool",
    "fetched_at_s", "t_s", "t",
    "sol", "token", "txns_h1", "error",
    "first_seen_s", "lag_s",
    "fallback_price_native", "fallback_price_usd", "fallback_dex_id", "fallback_src",
    "pool_changed", "absent_at",
)
_RUN_KEYS = (
    "v", "type", "scan_id", "t_s", "elapsed_s", "v2_bytes", "stopped",
    "b2_eligible", "b2_read", "b2_written",
    "b3_eligible", "b3_read", "b3_written",
    "b3_shape_fail", "b3_call_fail", "cap_left",
    "b4_fallback_present", "b4_fallback_absent",
    "flag_parse", "no_v2_header", "state_skip",
    "outcome", "error_class",
)


class DeadlineExceeded(Exception):
    """The hook clock was already past its deadline. Only the class name is logged."""


def _now_mono():
    """Deadline clock. Tests patch this; the scan keeps time.monotonic."""
    return time.monotonic()


def _read_flag():
    """(raw or None, read_failed). A read failure is not a token."""
    try:
        if "SOLANA_DESK_COLLECT_EXT" not in os.environ:
            return None, False
        return os.environ.get("SOLANA_DESK_COLLECT_EXT"), False
    except Exception:
        return None, True


def parse_flags(raw):
    """(passes, rejected).

    Unset, blank, 0, and off are all passes off and not a rejection.
    Any unknown token, a value made only of commas, a non-ASCII value,
    or a value longer than 64 characters turns every pass off and is rejected.
    """
    if raw is None:
        return set(), False
    if not isinstance(raw, str):
        return set(), True
    if len(raw) > FLAG_MAX_LEN:
        return set(), True
    if any(ord(ch) > 127 for ch in raw):
        return set(), True
    text = raw.strip().lower()
    if text in _KILL:
        return set(), False
    parts = [piece.strip().lower() for piece in text.split(",")]
    named = [part for part in parts if part]
    if not named:
        return set(), True
    passes = set()
    for part in named:
        if part not in _VALID:
            return set(), True
        passes.add(part)
    return passes, False


def _zero():
    return {
        "b2_eligible": 0, "b2_read": 0, "b2_written": 0,
        "b3_eligible": 0, "b3_read": 0, "b3_written": 0,
        "b3_shape_fail": 0, "b3_call_fail": 0, "cap_left": 0,
        "b4_fallback_present": 0, "b4_fallback_absent": 0,
    }


def _mint_ok(mint):
    return bool(scanner.solana_address(mint) and v2log.public_id(mint) == mint)


def _stamp(ts):
    if isinstance(ts, bool) or not isinstance(ts, (int, float)):
        return None
    try:
        return int(ts)
    except (TypeError, ValueError, OverflowError):
        return None


def _price(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (value != value or value in (float("inf"), float("-inf"))):
            return None
        return value
    if isinstance(value, str):
        text = value.strip()
        if not text or len(text) > 64 or any(ord(ch) > 127 for ch in text):
            return None
        try:
            num = float(text)
        except ValueError:
            return None
        if num != num or num in (float("inf"), float("-inf")):
            return None
        return num
    return None


def _dex_id(pair):
    if not isinstance(pair, dict):
        return None
    dex = pair.get("dexId")
    if not isinstance(dex, str):
        return None
    text = dex.strip()
    if not text or len(text) > 32:
        return None
    if any(ord(ch) < 32 or ord(ch) > 126 for ch in text):
        return None
    if "0" + "x" in text.lower():
        return None
    return text


def _error_name(value):
    if value in _ERRORS:
        return value
    return "lookup_failed"


def _is_429(exc):
    return getattr(exc, "code", None) == 429


def _fetch(get, url):
    """(doc, error). error is an exception or None. KeyboardInterrupt propagates."""
    try:
        return get(url, None), None
    except TypeError:
        try:
            return get(url), None
        except Exception as exc:
            return None, exc
    except Exception as exc:
        return None, exc


def _shape(doc):
    """ok, empty, or bad.

    A list, or a dict whose pairs value is a list, is a real response.
    An empty list is not a confirmed absence: the body carried no pairs
    to check. Anything else is a shape failure.
    """
    if isinstance(doc, list):
        if len(doc) == 0:
            return "empty"
        return "ok"
    if isinstance(doc, dict) and isinstance(doc.get("pairs"), list):
        return "ok"
    return "bad"


def _quote_liq(pair):
    liq = pair.get("liquidity") if isinstance(pair, dict) else None
    if not isinstance(liq, dict):
        return 0
    quote = liq.get("quote")
    if isinstance(quote, bool) or not isinstance(quote, (int, float)):
        return 0
    return quote


def _best_map(doc, mints):
    """Best SOL-quoted pair per mint. Missing mints map to None."""
    if isinstance(doc, dict):
        pairs = doc.get("pairs") or []
    elif isinstance(doc, list):
        pairs = doc
    else:
        pairs = []
    grouped = {mint: [] for mint in mints}
    for pair in pairs:
        if not isinstance(pair, dict) or pair.get("chainId") != "solana":
            continue
        quote = pair.get("quoteToken") or {}
        if not isinstance(quote, dict) or quote.get("address") != scanner.SOL:
            continue
        base = pair.get("baseToken") or {}
        addr = base.get("address") if isinstance(base, dict) else None
        if addr in grouped:
            grouped[addr].append(pair)
    return {
        mint: max(rows, key=_quote_liq, default=None)
        for mint, rows in grouped.items()
    }


def _chunks(items, size):
    step = max(1, int(size))
    for index in range(0, len(items), step):
        yield items[index:index + step]


def _v2_dir(data_dir):
    return os.path.join(data_dir, "v2")


def _iter_named(folder, prefix):
    if not os.path.isdir(folder):
        return
    try:
        names = sorted(os.listdir(folder))
    except OSError:
        return
    for name in names:
        if not name.startswith(prefix) or not name.endswith(".jsonl"):
            continue
        path = os.path.join(folder, name)
        try:
            fh = open(path, encoding="utf-8")
        except OSError:
            continue
        with fh:
            for line in fh:
                text = line.strip()
                if not text:
                    continue
                try:
                    row = json.loads(text)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    yield row


def _scan_rows(data_dir, run_id):
    """(header or None, this scan's candidates, first-seen map, mints v2 read)."""
    folder = _v2_dir(data_dir)
    header = None
    candidates = []
    first = {}
    looked = set()
    for row in _iter_named(folder, "manifest-"):
        kind = row.get("type")
        sid = row.get("scan_id")
        sid_s = None if sid is None else str(sid)
        if kind == "scan" and run_id is not None and sid_s == run_id:
            header = row
        if kind != "candidate":
            continue
        mint = row.get("mint")
        seen_at = _stamp(row.get("t_s"))
        if isinstance(mint, str) and seen_at is not None:
            prev = first.get(mint)
            if prev is None or seen_at < prev:
                first[mint] = seen_at
        if run_id is not None and sid_s == run_id:
            candidates.append(row)
            if row.get("pool_lookup") != "not_attempted" and isinstance(mint, str):
                looked.add(mint)
    if run_id is not None:
        for row in _iter_named(folder, "pool-snaps-"):
            if str(row.get("scan_id")) == run_id and isinstance(row.get("mint"), str):
                looked.add(row["mint"])
    return header, candidates, first, looked


def _measure(data_dir):
    """(byte count or None, stopped or None).

    Regular files only. Symlinks are not followed and not counted. A walk
    or stat error, including a permission error on a subdirectory, is
    size_unknown. A missing v2 directory is a known zero.
    """
    folder = _v2_dir(data_dir)
    if not os.path.lexists(folder):
        return 0, None
    if not os.path.isdir(folder):
        return None, "size_unknown"

    def onerror(err):
        raise err

    total = 0
    try:
        for root, _dirs, files in os.walk(folder, onerror=onerror, followlinks=False):
            for name in files:
                path = os.path.join(root, name)
                st = os.lstat(path)
                if stat.S_ISREG(st.st_mode):
                    total += st.st_size
    except OSError:
        return None, "size_unknown"
    if total >= EXT_V2_STOP_BYTES:
        return total, "size"
    return total, None


def _state_path(data_dir):
    return os.path.join(_v2_dir(data_dir), STATE_NAME)


def _entry_ok(entry):
    if not isinstance(entry, dict):
        return False
    stamps = entry.get("absent_at", [])
    if not isinstance(stamps, list):
        return False
    for item in stamps:
        if isinstance(item, bool) or not isinstance(item, (int, float)):
            return False
    if "gone" in entry and not isinstance(entry.get("gone"), bool):
        return False
    return True


def _load_state(data_dir):
    """(doc, corrupt). A missing file is a new state. A stray tmp is not read."""
    path = _state_path(data_dir)
    if not os.path.exists(path):
        return {"v": 1, "b2_read": {}, "b3": {}}, False
    try:
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
    except (OSError, ValueError):
        return None, True
    if not isinstance(doc, dict):
        return None, True
    b2 = doc.get("b2_read", {})
    b3 = doc.get("b3", {})
    if not isinstance(b2, dict) or not isinstance(b3, dict):
        return None, True
    if any(not _entry_ok(entry) for entry in b3.values()):
        return None, True
    doc.setdefault("v", 1)
    doc["b2_read"] = b2
    doc["b3"] = b3
    return doc, False


def _save_state(data_dir, doc):
    """Atomic replace. The same plain-text privacy check as save_seen."""
    folder = _v2_dir(data_dir)
    os.makedirs(folder, exist_ok=True)
    path = _state_path(data_dir)
    tmp = path + ".tmp"
    plain = v2log._plain(doc)
    text = json.dumps(plain, separators=(",", ":"), sort_keys=True)
    if v2log._PRIVACY_RE.search(text):
        raise ValueError("privacy")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.write("\n")
    os.replace(tmp, path)


def _day_calls(state, day):
    """How many group (b) calls are already logged for this UTC day.

    A non-numeric counter for today fails closed (treated as the cap).
    """
    if state.get("day") != day:
        return 0
    count = state.get("day_calls")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        return DAY_CALL_CAP
    return count


def _note_call(state, day):
    if state.get("day") != day:
        state["day"] = day
        state["day_calls"] = 0
    state["day_calls"] = int(state.get("day_calls") or 0) + 1


def _over(start, limit):
    return _now_mono() - start >= limit


def _fallback(pair):
    native = _price(pair.get("priceNative")) if isinstance(pair, dict) else None
    usd = _price(pair.get("priceUsd")) if isinstance(pair, dict) else None
    return {
        "fallback_price_native": native,
        "fallback_price_usd": usd,
        "fallback_dex_id": _dex_id(pair),
        "fallback_src": "dexscreener",
    }, native is not None or usd is not None


def _pass_row(kind, scan_id, mint, pool, fetched, sol, token, h1, error, extra):
    t_s = _stamp(fetched)
    row = {
        "v": 1,
        "type": kind,
        "scan_id": scan_id,
        "mint": mint,
        "pool": pool,
        "fetched_at_s": t_s,
        "t_s": t_s,
        "t": observe.iso(t_s) if t_s is not None else None,
        "sol": sol,
        "token": token,
        "txns_h1": h1,
        "error": _error_name(error),
    }
    if extra:
        row.update(extra)
    return {key: row[key] for key in _PASS_KEYS if key in row}


def _write_pass(data_dir, stem, row, fetched):
    v2log.append_jsonl(data_dir, stem, row, fetched if fetched is not None else time.time())


def _emit(data_dir, scan_id, started, now, counters, v2_bytes, stopped, **flags):
    elapsed = _now_mono() - started
    if elapsed < 0:
        elapsed = 0.0
    row = {
        "v": 1,
        "type": "ext_run",
        "scan_id": scan_id,
        "t_s": _stamp(now),
        "elapsed_s": round(elapsed, 3),
        "v2_bytes": v2_bytes,
        "stopped": stopped,
    }
    row.update(counters)
    for key, value in flags.items():
        if value:
            row[key] = value
    kept = {key: row[key] for key in _RUN_KEYS if key in row}
    v2log.append_jsonl(data_dir, EXT_RUN, kept, now if now is not None else time.time())


def _b2_mints(candidates, pools, already):
    out = []
    seen = set()
    pool_keys = pools if isinstance(pools, dict) else {}
    for row in candidates:
        mint = row.get("mint")
        if mint in seen or not _mint_ok(mint):
            continue
        if row.get("pool_lookup") != "not_attempted":
            continue
        if mint in pool_keys:
            continue
        if mint in already:
            continue
        seen.add(mint)
        out.append((mint, _stamp(row.get("t_s"))))
    return out


def _b3_mints(pools, looked, state, now):
    b3 = state.get("b3") if isinstance(state.get("b3"), dict) else {}
    ranked = []
    for mint, info in pools.items():
        if not _mint_ok(mint) or mint in looked or not isinstance(info, dict):
            continue
        t0 = info.get("t0_s")
        if isinstance(t0, bool) or not isinstance(t0, (int, float)):
            continue
        age = now - float(t0)
        if age < B3_MIN_AGE_S or age > B3_MAX_AGE_S:
            continue
        entry = b3.get(mint)
        if isinstance(entry, dict) and entry.get("gone") is True:
            continue
        ranked.append(mint)
    ranked.sort(key=v2log.mint_rank)
    return ranked


def _room(state, day, scan_calls, pass_calls, pass_cap):
    if scan_calls >= SCAN_CALL_CAP or pass_calls >= pass_cap:
        return False
    if _day_calls(state, day) >= DAY_CALL_CAP:
        return False
    return True


def _run_b2(data_dir, scan_id, mints, first, state, day, now_fn, get, flags, counters, hook_start, scan_calls):
    """Returns calls used. Marks a mint read only after a shape-valid body."""
    if not mints or "b2" not in flags or get is None:
        return scan_calls
    counters["b2_eligible"] = len(mints)
    already = state.setdefault("b2_read", {})
    pass_calls = 0
    started = _now_mono()
    budget = mints[:B2_CALL_CAP * BATCH]
    for batch in _chunks(budget, BATCH):
        if not _room(state, day, scan_calls, pass_calls, B2_CALL_CAP):
            break
        if _over(hook_start, HOOK_DEADLINE_S) or _over(started, B2_DEADLINE_S):
            break
        ids = [mint for mint, _seen in batch]
        url = f"{scanner.DEX}/tokens/v1/solana/{','.join(ids)}"
        doc, err = _fetch(get, url)
        fetched = now_fn()
        pass_calls += 1
        scan_calls += 1
        _note_call(state, day)
        counters["b2_read"] += len(ids)
        if err is not None or _shape(doc) != "ok":
            if err is not None and _is_429(err):
                break
            continue
        found = _best_map(doc, ids)
        for mint, row_seen in batch:
            pair = found.get(mint)
            extra = {}
            seen_at = first.get(mint)
            if seen_at is None:
                seen_at = row_seen
            fetched_s = _stamp(fetched)
            if seen_at is not None:
                extra["first_seen_s"] = seen_at
                extra["lag_s"] = 0 if fetched_s is None else max(0, fetched_s - seen_at)
            if isinstance(pair, dict):
                sol, token, _k, err_name = observe.snapshot_reserves(pair)
                h1 = v2log.txns_h1(pair)
                pool = v2log.public_id(observe.pool_addr(pair))
                error = _error_name(err_name)
                # Stored on the row. The ext-run ratio counts B3 rows only.
                if error is not None and "b4" in flags:
                    fields, _present = _fallback(pair)
                    extra.update(fields)
            else:
                sol = token = h1 = pool = None
                error = "no_pool"
            row = _pass_row("b2", scan_id, mint, pool, fetched, sol, token, h1, error, extra)
            _write_pass(data_dir, UNIVERSE, row, fetched)
            counters["b2_written"] += 1
            if fetched_s is not None:
                already[mint] = fetched_s
    return scan_calls


def _apply_absence(state, mint, fetched_s):
    """Returns True when this absence is the third and the mint is now gone."""
    b3 = state.setdefault("b3", {})
    entry = b3.get(mint)
    if not isinstance(entry, dict):
        entry = {"absent_at": [], "gone": False}
        b3[mint] = entry
    stamps = entry.get("absent_at")
    if not isinstance(stamps, list):
        stamps = []
    if fetched_s is not None:
        stamps = list(stamps) + [fetched_s]
    entry["absent_at"] = stamps
    if len(stamps) >= GONE_AFTER:
        entry["gone"] = True
        entry["absent_at"] = stamps[:GONE_AFTER]
        return True
    entry["gone"] = False
    return False


def _clear_absence(state, mint):
    b3 = state.get("b3")
    if isinstance(b3, dict):
        b3.pop(mint, None)


def _run_b3(data_dir, scan_id, mints, pools, state, day, now_fn, get, flags, counters, hook_start, scan_calls):
    counters["b3_eligible"] = len(mints)
    if not mints or "b3" not in flags or get is None:
        counters["cap_left"] = len(mints) if "b3" in flags else 0
        return scan_calls
    calls_left = min(B3_CALL_CAP, SCAN_CALL_CAP - scan_calls, DAY_CALL_CAP - _day_calls(state, day))
    if calls_left < 0:
        calls_left = 0
    chosen = mints[:calls_left * BATCH]
    counters["cap_left"] = len(mints) - len(chosen)
    pass_calls = 0
    started = _now_mono()
    sent = 0
    for batch in _chunks(chosen, BATCH):
        if not _room(state, day, scan_calls, pass_calls, B3_CALL_CAP):
            break
        if _over(hook_start, HOOK_DEADLINE_S) or _over(started, B3_DEADLINE_S):
            break
        url = f"{scanner.DEX}/tokens/v1/solana/{','.join(batch)}"
        doc, err = _fetch(get, url)
        fetched = now_fn()
        fetched_s = _stamp(fetched)
        pass_calls += 1
        scan_calls += 1
        sent += len(batch)
        _note_call(state, day)
        counters["b3_read"] += len(batch)
        if err is not None:
            counters["b3_call_fail"] += 1
            if _is_429(err):
                break
            continue
        kind = _shape(doc)
        if kind == "bad":
            counters["b3_shape_fail"] += 1
            counters["b3_call_fail"] += 1
            continue
        if kind == "empty":
            counters["b3_call_fail"] += 1
            continue
        found = _best_map(doc, batch)
        for mint in batch:
            info = pools.get(mint) if isinstance(pools.get(mint), dict) else {}
            prev_pool = v2log.public_id(info.get("pool")) if isinstance(info, dict) else None
            pair = found.get(mint)
            if not isinstance(pair, dict):
                gone = _apply_absence(state, mint, fetched_s)
                if gone:
                    entry = state.get("b3", {}).get(mint) or {}
                    extra = {"absent_at": list(entry.get("absent_at") or [])}
                    row = _pass_row(
                        "b3", scan_id, mint, prev_pool, fetched, None, None, None, "pool_gone", extra,
                    )
                else:
                    row = _pass_row(
                        "b3", scan_id, mint, prev_pool, fetched, None, None, None, "no_pool", None,
                    )
                _write_pass(data_dir, LONG_FOLLOW, row, fetched)
                counters["b3_written"] += 1
                continue
            _clear_absence(state, mint)
            sol, token, _k, err_name = observe.snapshot_reserves(pair)
            h1 = v2log.txns_h1(pair)
            pool = v2log.public_id(observe.pool_addr(pair))
            error = _error_name(err_name)
            extra = {}
            if pool and prev_pool and pool != prev_pool:
                extra["pool_changed"] = True
            if error is not None and "b4" in flags:
                fields, present = _fallback(pair)
                extra.update(fields)
                if present:
                    counters["b4_fallback_present"] += 1
                else:
                    counters["b4_fallback_absent"] += 1
            row = _pass_row("b3", scan_id, mint, pool, fetched, sol, token, h1, error, extra)
            _write_pass(data_dir, LONG_FOLLOW, row, fetched)
            counters["b3_written"] += 1
    # Pools left by the deadline or a 429 were inside `chosen` but not sent.
    counters["cap_left"] = len(mints) - sent
    return scan_calls


def _class_name(exc):
    """Exception class name only. No message, path, or value."""
    name = type(exc).__name__ if exc is not None else ""
    if not isinstance(name, str) or not name or len(name) > 40:
        return "Error"
    allowed = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_"
    if any(ch not in allowed for ch in name):
        return "Error"
    return name


def note_hook_error(data_dir, run_id, exc, now_fn=None):
    """One ext-run row for a hook failure. A failed write is ignored.

    Pass counters stay zero. The row stores the exception class name and
    not the message.
    """
    try:
        if now_fn is None:
            now_fn = time.time
        try:
            now = float(now_fn())
        except (TypeError, ValueError):
            now = time.time()
        row = {
            "v": 1,
            "type": "ext_run",
            "scan_id": None if run_id is None else str(run_id),
            "t_s": int(now),
            "elapsed_s": 0,
            "v2_bytes": None,
            "stopped": None,
            "outcome": "hook_error",
            "error_class": _class_name(exc),
        }
        row.update(_zero())
        v2log.append_jsonl(data_dir, EXT_RUN, row, now)
    except (Exception, SystemExit):
        return


def run(data_dir, run_id=None, now_fn=None, get=None):
    """One scan of the passes. Returns the counter dict, or None when the flag is off.

    Clean off (unset, blank, 0, off) writes nothing. A rejection, a missing
    v2 header, a size stop, or a corrupt ext state still writes one ext-run
    row and no pass rows. A deadline that is already spent, or an exception
    from the passes, writes one hook_error row with zero pass counters.
    """
    if now_fn is None:
        now_fn = time.time
    try:
        return _run_body(data_dir, run_id, now_fn, get)
    except (Exception, SystemExit) as exc:
        note_hook_error(data_dir, run_id, exc, now_fn=now_fn)
        return None


def _run_body(data_dir, run_id, now_fn, get):
    started = _now_mono()
    raw, read_err = _read_flag()
    if read_err:
        passes, rejected = set(), True
    else:
        passes, rejected = parse_flags(raw)
    if not passes and not rejected:
        return None
    if _over(started, HOOK_DEADLINE_S):
        note_hook_error(data_dir, run_id, DeadlineExceeded(), now_fn=now_fn)
        return None
    scan_id = None if run_id is None else str(run_id)
    try:
        now = float(now_fn())
    except (TypeError, ValueError):
        now = time.time()
    counters = _zero()
    if rejected:
        _emit(data_dir, scan_id, started, now, counters, None, None, flag_parse="rejected")
        return counters
    header, candidates, first, looked = _scan_rows(data_dir, scan_id)
    if header is None:
        v2_bytes, stopped = _measure(data_dir)
        _emit(
            data_dir, scan_id, started, now, counters, v2_bytes, stopped, no_v2_header=True,
        )
        return counters
    if not v2log.enabled():
        v2_bytes, stopped = _measure(data_dir)
        _emit(data_dir, scan_id, started, now, counters, v2_bytes, stopped)
        return counters
    v2_bytes, stopped = _measure(data_dir)
    if stopped:
        _emit(data_dir, scan_id, started, now, counters, v2_bytes, stopped)
        return counters
    state, bad_state = _load_state(data_dir)
    if bad_state:
        _emit(data_dir, scan_id, started, now, counters, v2_bytes, None, state_skip=1)
        return counters
    seen, seen_bad = v2log.load_seen(data_dir)
    pools = {}
    if seen_bad or not isinstance(seen, dict) or not isinstance(seen.get("pools"), dict):
        _emit(data_dir, scan_id, started, now, counters, v2_bytes, None)
        return counters
    pools = seen["pools"]
    day = time.strftime("%Y%m%d", time.gmtime(now))
    scan_calls = 0
    if "b2" in passes:
        wanted = _b2_mints(candidates, pools, state.get("b2_read") or {})
        scan_calls = _run_b2(
            data_dir, scan_id, wanted, first, state, day, now_fn, get, passes,
            counters, started, scan_calls,
        )
    if "b3" in passes:
        follow = _b3_mints(pools, looked, state, now)
        scan_calls = _run_b3(
            data_dir, scan_id, follow, pools, state, day, now_fn, get, passes,
            counters, started, scan_calls,
        )
    _save_state(data_dir, state)
    _emit(data_dir, scan_id, started, now, counters, v2_bytes, None)
    return counters
