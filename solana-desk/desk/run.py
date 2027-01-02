"""Scanner entry point (no AI, paper only). Usage:
    python -m desk.run --mode scan --data-dir PATH
Mode "scan" (default) only checks leads and logs tasks; it never fills.
Mode "fill" = scan + paper fill step (desk/fills.py); allowed only when config.FROZEN and FILL_READY.
Mode "auto" (workflow default) = fill when allowed, else scan.
Free public APIs only: DexScreener, RugCheck, Jupiter quote (optional free key in JUPITER_API_KEY).
"""
import argparse, json, os, re, sys, time, urllib.request, urllib.error
from . import config as C, skips, ledger, fills, observe, v2log

SOL = "So11111111111111111111111111111111111111112"
DEX = "https://api.dexscreener.com"
RUG = "https://api.rugcheck.xyz/v1/tokens/{}/report"
JUP_KEYED, JUP_LITE = "https://api.jup.ag/swap/v1/quote", "https://lite-api.jup.ag/swap/v1/quote"
# Bitcoin base58 alphabet. 0, O, I, and l are absent.
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX = {c: i for i, c in enumerate(_B58)}


def solana_address(text):
    """True when text is base58 for exactly 32 bytes.

    A Solana account address is 32 bytes. The alphabet and a 32-44 character
    shape are not enough: a string of 44 ones is base58 and decodes to 44
    zero bytes. This does not check that the point is on the ed25519 curve.
    Off-curve program addresses are still addresses.
    """
    if not isinstance(text, str) or not text or any(c not in _B58_INDEX for c in text):
        return False
    n = 0
    for c in text:
        n = n * 58 + _B58_INDEX[c]
    pad = 0
    for c in text:
        if c != "1":
            break
        pad += 1
    body = b"" if n == 0 else n.to_bytes((n.bit_length() + 7) // 8, "big")
    return len(b"\x00" * pad + body) == 32


# The privacy guard flags 0x and 40 hex digits. The tag names that shape only.
_OX40 = re.compile(r"^0[xX][0-9a-fA-F]{40}$")


def task_market(pair):
    """Symbol and SOL-side liquidity from the DexScreener pair already fetched.

    Logging only. A missing pair or a non-numeric quote leaves the cells blank.
    These cells are not a skip, entry, exit, or fill input.
    """
    if not isinstance(pair, dict):
        return "", ""
    base = pair.get("baseToken") if isinstance(pair.get("baseToken"), dict) else {}
    raw = base.get("symbol")
    symbol = raw.strip()[:32] if isinstance(raw, str) else ""
    # A spreadsheet treats a leading = + - or @ as a formula. Prefix those
    # symbols with an apostrophe so the cell stays text. Ordinary tickers are unchanged.
    if symbol[:1] in ("=", "+", "-", "@"):
        symbol = "'" + symbol
    liq = pair.get("liquidity") if isinstance(pair.get("liquidity"), dict) else {}
    quote = liq.get("quote")
    try:
        liquidity = "" if quote is None or quote == "" else str(float(quote))
    except (TypeError, ValueError):
        liquidity = ""
    if liquidity in ("nan", "inf", "-inf"):
        liquidity = ""
    return symbol, liquidity


def rejected_mint_tag(text):
    """Shape label for a tokenAddress that is not a Solana address.

    The raw string is not returned. A 0x prefix and 40 hex digits is
    invalid:0x40. Any other string is invalid:len<N>. Empty and non-strings
    are blank.
    """
    if not isinstance(text, str) or not text:
        return ""
    if _OX40.fullmatch(text):
        return "invalid:0x40"
    return "invalid:len%d" % len(text)


def _seen_for_log(seen):
    """Lead page for the v2 log. A rejected mint is its shape tag, not the raw string.

    The tag is not a Solana address, so the v2 log omits that row.
    """
    out = []
    for item in seen or []:
        try:
            mint, source = item
        except (TypeError, ValueError):
            out.append(item)
            continue
        if not solana_address(mint):
            mint = rejected_mint_tag(mint)
        out.append((mint, source))
    return out


RUNS_PER_DAY = 48  # every 30 min on GitHub Actions
SLOT_S = 1800

def max_gap_min(times):
    ts = [time.mktime(time.strptime(t, "%Y-%m-%dT%H:%M:%SZ")) for t in times]
    return round(max((b - a for a, b in zip(ts, ts[1:])), default=0) / 60, 1)

def http_json(url, headers=None, timeout=15):
    req = urllib.request.Request(url, headers={"User-Agent": "solana-paper-desk/1", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())

# One page from each source. The manifest records this list and these filters.
LEAD_PATHS = ("/token-profiles/latest/v1", "/token-boosts/latest/v1")
LEAD_PRE_FILTERS = (
    "chainId=solana",
    "tokenAddress non-empty",
    "dedupe by mint, first source wins",
)

def _lead_pages(get, n):
    """Lead list, plus every solana mint on those pages. Same HTTP as the old leads() call.
    The prefix of length n is the list the scan looks up. The tail is logged and not fetched.
    Page status and fetch time are for the manifest only.
    """
    selected, seen_rows, seen, pages = [], [], set(), []
    for path in LEAD_PATHS:
        source = path.split("/")[1]
        status = "ok"
        try:
            items = get(DEX + path)
        except Exception as exc:
            items = None
            status = "429" if getattr(exc, "code", None) == 429 else "failed"
        fetched = time.time()
        pages.append({
            "source": source, "path": path, "status": status,
            "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(fetched)),
            "fetched_at_s": int(fetched),
            "rows": len(items) if isinstance(items, list) else 0,
        })
        if items is None:
            continue
        for it in items or []:
            m = it.get("tokenAddress")
            if it.get("chainId") == "solana" and m and m not in seen:
                seen.add(m)
                seen_rows.append((m, source))
                if len(selected) < n:
                    selected.append((m, source))
    return selected, seen_rows, pages

def leads(get, n):
    selected, _seen, _pages = _lead_pages(get, n)
    return selected


def _follow_get(get, timeout):
    """Same transport as the scan, with a short timeout when the caller accepts it."""
    def one(url, headers=None):
        try:
            return get(url, headers, timeout=timeout)
        except TypeError:
            return get(url, headers)
    return one

def best_pair(get, mint):
    d = get(f"{DEX}/latest/dex/tokens/{mint}") or {}
    ps = [p for p in d.get("pairs") or [] if p.get("chainId") == "solana" and (p.get("quoteToken") or {}).get("address") == SOL]
    return max(ps, key=lambda p: (p.get("liquidity") or {}).get("quote", 0), default=None)

def best_pairs(get, mints):
    """Best SOL pair per mint from one DexScreener tokens/v1 call.

    Same choice as best_pair: Solana, quote is SOL, highest liquidity.quote.
    A mint missing from the response is None. The caller batches at most 30.
    """
    wanted = []
    for mint in mints or []:
        if mint and mint not in wanted:
            wanted.append(mint)
    if not wanted:
        return {}
    doc = get(f"{DEX}/tokens/v1/solana/{','.join(wanted)}")
    if isinstance(doc, dict):
        pairs = doc.get("pairs") or []
    elif isinstance(doc, list):
        pairs = doc
    else:
        pairs = []
    grouped = {mint: [] for mint in wanted}
    for pair in pairs:
        if not isinstance(pair, dict) or pair.get("chainId") != "solana":
            continue
        quote = pair.get("quoteToken") or {}
        if not isinstance(quote, dict) or quote.get("address") != SOL:
            continue
        base = pair.get("baseToken") or {}
        addr = base.get("address") if isinstance(base, dict) else None
        if addr in grouped:
            grouped[addr].append(pair)
    return {
        mint: max(ps, key=lambda p: (p.get("liquidity") or {}).get("quote", 0), default=None)
        for mint, ps in grouped.items()
    }

QUOTE_GAP_S = 1.2   # keyed free tier 429s after ~11 back-to-back calls (measured 2026-10-25)
RETRY_WAIT_S = 2.0
# RugCheck's unauthenticated limit is 1 request/second. The same 1.2s gap stays under it.
# "unable to generate report" (HTTP 400) and a timeout are the upstream report generator
# failing. Retry those up to twice. Other RugCheck errors are not retried.
# Extra time is capped for the whole run. A retry starts only when the remainder covers
# the gap plus one 15s call, so hung retries cannot grow with the lead count. 48s covers
# two full timeouts, or two fast retries on each lead of a 12-lead run. The first call
# on a lead is the normal fetch and is not charged.
RUG_UNAVAILABLE = "unable to generate report"
RUG_RETRY_ATTEMPTS = 2
RUG_RETRY_WAIT_S = QUOTE_GAP_S
RUG_CALL_TIMEOUT_S = 15
RUG_RETRY_BUDGET_S = 48.0
PROVIDER_SKIP_TYPE = "provider"
PROVIDER_SKIP_REASON = "provider_outage"

def quote(get, mint, key, sleep=time.sleep, input_mint=SOL, amount=None):
    """Returns quote dict; {} if Jupiter says there is no route; raises on other errors.
    One retry on HTTP 429/5xx. Default: buy quote for the ticket; fills use input_mint=mint to price a sell."""
    out = SOL if input_mint != SOL else mint
    amt = int(C.TICKET_SOL * 1e9) if amount is None else int(amount)
    q = f"?inputMint={input_mint}&outputMint={out}&amount={amt}&slippageBps=300"
    url, hdr = (JUP_KEYED + q, {"x-api-key": key}) if key else (JUP_LITE + q, None)
    for attempt in (0, 1):
        try:
            return get(url, hdr) if hdr else get(url)
        except urllib.error.HTTPError as e:
            route, text = _consume_http_error(e)
            if e.code == 400 and route:
                return {}  # real "no route" -> execution skip, not a data failure
            e.sightline_body = text
            if attempt == 0 and (e.code == 429 or e.code >= 500):
                sleep(RETRY_WAIT_S); continue
            raise

ERR_NAMES = {"dex": "dexscreener", "rug": "rugcheck", "jup": "jupiter"}

_BODY_MAX = 65536
_DETAIL_MAX = 300
_ROUTE_MARKERS = (b"NO_ROUTE", b"COULD_NOT_FIND")
# Machine codes only. Free-text messages are never stored.
_ERROR_ENUM = {
    "TOKEN_NOT_TRADABLE": "token_not_tradable",
    "NO_ROUTES_FOUND": "no_routes_found",
    "COULD_NOT_FIND_ANY_ROUTE": "could_not_find_any_route",
}
_STRUCT_KEYS = frozenset(("errorCode", "code", "error", "message", "msg"))
_HOSTILE = re.compile(
    r"(https?://|www\.|authorization|x-api-key|\bbearer\b|ghp_|ghs_|github_pat_|stake1|addr1|BEGIN |PRIVATE KEY|@|0x[0-9A-Fa-f])",
    re.I,
)
_LONG_SECRET = re.compile(
    r"[1-9A-HJ-NP-Za-km-z]{32,}|[0-9A-Fa-f]{32,}"
)
_SKIP_REASON = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_ENDPOINTS = {"rug": "rugcheck_report", "jup": "jupiter_quote"}


def _consume_http_error(exc):
    """Return (no_route, log_text).

    The no-route markers are detected across the whole body, including past the
    logging cap. log_text is the UTF-8 body only when it fits the cap. A larger
    or non-UTF-8 body is not returned. The first 256 bytes are kept on
    exc.sightline_prefix so an oversized body can be checked at its start.
    """
    phrase = RUG_UNAVAILABLE.encode("ascii")
    marker = False
    buf = bytearray()
    prefix = bytearray()
    total = 0
    carry = b""
    tail = max(len(b"COULD_NOT_FIND") - 1, len(phrase) - 1)
    try:
        while True:
            part = exc.read(8192)
            if not part:
                break
            if not isinstance(part, (bytes, bytearray)):
                return False, None
            part = bytes(part)
            window = carry + part
            upper = window.upper()
            if any(needle in upper for needle in _ROUTE_MARKERS):
                marker = True
            if len(prefix) < 256:
                prefix.extend(part[:256 - len(prefix)])
            total += len(part)
            if buf is not None and total <= _BODY_MAX:
                buf.extend(part)
            else:
                buf = None
            carry = window[-tail:]
    except Exception:
        return False, None
    exc.sightline_prefix = bytes(prefix)
    if buf is None:
        return marker, None
    try:
        return marker, bytes(buf).decode("utf-8")
    except UnicodeError:
        return marker, None


def _poison_text(text):
    """True when a decoded string is not safe to treat as an error document."""
    if any(ord(c) > 126 for c in text):
        return True
    if _HOSTILE.search(text) or _LONG_SECRET.search(text):
        return True
    return False


def sanitize_error_body(text):
    """Map a known error code, or return empty.

    json.loads runs first, so unicode escapes are decoded before the check.
    Unknown keys, nested values, and poison in any field reject the body.
    Message text is never copied.
    """
    if not isinstance(text, str) or not text.strip():
        return ""
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        return ""
    if not isinstance(doc, dict) or not doc:
        return ""
    decoded = []
    for key, val in doc.items():
        if not isinstance(key, str) or key not in _STRUCT_KEYS or not isinstance(val, str):
            return ""
        decoded.append(key)
        decoded.append(val)
    if any(_poison_text(item) for item in decoded):
        return ""
    code = None
    for key in ("errorCode", "code", "error"):
        if key in doc:
            code = doc[key]
            break
    mapped = _ERROR_ENUM.get(code)
    if not mapped or len(mapped) > _DETAIL_MAX:
        return ""
    return mapped


class RugReportUnavailable(Exception):
    """A 200 body whose error is the upstream report failure. The message is fixed."""

    def __init__(self, body):
        super().__init__("rugcheck report unavailable")
        self.sightline_body = body if isinstance(body, str) else ""
        self.sightline_saw_unavailable = RUG_UNAVAILABLE in self.sightline_body


def fetch_fail_code(exc):
    """Short token for one failed fetch. Log only: skips.classify does not read it.

    429, 5xx, timeout, conn, parse, report. Any other HTTP status is its number.
    Anything else is error. The exception text is not kept.
    """
    if isinstance(exc, RugReportUnavailable):
        return "report"
    if isinstance(exc, urllib.error.HTTPError):
        code = getattr(exc, "code", None)
        if code == 429:
            return "429"
        if isinstance(code, int) and 500 <= code <= 599:
            return "5xx"
        if isinstance(code, int):
            return str(code)
        return "http"
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, urllib.error.URLError):
        if isinstance(getattr(exc, "reason", None), TimeoutError):
            return "timeout"
        return "conn"
    if isinstance(exc, (json.JSONDecodeError, UnicodeError)):
        return "parse"
    if isinstance(exc, (ConnectionError, OSError)):
        return "conn"
    return "error"

def _error_text(exc):
    if not isinstance(exc, urllib.error.HTTPError) or getattr(exc, "code", None) == 200:
        return None
    if hasattr(exc, "sightline_body"):
        return exc.sightline_body
    _route, text = _consume_http_error(exc)
    return text


def _fail_reason(label, exc):
    base = ERR_NAMES[label] + ":" + fetch_fail_code(exc)
    endpoint = _ENDPOINTS.get(label)
    if not endpoint or not isinstance(exc, urllib.error.HTTPError):
        return base
    detail = sanitize_error_body(_error_text(exc))
    out = base + ";endpoint:" + endpoint
    if detail:
        out += ";detail:" + detail
    return out


def _skip_fail_reason(reason):
    """Non-empty log for a skip that was not a fetch error. Not a source token."""
    if _SKIP_REASON.fullmatch(reason or ""):
        return "skip:" + reason
    return "skip:unknown"


SNIPPET_MAX = 80


def safe_snippet(text, saw):
    """Short confirmation of a RugCheck failure. Poison and oversized bodies are not copied.

    The known upstream error is stored as one fixed JSON object, not the raw body.
    """
    if isinstance(text, str):
        text = text.replace("\x00", "")
    else:
        text = ""
    if saw or (text and RUG_UNAVAILABLE in text):
        return '{"error":"%s"}' % RUG_UNAVAILABLE
    if text and len(text) <= SNIPPET_MAX and ";" not in text and not _poison_text(text):
        return text
    if text and not _poison_text(text[:SNIPPET_MAX]):
        flat = text[:SNIPPET_MAX].replace(";", ",").replace("\n", " ").replace("\r", " ")
        if flat and not _poison_text(flat):
            return flat
    return "redacted" if text else ""


class RugRetryBudget:
    """Seconds of extra RugCheck retry time left in this run, plus this run's retry log."""

    def __init__(self, seconds):
        self.left = float(seconds)
        self.retries = 0
        self.recovered = 0
        self.exhausted = 0
        self.lead_retries = 0
        self.lead_recovered = False
        self.lead_exhausted = False
        self.snippet = ""

    def charge(self, seconds):
        self.left = max(0.0, self.left - max(0.0, float(seconds)))

    def can_retry(self):
        return self.left + 1e-9 >= RUG_RETRY_WAIT_S + RUG_CALL_TIMEOUT_S

    def begin_lead(self):
        self.lead_retries = 0
        self.lead_recovered = False
        self.lead_exhausted = False
        self.snippet = ""

    def note_retry(self):
        self.retries += 1
        self.lead_retries += 1

    def note_recovered(self):
        self.recovered += 1
        self.lead_recovered = True

    def note_exhausted(self):
        self.exhausted += 1
        self.lead_exhausted = True

    def note_body(self, exc):
        if isinstance(exc, urllib.error.HTTPError) and not hasattr(exc, "sightline_body"):
            _route, text = _consume_http_error(exc)
            exc.sightline_body = text
        if not _body_is_report_outage(exc):
            return
        self.snippet = '{"error":"%s"}' % RUG_UNAVAILABLE

    def lead_log(self):
        extra = []
        if self.lead_retries:
            extra.append("retries:%d" % self.lead_retries)
        if self.lead_recovered:
            extra.append("recovered:1")
        if self.lead_exhausted:
            extra.append("budget:1")
        if self.snippet:
            extra.append("snippet:" + self.snippet)
        return extra


def _report_unavailable(text):
    """True only for the exact upstream error object. The message is not stored."""
    if not isinstance(text, str) or not text.strip():
        return False
    try:
        doc = json.loads(text)
    except json.JSONDecodeError:
        return False
    if not isinstance(doc, dict):
        return False
    err = doc.get("error")
    return isinstance(err, str) and err == RUG_UNAVAILABLE


def _payload_unavailable(doc):
    """True when a parsed body has error equal to the upstream report failure."""
    return isinstance(doc, dict) and isinstance(doc.get("error"), str) and doc.get("error") == RUG_UNAVAILABLE


def _starts_with_known_error(raw):
    """True only when an unparsed body begins with the known report error."""
    if isinstance(raw, str):
        raw = raw.encode("utf-8", "replace")
    if not isinstance(raw, (bytes, bytearray)) or not raw:
        return False
    raw = bytes(raw).lstrip(b" \t\r\n")
    value = RUG_UNAVAILABLE.encode("ascii")
    for key in (b'{"error":"', b'{"error": "'):
        head = key + value
        if raw.startswith(head):
            return raw[len(head):len(head) + 1] in (b'"', b"")
    return raw.startswith(value)


def _body_is_report_outage(exc):
    """Parsed JSON must have that exact error field. Anything else counts only if it starts with the known error."""
    if isinstance(exc, RugReportUnavailable):
        return True
    text = getattr(exc, "sightline_body", None)
    if isinstance(text, str) and text.strip():
        try:
            doc = json.loads(text)
        except json.JSONDecodeError:
            return _starts_with_known_error(text)
        if isinstance(doc, dict):
            return _payload_unavailable(doc)
        return False
    return _starts_with_known_error(getattr(exc, "sightline_prefix", b""))


def rug_provider_outage(exc):
    """Upstream report failure: that exact error, a body that starts with it, or a timeout.

    A different JSON error, or an HTML body, stays a data failure and is not retried.
    """
    if isinstance(exc, RugReportUnavailable):
        return True
    if fetch_fail_code(exc) == "timeout":
        return True
    if not isinstance(exc, urllib.error.HTTPError) or getattr(exc, "code", None) != 400:
        return False
    if not hasattr(exc, "sightline_body"):
        _route, text = _consume_http_error(exc)
        exc.sightline_body = text
    return _body_is_report_outage(exc)


def rug_report(get, mint, sleep, budget, retry=True):
    """RugCheck report for one mint. A real report is returned with no retry.

    When retry is set, an upstream 400, a 200 error body, or a timeout is tried
    again while attempts and budget remain. The gap is RUG_RETRY_WAIT_S. The last
    error is raised when the report is still missing. budget records retries, a
    recovery, and a budget stop. retry is false before 2026-12-01T00:00:00Z, so
    that period stays one call, the same as the old scan.
    """
    url = RUG.format(mint)
    budget.begin_lead()
    last = None
    attempts = (RUG_RETRY_ATTEMPTS + 1) if retry else 1
    for attempt in range(attempts):
        started = None
        if attempt:
            if not budget.can_retry():
                budget.note_exhausted()
                break
            sleep(RUG_RETRY_WAIT_S)
            budget.note_retry()
            started = time.monotonic()
        try:
            doc = get(url)
        except Exception as exc:
            last = exc
            if started is not None:
                budget.charge(RUG_RETRY_WAIT_S + (time.monotonic() - started))
            budget.note_body(exc)
            if not rug_provider_outage(exc):
                raise
            continue
        if _payload_unavailable(doc):
            exc = RugReportUnavailable(json.dumps({"error": RUG_UNAVAILABLE}, separators=(",", ":")))
            last = exc
            if started is not None:
                budget.charge(RUG_RETRY_WAIT_S + (time.monotonic() - started))
            budget.note_body(exc)
            continue
        if started is not None:
            budget.charge(RUG_RETRY_WAIT_S + (time.monotonic() - started))
            budget.note_recovered()
        return doc
    raise last


WOULD_NAME = "rugger_would_veto.json"
WOULD_NOTE = (
    "Log only. A known rugger or a wallet they funded would have been vetoed. "
    "This file does not change entries, exits, skips, or books. Rugger ids are r- hashes, not w- dev tags. "
    "buy_signal is false. The Solana desk has no LP-pull or dump event; the feed is RugCheck rugged."
)


def _rugger():
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    if root not in sys.path:
        sys.path.insert(0, root)
    import rugger_blacklist as RB
    return RB


def _rugger_cfg(path=None):
    """Exclusion hashes from solana-desk/rugger.json. Not the frozen v6.5 config."""
    path = path or os.path.join(os.path.dirname(__file__), "..", "rugger.json")
    raw = []
    try:
        with open(path) as fh:
            doc = json.load(fh)
        if isinstance(doc, dict) and isinstance(doc.get("exclusion_sha256"), list):
            raw = doc["exclusion_sha256"]
    except (OSError, ValueError):
        raw = []
    return {"rugger_blacklist": {
        "hops": 1, "sibling": False, "shared_funder_min": 25,
        "exclusion_sha256": [
            h for h in raw
            if isinstance(h, str) and len(h) == 64 and all(c in "0123456789abcdef" for c in h)
        ],
    }}


def rugger_book(cache_dir, data_dir, prior=None):
    """Private book. No cache dir keeps this run in memory and writes no wallet file."""
    RB = _rugger()
    cfg = _rugger_cfg()
    if not cache_dir:
        return RB.Book(RB.MemoryStore(None), RB.settings_from(cfg), exclusion_sha=RB.exclusion_sha256(cfg))
    return RB.open_book(cache_dir, data_dir, cfg, prior=prior, desk="solana")


def observe_rugger(book, rc, mint, now, launch_s=None, owners=None):
    """Record RugCheck rugged, then judge. Returns public verdicts only. Does not skip.

    An owner w- id is dropped and not stored. This desk does not discover funding hops.
    """
    if book is None or not isinstance(rc, dict):
        return []
    RB = _rugger()
    creator = rc.get("creator")
    if not isinstance(creator, str) or not creator or not isinstance(mint, str) or not mint:
        return []
    if owners and (RB.public_id(creator) in owners or RB.unsalted_id(creator) in owners):
        return []
    at = RB.iso(now)
    if rc.get("rugged") is True:
        book.note_evidence(creator, "solana", "rugcheck_rugged", mint, at)
    return book.judge(creator, mint, now, launch_s=launch_s)


def _public_would(mint, verdict):
    row = {
        "mint": mint,
        "code": verdict.get("code"),
        "evidence_tags": sorted(verdict.get("tags") or []),
    }
    if verdict.get("rugger_id"):
        row["rugger_id"] = verdict["rugger_id"]
    if verdict.get("code") in ("known_rugger_funded", "known_rugger_sibling"):
        if verdict.get("wallet_id"):
            row["wallet_id"] = verdict["wallet_id"]
        row["hop"] = verdict.get("hop")
    if not _rugger().pepper_ready():
        _rugger().warn_no_pepper()
    return row


def _would_ok(doc):
    """True when the public log has no raw wallet field. Does not print values."""
    if not isinstance(doc, dict) or doc.get("buy_signal") is not False or doc.get("mode") != "log_only":
        return False
    if doc.get("desk") != "solana" or doc.get("schema_version") != 1:
        return False
    rows = doc.get("rows")
    if not isinstance(rows, list):
        return False
    banned = {"wallet", "stake", "address", "creator", "funder", "funded", "launcherAddress"}
    id_re = _rugger()._ID_RE
    tags = set(_rugger().TAGS)

    def walk(node):
        if isinstance(node, dict):
            if banned & set(node):
                return False
            return all(walk(v) for v in node.values())
        if isinstance(node, list):
            return all(walk(v) for v in node)
        if isinstance(node, str) and (_rugger()._STAKE_RE.search(node) or _rugger()._ADDR_RE.search(node)):
            return False
        return True

    if not walk(doc):
        return False
    for row in rows:
        if not isinstance(row, dict):
            return False
        code = row.get("code")
        keys = set(row)
        if code == "known_rugger":
            if keys - {"mint", "code", "rugger_id", "evidence_tags"}:
                return False
        elif code in ("known_rugger_funded", "known_rugger_sibling"):
            if keys - {"mint", "code", "rugger_id", "wallet_id", "evidence_tags", "hop"} or "hop" not in keys:
                return False
            hop = row.get("hop")
            if isinstance(hop, bool) or not isinstance(hop, int) or not 1 <= hop <= 8:
                return False
            if "wallet_id" in row and not id_re.fullmatch(row.get("wallet_id") or ""):
                return False
        else:
            return False
        if not isinstance(row.get("mint"), str) or not row["mint"] or len(row["mint"]) > 64:
            return False
        if "rugger_id" in row and not id_re.fullmatch(row.get("rugger_id") or ""):
            return False
        ev = row.get("evidence_tags")
        if not isinstance(ev, list) or not ev or any(t not in tags for t in ev):
            return False
    return True


def write_would(data_dir, fresh, now):
    """Append this run's would-veto rows. Hashes only. A bad document is not written."""
    if not fresh:
        return False
    RB = _rugger()
    path = os.path.join(data_dir, WOULD_NAME)
    prev = []
    if os.path.exists(path):
        try:
            old = json.load(open(path))
            if isinstance(old, dict) and isinstance(old.get("rows"), list):
                prev = [r for r in old["rows"] if isinstance(r, dict)]
        except (OSError, ValueError):
            prev = []
    seen = set()
    rows = []
    for row in prev + fresh:
        key = (row.get("mint"), row.get("code"), row.get("rugger_id"), row.get("wallet_id"), row.get("hop"))
        if key in seen:
            continue
        seen.add(key)
        rows.append(row)
    doc = {
        "schema_version": 1, "desk": "solana", "mode": "log_only", "buy_signal": False,
        "note": WOULD_NOTE, "at": RB.iso(now), "rows": rows[-200:],
    }
    if not _would_ok(doc):
        print("rugger log: not written (public check)", file=sys.stderr)
        return False
    with open(path, "w") as fh:
        json.dump(doc, fh, indent=1)
        fh.write("\n")
    return True

FILL_READY = True  # fill step built (desk/fills.py); paper only

def mode_allowed(mode):
    return mode == "scan" or (mode == "fill" and C.FROZEN and FILL_READY)

def load_state(d, day):
    p = os.path.join(d, "state.json")
    try: s = json.load(open(p))
    except Exception: s = {}
    if s.get("day") != day: s = dict(day=day, runs=0, checks=0, errors=0, data_failures=0)
    return s

def _touch_cache(cache_dir, data_dir):
    """Keep the cache directory saveable without creating an empty blacklist.

    An empty rugger-blacklist.json would look like a hit and replace a missed restore.
    .keep has no wallets. data_dir is unused; the file is never written there.
    """
    if not cache_dir:
        return
    try:
        RB = _rugger()
        if data_dir and (RB._inside(cache_dir, data_dir) or os.path.abspath(cache_dir) == os.path.abspath(data_dir)):
            return
        os.makedirs(cache_dir, exist_ok=True)
        keep = os.path.join(cache_dir, ".keep")
        if not os.path.exists(keep):
            with open(keep, "a"):
                pass
    except Exception as e:
        print(f"rugger log: skipped ({type(e).__name__})", file=sys.stderr)


RUGGER_BUDGET_S = 5.0


def scan(data_dir, get=http_json, key=None, now=None, mode="scan", sleep=None, cache_dir=None, *, v2_log=None):
    # Set only by a same-slot re-dispatch. Unset on the scheduled scan. Honored
    # only while now is still inside that 30-minute window; otherwise no write.
    _pin = os.environ.get("SOLANA_DESK_SLOT_EPOCH", "").strip()
    if _pin:
        _pin_i = int(_pin)
        _cur = time.time() if now is None else float(now)
        if _pin_i % SLOT_S or not (_pin_i <= _cur < _pin_i + SLOT_S):
            print("redispatch window closed; nothing to do")
            return {"duplicate": True}
        now = _cur
    _touch_cache(cache_dir, data_dir)
    now = now or time.time(); day = time.strftime("%Y-%m-%d", time.gmtime(now))
    os.makedirs(data_dir, exist_ok=True)
    slot = int(now) // SLOT_S * SLOT_S  # idempotency: one scan per 30-min slot
    run_id = time.strftime("%Y%m%dT%H%M", time.gmtime(slot)); seed = slot // 60
    st = load_state(data_dir, day); notes = []
    st.setdefault("run_times", [])
    if run_id in st.setdefault("slots", []):
        h = json.load(open(os.path.join(data_dir, "health.json")))
        h["last_skipped_duplicate_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))
        with open(os.path.join(data_dir, "health.json"), "w") as f: json.dump(h, f, indent=1)
        h["duplicate"] = True; return h
    if not key: notes.append("JUPITER_API_KEY missing: using keyless lite-api")
    ls, seen_mints, source_pages = _lead_pages(get, C.LEADS_PER_RUN)
    if not ls: notes.append("no leads (DexScreener empty or unreachable)")
    if sleep is None: sleep = time.sleep if get is http_json else (lambda s: None)
    st.setdefault("eligibility_skips", 0)
    st.setdefault("provider_outages", 0)
    st.setdefault("rug_retries", 0)
    st.setdefault("rug_recovered", 0)
    st.setdefault("rug_retry_budget_exhausted", 0)
    prior_retries = st["rug_retries"]
    prior_recovered = st["rug_recovered"]
    prior_exhausted = st["rug_retry_budget_exhausted"]
    run_leads = []
    run_outages = 0
    rug_budget = RugRetryBudget(RUG_RETRY_BUDGET_S)
    prior = None
    try:
        prior = _rugger().read_prior(os.path.join(data_dir, "health.json"))
    except Exception:
        prior = None
    try:
        book = rugger_book(cache_dir, data_dir, prior=prior)
        owners = _rugger().owner_ids(os.environ.get("PRIVACY_GUARD_PATTERNS", ""))
    except Exception as e:
        print(f"rugger log: skipped ({type(e).__name__})", file=sys.stderr)
        book = None
        owners = set()
    would = []
    rugger_spent = 0.0
    rugger_stopped = False
    v2_on = v2log.enabled(v2_log)
    v2_fetched = []
    v2_errors = 0
    for i, mint in enumerate(m for m, _ in ls):
        src = ls[i][1]
        # Fail closed before DexScreener, RugCheck, or Jupiter. An address that
        # is not 32 bytes is unknown, not a pass, and not an HTTP status.
        # The cell is a shape tag. The raw tokenAddress is not stored.
        if not solana_address(mint):
            label = rejected_mint_tag(mint)
            st["checks"] += 1
            st["data_failures"] += 1
            run_leads.append(dict(mint=label, stype="data", reason="invalid_mint", quote=None, pair=None))
            ledger.task(data_dir, dict(
                time=int(now), run_id=run_id, agent="scanner", task="scan", mint=label, book="",
                result="skip", skip_type="data", reason="invalid_mint", source=src,
                check_delay_s=0, cfg_version=C.CFG_VERSION, seed=seed, error_src="",
                fail_reason=_skip_fail_reason("invalid_mint"), symbol="", liquidity="",
            ))
            continue
        if i: sleep(QUOTE_GAP_S)  # pace Jupiter (and RugCheck) instead of bursting 12 calls
        t0 = time.time(); errs = set(); reasons = []
        try: pair = best_pair(get, mint)
        except Exception as e: pair = None; errs.add("dex"); reasons.append(_fail_reason("dex", e))
        pair_at = time.time()
        provider = False
        try:
            rc = rug_report(get, mint, sleep, rug_budget, retry=fills.void_rule_active(now))
        except Exception as e:
            rc = None
            errs.add("rug")
            reasons.append(_fail_reason("rug", e))
            provider = rug_provider_outage(e)
            rug_budget.note_body(e)
        rug_at = time.time()
        try: q = quote(get, mint, key, sleep)
        except Exception as e: q = None; errs.add("jup"); reasons.append(_fail_reason("jup", e))
        stype, reason = skips.classify(pair, rc, q, now, errs)
        # Count only a lead whose skip is the provider outage. A RugCheck miss that
        # stays a data failure because DexScreener or Jupiter also failed is not one.
        # Before 2026-12-01T00:00:00Z this stays a data failure, the same as the old void rule.
        if provider and rc is None and errs == {"rug"} and fills.void_rule_active(now):
            stype, reason = PROVIDER_SKIP_TYPE, PROVIDER_SKIP_REASON
            st["provider_outages"] += 1
            run_outages += 1
        err = bool(errs)
        st["checks"] += 1; st["errors"] += int(err); st["data_failures"] += int(stype == "data")
        st["eligibility_skips"] += int(stype == "eligibility")
        run_leads.append(dict(mint=mint, stype=stype, reason=reason, quote=q, pair=pair))
        fail_cell = ";".join(sorted(reasons))
        extra = rug_budget.lead_log()
        if extra:
            fail_cell = ";".join([part for part in [fail_cell] + extra if part])
        if stype and not fail_cell:
            fail_cell = _skip_fail_reason(reason)
        symbol, liquidity = task_market(pair)
        ledger.task(data_dir, dict(time=int(now), run_id=run_id, agent="scanner", task="scan", mint=mint, book="",
                    result="pass" if stype is None else "skip", skip_type=stype or "", reason=reason or "",
                    source=src, check_delay_s=round(time.time() - t0, 2), cfg_version=C.CFG_VERSION, seed=seed,
                    error_src=";".join(sorted(ERR_NAMES[e] for e in errs)),
                    fail_reason=fail_cell, symbol=symbol, liquidity=liquidity))
        # Log-only. stype, reason, and run_leads are already fixed. Fills do not read this.
        # The 5s budget is time inside this hook only. Quote pacing and HTTP are not counted.
        hook_t0 = time.monotonic()
        try:
            if book is not None and not rugger_stopped:
                if rugger_spent > RUGGER_BUDGET_S:
                    rugger_stopped = True
                    print("::warning::rugger log: 5s budget spent")
                else:
                    launch_s = None
                    created = pair.get("pairCreatedAt") if isinstance(pair, dict) else None
                    if isinstance(created, (int, float)) and not isinstance(created, bool) and created > 0:
                        launch_s = float(created) / 1000.0
                    for verdict in observe_rugger(book, rc, mint, now, launch_s=launch_s, owners=owners):
                        would.append(_public_would(mint, verdict))
        except Exception as e:
            print(f"rugger log: skipped ({type(e).__name__})", file=sys.stderr)
        finally:
            rugger_spent += time.monotonic() - hook_t0
        # Log-only. stype, reason, run_leads, and the task row are already fixed.
        if v2_on:
            try:
                if "dex" in errs:
                    pool_lookup = "failed"
                elif pair is None:
                    pool_lookup = "no_pair"
                else:
                    pool_lookup = "ok"
                rug_lookup = "failed" if "rug" in errs or rc is None else "ok"
                v2_fetched.append(dict(
                    mint=mint, pair=pair, rc=rc, pair_at=pair_at, rug_at=rug_at,
                    pool_lookup=pool_lookup, rug_lookup=rug_lookup,
                ))
            except Exception:
                v2_errors += 1
    if book is not None:
        try:
            _rugger().mark_hold(cache_dir, book)
            if book.writable and rugger_spent <= RUGGER_BUDGET_S:
                book.save()
            elif book.writable:
                print("::warning::rugger log: 5s budget spent")
        except Exception as e:
            print(f"rugger log: skipped ({type(e).__name__})", file=sys.stderr)
    try:
        write_would(data_dir, would, now)
    except Exception as e:
        print(f"rugger log: skipped ({type(e).__name__})", file=sys.stderr)
    if run_outages:
        notes.append(f"rugcheck provider outage: {run_outages} leads skipped")
    # Daily totals. A later run the same UTC day adds to the numbers already in state.json.
    st["rug_retries"] = prior_retries + rug_budget.retries
    st["rug_recovered"] = prior_recovered + rug_budget.recovered
    st["rug_retry_budget_exhausted"] = prior_exhausted + rug_budget.exhausted
    st["runs"] += 1; st["slots"].append(run_id)
    st["run_times"].append(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)))
    with open(os.path.join(data_dir, "state.json"), "w") as f: json.dump(st, f, indent=1)
    fill = None
    if mode == "fill":
        def sell_quote(m, amount): return quote(get, m, key, sleep, input_mint=m, amount=amount)
        def liquidity(m):
            # The whole pair, from the same best_pair call as before. fills.sol_liq reads liquidity.quote
            # for the exit rule. Reserve and migration logs read the rest. No second request.
            return best_pair(get, m)
        fill = fills.step(data_dir, now, run_id, seed, run_leads, st, sell_quote, liquidity, sleep)
        if fill["void"]: notes.append("new entries voided: " + ", ".join(fill["void"]))
    h = ledger.health(data_dir, st["runs"], RUNS_PER_DAY, st["checks"], st["errors"], st["data_failures"], day)
    h.update(eligibility_skips=st["eligibility_skips"], mode=mode, cfg_version=C.CFG_VERSION, frozen=C.FROZEN, last_run_utc=run_id, leads_this_run=len(ls),
             runner="github-actions" if os.environ.get("GITHUB_ACTIONS") else "local", notes=notes,
             run_times_utc=st["run_times"], max_gap_min=max_gap_min(st["run_times"]),
             trigger=os.environ.get("GITHUB_EVENT_NAME", "local"))
    if fill: h.update(fill=fill)
    if book is not None:
        try:
            h["rugger_status"] = book.status()
        except Exception:
            h["rugger_status"] = {"store": "miss", "entries": 0, "edges": 0}
    # Counts of fetch failures today. data_failure_rate / void_day stay on st["data_failures"].
    # provider_outages is the upstream RugCheck miss count. It is not part of that rate or the void.
    src_counts, reason_counts = ledger.fail_tallies(data_dir, day)
    h["data_fail_by_source"] = src_counts
    h["data_fail_by_reason"] = reason_counts
    h["provider_outages"] = st.get("provider_outages", 0)
    h["provider_outage"] = bool(h["provider_outages"])
    checks_n = st.get("checks") or 0
    h["provider_outage_rate"] = round(h["provider_outages"] / checks_n, 4) if checks_n else None
    h["provider_outage_cap"] = C.PROVIDER_OUTAGE_CAP
    h["provider_outage_void"] = fills.provider_cap_hit(st, now)
    h["void_rule"] = C.VOID_RULE_VERSION
    h["void_rule_effective_from"] = C.VOID_RULE_EFFECTIVE_FROM
    h["rug_retries"] = st.get("rug_retries", 0)
    h["rug_recovered"] = st.get("rug_recovered", 0)
    h["rug_retry_budget_exhausted"] = st.get("rug_retry_budget_exhausted", 0)
    with open(os.path.join(data_dir, "health.json"), "w") as f: json.dump(h, f, indent=1)
    # Cron slot vs the start of this call. A write failure leaves the scan result in place.
    try:
        observe.append_scan_timing(data_dir, slot, now, run_id, mode, os.environ.get("GITHUB_EVENT_NAME") or "local")
    except Exception:
        print("scan timing: skipped", file=sys.stderr)
    # After timing, health, and fills. A failure here cannot change this scan's decisions.
    if v2_on:
        try:
            v2log.record(
                data_dir, _seen_for_log(seen_mints), v2_fetched, now, run_id,
                sources=LEAD_PATHS, pre_filters=LEAD_PRE_FILTERS,
                fetch_pairs=lambda ms, _get=get: best_pairs(_follow_get(_get, v2log.FOLLOW_CALL_TIMEOUT_S), ms),
                sleep=sleep, leads_per_run=C.LEADS_PER_RUN, log_errors=v2_errors,
                source_pages=source_pages,
            )
        except Exception:
            print("v2 log: skipped", file=sys.stderr)
    return h

def main(argv=None):
    a = argparse.ArgumentParser(); a.add_argument("--mode", choices=["scan", "fill", "auto"], default="scan")
    a.add_argument("--data-dir", default="desk-data-out")
    a.add_argument("--cache-dir", default=os.environ.get("SOLANA_DESK_CACHE_DIR") or None)
    o = a.parse_args(argv)
    mode = o.mode
    if mode == "auto": mode = "fill" if mode_allowed("fill") else "scan"
    if not mode_allowed(mode):
        print("fill mode refused: config not frozen or fill step not built yet"); return 2
    h = scan(o.data_dir, key=os.environ.get("JUPITER_API_KEY") or None, mode=mode, cache_dir=o.cache_dir)
    print(f"mode={mode}")
    if h.get("duplicate"): print("slot already scanned; nothing to do"); return 0
    try:
        raw = os.environ.get("SOLANA_DESK_COLLECT_EXT", "0")
        if str(raw).strip().lower() not in {"", "0", "off"}:
            from . import collect_ext
            collect_ext.run(
                o.data_dir, run_id=h.get("last_run_utc"), now_fn=time.time,
                get=_follow_get(http_json, 5),
            )
    except (Exception, SystemExit) as exc:
        # The import itself failed, so the row is written here. A failed write is ignored.
        try:
            name = type(exc).__name__ if exc is not None else ""
            name = name if isinstance(name, str) and name.isascii() and name.isidentifier() and len(name) <= 40 else "Error"
            now = time.time()
            run_id = h.get("last_run_utc")
            row = dict.fromkeys(("v", "type", "scan_id", "t_s", "elapsed_s", "v2_bytes", "stopped", "b2_eligible", "b2_read", "b2_written", "b3_eligible", "b3_read", "b3_written", "b3_shape_fail", "b3_call_fail", "cap_left", "b4_fallback_present", "b4_fallback_absent", "flag_parse", "no_v2_header", "state_skip", "outcome", "error_class"), None)
            row.update(v=1, type="ext_run", scan_id=None if run_id is None else str(run_id), t_s=int(now), elapsed_s=0, b2_eligible=0, b2_read=0, b2_written=0, b3_eligible=0, b3_read=0, b3_written=0, b3_shape_fail=0, b3_call_fail=0, cap_left=0, b4_fallback_present=0, b4_fallback_absent=0, outcome="hook_error", error_class=name)
            v2log.append_jsonl(o.data_dir, "ext-run", row, now)
        except (Exception, SystemExit):
            pass
    print(json.dumps({k: h.get(k) for k in ("day", "runs", "checks", "error_rate", "leads_this_run", "max_gap_min", "notes")}))
    return 0

if __name__ == "__main__":
    sys.exit(main())
