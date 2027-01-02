"""Paper fill step (plan v6.5). Zero AI, paper only: no wallet, no keys, no signing, no real orders.

Each run (after the scan):
  1. mark every open position in books F, R, S with a Jupiter SELL quote for the tokens it holds,
     and apply exits.check (hard stop, +40/+100 ladder, 25% trail, 120-min time stop, liquidity pull,
     stale on temporary errors, -100% after 3 no-route checks in a row);
  2. unless the run is voided (data failures > 10% today, a loop outage over 2h, or, from
     2026-12-01T00:00:00Z, RugCheck provider-outage skips over 25% of the day's checks), open new fixed
     0.5 SOL paper entries chosen by books.select_fills, priced from the scan's Jupiter BUY quote.
     A provider-outage lead is skipped and is not entered. Below the cap, other leads are kept.
  3. persist positions per book in positions.json, append trades.csv rows, log would_halt, write paper.json.
Prices are lamports per raw token unit, so returns are ratios and need no token decimals.
Costs: the Jupiter outAmount already includes the pool's curve move. On top of that, each side
pays a slippage+MEV haircut (config.COST, an assumption; see COST_NOTE): base_bps plus
impact_weight times the verified constant-product impact of this fill's SOL into the pool,
plus stress_exit_bps on hard_stop, trailing_stop and liquidity_pulled, capped at max_bps.
Jupiter priceImpactPct is logged and is not an input. Exits still use the raw quote price.
Gross and net PnL are both recorded; pnl stays the net figure. New rows carry cost_model
v3-exit-aware and the time that model started. Older rows are not rewritten.
A one-time cash refill (id 2026-11-04-cash-5) tops books F, R, and S to 5 SOL of
available cash when all three are flat and each is short of a 0.5 SOL ticket.
A later one-time refill (id 2026-11-25-cash-10) tops the same books to 10 SOL
on that same gate, and only once the Nov 4 id is already stored. A further
one-time refill (id 2027-01-02-cash-10) tops the same books to 10 SOL on that
same gate, and only once the Nov 25 id is already stored. Each appends
action=refill rows with a blank pnl and does not rewrite past trades.
Each rebases that book's peak to the post-refill equity and clears the would_halt
log. would_halt is a daily log only: enter() never reads it, and a book skips a
ticket only when cash is below the ticket cost. After a refill the 30% check
uses the rebased peak. The ticket and the v6.5 rules stay as they are.
desk.observe adds reserve, migration, quote, and held-price fields. Those fields are
logs. They are not read by exits, books, or the fill price. log=False skips them.
"""
import calendar, csv, json, os, time
from . import config as C, books, exits, ledger, observe, report

STATE = "positions.json"
LAMPORTS = 1e9
EXCLUDED_SAFETY = {"not_graduated", "missing_data"}  # out of scope / no execution check ran: never fill (S or R)
CLOSED_KEEP = 200
# One capital event each. Not a new book and not a change to TICKET_SOL or START_BALANCE_SOL.
# Nov 4 already ran and stays at 5 SOL. Nov 25 already ran at 10 SOL.
# Jan 2 2027 is the next one-time paper top-up, to 10 SOL.
REFILL_ID = "2026-11-04-cash-5"
REFILL_REASON = "owner-approved refill Nov 4 2026, rule change"
REFILL_CASH = 5.0
REFILL_NOV25_ID = "2026-11-25-cash-10"
REFILL_NOV25_REASON = "owner-approved refill Nov 25 2026"
REFILL_NOV25_CASH = 10.0
REFILL_JAN2_ID = "2027-01-02-cash-10"
REFILL_JAN2_REASON = "owner-approved refill Jan 2 2027"
REFILL_JAN2_CASH = 10.0
_REFILL_IDS = {REFILL_ID, REFILL_NOV25_ID, REFILL_JAN2_ID}

def iso(ts): return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))

def empty_book():
    return dict(cash=C.START_BALANCE_SOL, open={}, fills_day="", fills_today=0, realized_pnl=0.0,
                realized_gross=0.0, closed=[], would_halt=[], peak_equity=C.START_BALANCE_SOL)

def load(d):
    try: s = json.load(open(os.path.join(d, STATE)))
    except Exception: s = {}
    s.setdefault("cfg_version", C.CFG_VERSION); s.setdefault("last_run_ts", None); s.setdefault("voids", [])
    s.setdefault("books", {}); [s["books"].setdefault(b, empty_book()) for b in "FRS"]
    return s

def save(d, s):
    p = os.path.join(d, STATE); tmp = p + ".tmp"
    with open(tmp, "w") as f: json.dump(s, f, indent=1)
    os.replace(tmp, p)  # atomic: a killed run never leaves a half-written book

# Position keys the fill and the exit rule own. A log dict that repeats one of these is dropped.
_DECISION = {
    "entry", "peak", "steps", "liq0", "opened", "frac", "last_mark", "stale", "no_route_count",
    "mint", "symbol", "tokens", "run_id", "why", "book", "pnl", "gross_pnl",
    "entry_haircut", "entry_cost", "cost_model", "cost_model_started_at", "exit_haircut",
}

def sol_liq(snap):
    """SOL-side number exits.check already uses.
    A non-dict is the historical liquidity callback (a float or None) and is returned unchanged.
    A pair uses ((pair or {}).get("liquidity") or {}).get("quote"), including a falsy liquidity object.
    """
    if not isinstance(snap, dict):
        return snap
    return ((snap or {}).get("liquidity") or {}).get("quote")

def _apply_log(pos, fields):
    """Write logging fields. Decision keys already on the position stay as they are."""
    if not isinstance(fields, dict):
        return
    for k, v in fields.items():
        if k in _DECISION:
            continue
        pos[k] = v

def _f(x):
    try:
        if x is None or x == "": return None
        return float(x)
    except (TypeError, ValueError):
        return None

def impact_bps(quote):
    """Jupiter priceImpactPct is a fraction (0.01 = 1% = 100 bps). Logged only. Not the haircut input."""
    if not isinstance(quote, dict): return None
    v = _f(quote.get("priceImpactPct")) if "priceImpactPct" in quote else None
    if v is None or v != v: return None  # missing or NaN: do not invent an impact term
    return abs(v) * 10000.0

def verified_impact_bps(pool_sol, dx_sol=None):
    """Constant-product impact of selling or buying dx_sol into a pool with pool_sol on the SOL side.
    dx/(pool+dx), in bps. None when either side is missing or not positive. This is the figure the
    haircut trusts: quoted outAmount fits this curve, and Jupiter priceImpactPct does not."""
    x = _f(pool_sol)
    dx = C.TICKET_SOL if dx_sol is None else _f(dx_sol)
    if x is None or x != x or x <= 0 or dx is None or dx != dx or dx <= 0: return None
    return 10000.0 * dx / (x + dx)

def haircut_frac(pool_sol=None, impact_bps_v=None, exit_reason=None, dx_sol=None):
    """One side's slippage+MEV fraction. See config.COST_NOTE.
    impact_bps_v is the verified curve impact. None derives it from pool_sol and dx_sol.
    stress_exit_bps is added only for the named exit reasons. Never above max_bps or below min_bps."""
    c = C.COST
    if impact_bps_v is None: impact_bps_v = verified_impact_bps(pool_sol, dx_sol)
    raw = float(c["base_bps"])
    if impact_bps_v is not None: raw += float(c["impact_weight"]) * float(impact_bps_v)
    if exit_reason in c["stress_exit_reasons"]: raw += float(c["stress_exit_bps"])
    bps = min(float(c["max_bps"]), max(float(c["min_bps"]), raw))
    return bps / 10000.0

def _pct(frac):
    return "" if frac == "" or frac is None else round(float(frac) * 100, 4)

def entry_cost(pool_sol=None, quote=None):
    """SOL reserved at entry: ticket worsened by the entry haircut, plus one network fee.
    quote is ignored for the haircut. priceImpactPct stays on the trade row, not in this cost."""
    h = haircut_frac(pool_sol, verified_impact_bps(pool_sol, C.TICKET_SOL))
    return C.TICKET_SOL * (1 + h) + C.COST["network_fee_sol"], h

def legacy_entry_cost():
    h = C.COST["legacy_haircut_per_side"]
    return C.TICKET_SOL * (1 + h) + C.COST["network_fee_sol"]

def entry_cost_of(pos):
    """What this position actually reserved. Legacy rows (no entry_cost) keep the old 0.5% entry."""
    v = pos.get("entry_cost")
    return legacy_entry_cost() if v is None else float(v)

def gross_proceeds(pos, frac, px):
    if not pos.get("entry") or px <= 0 or frac <= 0: return 0.0
    return C.TICKET_SOL * frac * (px / pos["entry"])

def net_proceeds(pos, frac, px, h_exit):
    if px <= 0 or frac <= 0: return 0.0
    return max(0.0, gross_proceeds(pos, frac, px) * (1 - h_exit) - C.COST["network_fee_sol"])

def slice_pnl(pos, frac, px, h_exit):
    """(gross, net) SOL for selling `frac` at quote px. Gross is the price move; net subtracts both haircuts and fees."""
    gross = gross_proceeds(pos, frac, px) - C.TICKET_SOL * frac
    net = net_proceeds(pos, frac, px, h_exit) - entry_cost_of(pos) * frac
    return gross, net

def exit_haircut_of(pos):
    if pos.get("exit_haircut") is not None: return float(pos["exit_haircut"])
    return haircut_frac(pos.get("liq0"), verified_impact_bps(pos.get("liq0"), C.TICKET_SOL))

def equity(b):
    return b["cash"] + sum(net_proceeds(p, p["frac"], p["last_mark"], exit_haircut_of(p)) for p in b["open"].values())

def _refill_already(s, refill_id=REFILL_ID):
    prior = s.get("refills")
    if not isinstance(prior, list):
        return False
    return any(isinstance(r, dict) and r.get("id") == refill_id for r in prior)

def _logged_refill_books(d, reason=REFILL_REASON):
    """Books that already have this refill row. A crashed run must not append it twice."""
    found = set()
    for row in read_trades(d):
        if row.get("action") == "refill" and row.get("why") == reason and row.get("book") in set("FRS"):
            found.add(row["book"])
    return found

def _refill_row(d, now, book, added, reason=REFILL_REASON):
    ledger.trade(d, dict(time=int(now), book=book, agent="REFILL", mint="", symbol="",
                         action="refill", frac="", sol=round(added, 9), quote_px="",
                         impact_pct="", fee_sol="", haircut_pct="", why=reason,
                         pnl="", check_delay_s="", stale="",
                         gross_pnl="", net_pnl="", entry_haircut_pct="", exit_haircut_pct="",
                         verified_impact_bps="", cost_model="", cost_model_started_at=""))

def _apply_one_cash_refill(d, s, now, refill_id, reason, target_cash):
    """Top F, R, and S available cash to target_cash for one id.

    Fires only when this id is not already stored and every book is flat with cash
    below one ticket. Cash is set to the target. realized_pnl, open lots, closed
    lots, and existing trades.csv rows stay put. One action=refill row per book
    carries the timestamp, the amount added, and the reason. Blank pnl keeps
    per-trade returns on the 0.5 SOL ticket. peak_equity becomes the post-refill
    equity. The old peak and the cleared would_halt rows are stored on the event.
    """
    if _refill_already(s, refill_id):
        return None
    books = s.get("books") or {}
    if any(name not in books for name in "FRS"):
        return None
    for name in "FRS":
        b = books[name]
        if b.get("open"):
            return None
        try:
            cash = float(b.get("cash"))
        except (TypeError, ValueError):
            return None
        if cash >= C.TICKET_SOL:
            return None
    logged = _logged_refill_books(d, reason)
    detail = {}
    for name in "FRS":
        b = books[name]
        before = float(b["cash"])
        try:
            peak_before = float(b.get("peak_equity"))
        except (TypeError, ValueError):
            peak_before = C.START_BALANCE_SOL
        added = target_cash - before
        b["cash"] = target_cash
        peak_after = equity(b)
        b["peak_equity"] = peak_after
        raw_halt = b.get("would_halt")
        halt_cleared = [dict(w) for w in raw_halt if isinstance(w, dict)] if isinstance(raw_halt, list) else []
        b["would_halt"] = []
        detail[name] = dict(cash_before=before, added=added, cash_after=float(b["cash"]),
                            peak_before=peak_before, peak_after=peak_after, halt_cleared=halt_cleared)
        if name not in logged:
            _refill_row(d, now, name, added, reason)
    event = dict(id=refill_id, at=iso(now), reason=reason,
                 target_cash=target_cash, ticket_sol=C.TICKET_SOL, books=detail)
    if not isinstance(s.get("refills"), list):
        s["refills"] = []
    s["refills"].append(event)
    return event

def apply_cash_refill(d, s, now):
    """Apply the next one-time paper cash refill, at most one id per call.

    Nov 4 (5 SOL) runs first. Nov 25 (id 2026-11-25-cash-10, 10 SOL) runs only
    when the Nov 4 id is already stored and the books are flat with cash below
    one ticket again. Jan 2 2027 (id 2027-01-02-cash-10, 10 SOL) runs only
    when the Nov 25 id is already stored and that same gate holds. A top-up
    leaves cash above the ticket, so the later id waits for a later run. A
    stored id never fires again. Drawdown after any of these events uses the
    rebased peak.
    """
    event = _apply_one_cash_refill(d, s, now, REFILL_ID, REFILL_REASON, REFILL_CASH)
    if event:
        return event
    event = _apply_one_cash_refill(d, s, now, REFILL_NOV25_ID, REFILL_NOV25_REASON, REFILL_NOV25_CASH)
    if event:
        return event
    return _apply_one_cash_refill(d, s, now, REFILL_JAN2_ID, REFILL_JAN2_REASON, REFILL_JAN2_CASH)

def _refill_notes(s):
    notes = []
    for r in s.get("refills") or []:
        if not isinstance(r, dict):
            continue
        bits = []
        booked = r.get("books") or {}
        for name in "FRS":
            info = booked.get(name) or {}
            if "added" not in info:
                continue
            bits.append(f"{name} +{round(float(info['added']), 9)}")
        note = r.get("reason") or ""
        if bits:
            note = f"{note}: {', '.join(bits)}"
        notes.append(dict(at=r.get("at") or "", type="refill", note=note))
    return notes

def ensure_model(s, now):
    """First new fill fixes the model's start time. Later fills copy it. Past rows are not touched."""
    if not s.get("cost_model_started_at"): s["cost_model_started_at"] = iso(now)
    s["cost_model"] = C.COST_MODEL
    return C.COST_MODEL, s["cost_model_started_at"]

def _bps(v):
    return "" if v is None or v == "" else round(float(v), 4)

def _trade(d, now, book, pos, action, frac, sol, px, why, pnl="", delay=0.0, stale=0, impact="",
           gross="", net="", entry_h="", exit_h="", model=("", ""), verified=""):
    side = exit_h if action == "sell" else entry_h
    name, started = model if model else ("", "")
    ledger.trade(d, dict(time=int(now), book=book, agent="EXECUTE" if action == "buy" else "EXIT", mint=pos["mint"],
                         symbol=pos.get("symbol", ""), action=action, frac=round(frac, 6), sol=round(sol, 9),
                         quote_px=px, impact_pct=impact, fee_sol=C.COST["network_fee_sol"],
                         haircut_pct=_pct(side), why=why,
                         pnl=pnl if pnl == "" else round(pnl, 9), check_delay_s=round(delay, 2), stale=stale,
                         gross_pnl="" if gross == "" else round(gross, 9),
                         net_pnl="" if net == "" else round(net, 9),
                         entry_haircut_pct=_pct(entry_h), exit_haircut_pct=_pct(exit_h),
                         verified_impact_bps=_bps(verified), cost_model=name, cost_model_started_at=started,
                         outage_share=pos.get("outage_share", "")))

def mark_status(sell_quote, pos):
    """-> (status, mark_px, quote|None). Jupiter {} = no route; exception = temporary error (stale, retry next run)."""
    amt = int(pos["tokens"] * pos["frac"])
    if amt <= 0: return "ok", pos["last_mark"], None
    try: q = sell_quote(pos["mint"], amt)
    except Exception: return "temp_error", None, None
    if not q or not q.get("routePlan") or not q.get("outAmount"): return "no_route", None, None
    return "ok", int(q["outAmount"]) / amt, q

def close(b, pid, pos, now, why, pnl_total, gross_total):
    b["open"].pop(pid, None)
    cost = entry_cost_of(pos)
    rec = dict(id=pid, mint=pos["mint"], symbol=pos.get("symbol", ""), opened=pos["opened"], closed=int(now),
               entry=pos["entry"], exit_px=pos["last_mark"], why=why, pnl=round(pnl_total, 9),
               gross_pnl=round(gross_total, 9),
               pct=round(pnl_total / cost * 100, 2) if cost else 0.0,
               gross_pct=round(gross_total / C.TICKET_SOL * 100, 2) if C.TICKET_SOL else 0.0,
               why_entered=pos.get("why", ""))
    if pos.get("cost_model"):
        rec["cost_model"] = pos["cost_model"]
        rec["cost_model_started_at"] = pos.get("cost_model_started_at") or ""
    if pos.get("outage_share") not in ("", None):
        rec["outage_share"] = pos["outage_share"]
    if pos.get("outage_day"):
        rec["outage_day"] = pos["outage_day"]
    for k in observe.PUBLIC_KEYS:
        if k in pos:
            rec[k] = pos[k]
    b["closed"].append(rec)
    b["closed"] = b["closed"][-CLOSED_KEEP:]

def manage(d, s, now, sell_quote, liquidity, sleep, log=True):
    n = 0
    for name in "FRS":
        b = s["books"][name]
        for pid, pos in list(b["open"].items()):
            if n: sleep(1.2)
            n += 1; t0 = time.time()
            held_amt = 0
            if log:
                try: held_amt = int(pos["tokens"] * pos["frac"])
                except (TypeError, ValueError, KeyError): held_amt = 0
            status, px, q = mark_status(sell_quote, pos)
            liq = None
            raw = None
            fetched = False
            if status == "ok":
                try:
                    raw = liquidity(pos["mint"])
                    liq = sol_liq(raw)
                    fetched = True
                except Exception:
                    # The exit rule already treats a failed read as no liquidity. The log records null.
                    liq = None
                    raw = None
                    fetched = True
            acts = exits.check(pos, px, liq, now, status)  # raw quote price; the haircut is not an exit input
            delay = time.time() - t0
            if log:
                try:
                    if fetched:
                        _apply_log(pos, observe.note_held(pos, raw, now))
                    if status == "ok" and isinstance(px, (int, float)) and not isinstance(px, bool) and px > 0:
                        _apply_log(pos, observe.note_price(pos, px))
                except Exception:
                    pass
            pool = liq if liq is not None else pos.get("liq0")
            if status == "ok" and px is not None and px > 0:
                # Open mark is not an exit, so it does not take the stress add-on.
                pos["exit_haircut"] = haircut_frac(pool, verified_impact_bps(pool, gross_proceeds(pos, pos["frac"], px)))
            entry_h = pos.get("entry_haircut")
            if entry_h is None: entry_h = C.COST["legacy_haircut_per_side"]
            stamped = None
            def model():
                nonlocal stamped
                if stamped is None: stamped = ensure_model(s, now)
                return stamped
            for action, frac, why, apx in acts:
                if action == "mark":
                    _trade(d, now, name, pos, "mark", 0, 0, pos["last_mark"], why, delay=delay, stale=1,
                           entry_h=entry_h, model=model()); continue
                dx = gross_proceeds(pos, frac, apx) if apx > 0 else 0.0
                v = verified_impact_bps(pool, dx) if dx > 0 else None
                h = 0.0 if dx <= 0 else haircut_frac(pool, 0.0 if v is None else v, why)
                pro = net_proceeds(pos, frac, apx, h); gross, pnl = slice_pnl(pos, frac, apx, h)
                b["cash"] += pro; b["realized_pnl"] += pnl
                b["realized_gross"] = b.get("realized_gross", 0.0) + gross
                pos["pnl"] = pos.get("pnl", 0.0) + pnl
                pos["gross_pnl"] = pos.get("gross_pnl", 0.0) + gross
                if apx == 0.0: pos["last_mark"] = 0.0
                imp = ""
                if q and "priceImpactPct" in q and q.get("priceImpactPct") not in (None, ""):
                    imp = round(float(q.get("priceImpactPct") or 0) * 100, 4)
                _trade(d, now, name, pos, "sell", frac, pro, apx, why, pnl=pnl, delay=delay, stale=pos.get("stale", 0),
                       gross=gross, net=pnl, entry_h=entry_h, exit_h=h, impact=imp, model=model(), verified=v)
                full = not why.startswith("take_profit")
                if full: pos["frac"] = 0.0
            if pos["frac"] <= 1e-9:
                if log:
                    try:
                        _apply_log(pos, observe.stamp_exit(pos, raw if fetched else None, q, held_amt, fetched))
                    except Exception:
                        _apply_log(pos, {"exit_reserve_error": "log_failed", "exit_quote_error": "log_failed"})
                close(b, pid, pos, now, acts[-1][2] if acts else "closed", pos.get("pnl", 0.0), pos.get("gross_pnl", 0.0))

def void_rule_active(now):
    """True from 2026-12-01T00:00:00Z. Earlier scans keep the 10% data-failure void and do not use the provider skip."""
    start = calendar.timegm(time.strptime(C.VOID_RULE_EFFECTIVE_FROM, "%Y-%m-%dT%H:%M:%SZ"))
    try:
        return float(now) >= start
    except (TypeError, ValueError):
        return False


def provider_cap_hit(st, now):
    """Provider-outage skips are over 25% of the day's checks, and the rule is in effect."""
    checks = (st or {}).get("checks") or 0
    if not checks or not void_rule_active(now):
        return False
    return (st.get("provider_outages") or 0) / checks > C.PROVIDER_OUTAGE_CAP


def void_reasons(s, st, now):
    """Loop outage over 2h, data failures above 10%, or provider-outage skips above 25% after the effective time."""
    out = []
    if s["last_run_ts"] and now - s["last_run_ts"] > C.OUTAGE_VOID_H * 3600: out.append("outage_over_2h")
    if st.get("checks") and st.get("data_failures", 0) / st["checks"] > C.DATA_FAIL_VOID: out.append("data_failures_over_10pct")
    if provider_cap_hit(st, now): out.append("provider_outage_cap")
    return out


def _day_share(st):
    checks = (st or {}).get("checks") or 0
    if not checks:
        return ""
    return round((st.get("provider_outages") or 0) / checks, 4)


def _touch_share(pos, now, share):
    """Keep the entry day's running outage share. A later UTC day does not replace it."""
    if share == "":
        return
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    held = pos.get("outage_day")
    if not held:
        pos["outage_day"] = day
        pos["outage_share"] = share
    elif held == day:
        pos["outage_share"] = share

def enter(d, s, now, run_id, seed, leads, day, log=True, st=None):
    """leads: list of dicts mint, stype, reason, quote, pair (from this run's scan, in scan order)."""
    shim = {}
    for name in "FRS":
        b = s["books"][name]
        if b["fills_day"] != day: b["fills_day"], b["fills_today"] = day, 0
        k = books.Book(name); k.open = dict(b["open"]); k.fills_today = b["fills_today"]; shim[name] = k
    usable = [l for l in leads if l["stype"] is None or (l["stype"] == "safety" and l["reason"] not in EXCLUDED_SAFETY)]
    usable = [l for l in usable if (l.get("quote") or {}).get("outAmount")]
    by = {l["mint"]: l for l in usable}
    picks = books.select_fills([(l["mint"], l["stype"], l["reason"]) for l in usable], shim, seed)
    opened = 0
    for name in "FRS":
        b = s["books"][name]; held = {p["mint"] for p in b["open"].values()}
        for m in picks[name]:
            l = by[m]; tokens = int(l["quote"]["outAmount"])
            if tokens <= 0: continue
            liq0 = ((l.get("pair") or {}).get("liquidity") or {}).get("quote")
            cost, h_entry = entry_cost(liq0, l.get("quote"))
            if m in held or b["cash"] < cost: continue
            px = C.TICKET_SOL * LAMPORTS / tokens
            pos = exits.new_position(px, liq0, int(now))
            why = {"F": "pass", "R": "random_match", "S": "safety:" + (l["reason"] or "")}[name]
            model = ensure_model(s, now)
            v_entry = verified_impact_bps(liq0, C.TICKET_SOL)
            pos.update(mint=m, symbol=((l.get("pair") or {}).get("baseToken") or {}).get("symbol", ""), tokens=tokens,
                       run_id=run_id, why=why, book=name, pnl=0.0, gross_pnl=0.0,
                       entry_haircut=h_entry, entry_cost=cost,
                       cost_model=model[0], cost_model_started_at=model[1])
            _touch_share(pos, now, _day_share(st))
            if log:
                try:
                    _apply_log(pos, observe.entry_log(l, px, int(now)))
                except Exception:
                    _apply_log(pos, {"entry_reserve_error": "log_failed", "entry_quote_error": "log_failed"})
            pid = f"{name}-{run_id}-{m[:4]}{m[-4:]}"
            b["open"][pid] = pos; b["cash"] -= cost; b["fills_today"] += 1; held.add(m); opened += 1
            imp = round(float(l["quote"].get("priceImpactPct", 0) or 0) * 100, 4)
            _trade(d, now, name, pos, "buy", 1, C.TICKET_SOL, px, why, impact=imp, entry_h=h_entry,
                   model=model, verified=v_entry)
    return opened

def _drawdown_base(s, name, b):
    """30% versus the 10 SOL start. After a refill, versus the rebased peak.

    enter() does not read would_halt. A book misses a ticket only when cash is
    below the ticket cost. A refill clears the log and moves the base so a
    top-up is not a new drawdown from the previous peak.
    """
    for r in s.get("refills") or []:
        if not isinstance(r, dict) or r.get("id") not in _REFILL_IDS:
            continue
        info = (r.get("books") or {}).get(name)
        if isinstance(info, dict) and info.get("peak_after") is not None:
            try:
                peak = float(b.get("peak_equity") or info.get("peak_after") or 0)
            except (TypeError, ValueError):
                peak = 0.0
            return peak if peak > 0 else C.START_BALANCE_SOL
    return C.START_BALANCE_SOL

def would_halt(s, now, day):
    for name in "FRS":
        b = s["books"][name]
        eq = equity(b)
        try:
            peak = float(b.get("peak_equity") or 0)
        except (TypeError, ValueError):
            peak = 0.0
        b["peak_equity"] = max(peak, eq)
        base = _drawdown_base(s, name, b)
        dd = 1 - eq / base if base else 0
        halts = b.get("would_halt")
        if not isinstance(halts, list):
            halts = []
            b["would_halt"] = halts
        if dd >= C.SESSION_LOSS_HALT_PCT and not any(isinstance(w, dict) and w.get("day") == day for w in halts):
            halts.append(dict(day=day, ts=iso(now), book=name, drawdown=round(dd, 4)))  # logged only, never blocks

PRE_MODEL = "pre-v3"

def model_label(row):
    """Blank cost_model is an older fill. The cell is not rewritten; the label is applied when it is read."""
    m = str((row or {}).get("cost_model") or "").strip()
    return m or PRE_MODEL

def read_trades(d):
    p = os.path.join(d, "trades.csv")
    if not os.path.exists(p): return []
    with open(p, newline="") as f: return list(csv.DictReader(f))

def read_tasks(d):
    p = os.path.join(d, "tasks.csv")
    if not os.path.exists(p): return []
    with open(p, newline="") as f: return list(csv.DictReader(f))

# Committed void window 2026-10-31T01:30:00Z through 2026-11-01T00:00:00Z. Not part of with or without.
_OCT31_START = calendar.timegm(time.strptime("2026-10-31T01:30:00Z", "%Y-%m-%dT%H:%M:%SZ"))
_OCT31_END = calendar.timegm(time.strptime("2026-11-01T00:00:00Z", "%Y-%m-%dT%H:%M:%SZ"))


def _final_outage_days(tasks):
    """UTC days whose final provider-outage share, rebuilt from tasks.csv, is above 0."""
    checks = {}
    hits = {}
    for row in tasks or []:
        try:
            ts = int(float(row.get("time") or ""))
        except (TypeError, ValueError):
            continue
        day = time.strftime("%Y-%m-%d", time.gmtime(ts))
        checks[day] = checks.get(day, 0) + 1
        if (row.get("skip_type") or "") == "provider" and (row.get("reason") or "") == "provider_outage":
            hits[day] = hits.get(day, 0) + 1
    return {day for day, n in checks.items() if n and hits.get(day, 0) / n > 0}


def _open_epoch(sell, rows):
    """Entry time of a sell, from the latest buy of that book and mint at or before the close."""
    try:
        close_ts = float(sell.get("time") or "")
    except (TypeError, ValueError):
        return None
    mint = sell.get("mint") or ""
    book = sell.get("book") or ""
    best = None
    for row in rows or []:
        if str(row.get("action") or "") != "buy":
            continue
        if (row.get("mint") or "") != mint or (row.get("book") or "") != book:
            continue
        try:
            ts = float(row.get("time") or "")
        except (TypeError, ValueError):
            continue
        if ts <= close_ts and (best is None or ts > best):
            best = ts
    return close_ts if best is None else best


def _share_positive(row):
    raw = row.get("outage_share")
    if raw in ("", None):
        return False
    try:
        return float(raw) > 0
    except (TypeError, ValueError):
        return False


def _close_bucket(row, rows, outage_days):
    """oct31, outage, or blank. outage_days is the final task share; None keeps the stamped share."""
    opened = _open_epoch(row, rows)
    if opened is None:
        return ""
    if _OCT31_START <= opened < _OCT31_END:
        return "oct31"
    if outage_days is None:
        return "outage" if _share_positive(row) else ""
    day = time.strftime("%Y-%m-%d", time.gmtime(opened))
    return "outage" if day in outage_days else ""


def window_stats(rows, now, started_at="", tasks=None):
    """7-day and 28-day close stats. Counted pnl is only cost_model v3-exit-aware.
    Older closes in the same window stay in older_closes / older_labels and are not added in.
    with includes a day whose final tasks.csv outage share is above 0, including a close
    that happened before that day's first outage. without drops every such day.
    The Oct 31 committed window is its own bucket."""
    outage_days = None if tasks is None else _final_outage_days(tasks)
    windows = {}
    for days in (7, 28):
        cut = float(now) - days * 86400
        sells = []
        for r in rows or []:
            if str(r.get("action") or "") != "sell": continue  # refill is cash, not a close
            if r.get("pnl") in ("", None): continue
            try: ts = float(r.get("time") or "")
            except (TypeError, ValueError): continue
            if ts < cut: continue
            try: pnl = float(r["pnl"])
            except (TypeError, ValueError): continue
            sells.append((r, pnl))
        counted = [(r, p) for r, p in sells if model_label(r) == C.COST_MODEL]
        older = [(r, p) for r, p in sells if model_label(r) != C.COST_MODEL]
        labels = {}
        for r, _ in older:
            k = model_label(r); labels[k] = labels.get(k, 0) + 1
        with_rows, without_rows, oct31_rows = [], [], []
        for pair in counted:
            kind = _close_bucket(pair[0], rows, outage_days)
            if kind == "oct31":
                oct31_rows.append(pair)
                continue
            with_rows.append(pair)
            if kind != "outage":
                without_rows.append(pair)
        def _rets(pairs, book):
            return [p / C.TICKET_SOL for r, p in pairs if r.get("book") == book] if C.TICKET_SOL else []
        def _side(pairs):
            return dict(counted_closes=len(pairs), net_pnl=round(sum(p for _, p in pairs), 9),
                        decision=report.decide(days, _rets(pairs, "F"), _rets(pairs, "R")))
        windows[str(days)] = dict(counted_closes=len(counted), net_pnl=round(sum(p for _, p in counted), 9),
                                  wins=sum(1 for _, p in counted if p > 0),
                                  older_closes=len(older), older_net_pnl=round(sum(p for _, p in older), 9),
                                  older_labels=labels,
                                  with_outage_days=_side(with_rows),
                                  without_outage_days=_side(without_rows),
                                  oct31_void_window=_side(oct31_rows))
    return dict(model=C.COST_MODEL, started_at=started_at or "", void_rule=C.VOID_RULE_VERSION,
                outage_cap=C.PROVIDER_OUTAGE_CAP, windows=windows)

def ticket(pid, p, closed=False):
    t = dict(id=pid, ticker=p.get("symbol") or (p["mint"][:4] + "…" + p["mint"][-4:]), mint=p["mint"], book=p.get("book", pid[0]),
             status="closed" if closed else ("stale" if p.get("stale") else "open"), size=C.TICKET_SOL,
             cost_model=model_label(p))
    if p.get("cost_model_started_at"): t["cost_model_started_at"] = p["cost_model_started_at"]
    if closed:
        net = p["pnl"]
        res = dict(pnl=net, pct=p["pct"], unit="SOL", net_pnl=net, net_pct=p["pct"])
        if p.get("gross_pnl") is not None:
            res["gross_pnl"] = p["gross_pnl"]
            res["gross_pct"] = p.get("gross_pct", round(p["gross_pnl"] / C.TICKET_SOL * 100, 2) if C.TICKET_SOL else 0.0)
        t.update(opened_at=iso(p["opened"]), closed_at=iso(p["closed"]), entry=dict(px=p["entry"]), exit=dict(px=p["exit_px"]),
                 exit_reason=p["why"], result=res, thesis=p.get("why_entered", ""))
    else:
        r = p["last_mark"] / p["entry"] - 1 if p["entry"] else 0
        net = round(p.get("pnl", 0.0), 9)
        res = dict(pnl=net, pct=round(r * 100, 2), unit="SOL", net_pnl=net)
        if p.get("gross_pnl") is not None: res["gross_pnl"] = round(p["gross_pnl"], 9)
        t.update(opened_at=iso(p["opened"]), window_ends_at=iso(p["opened"] + C.EXIT["time_stop_min"] * 60),
                 entry=dict(px=p["entry"]), frac=round(p["frac"], 6), last_mark=p["last_mark"], thesis=p.get("why", ""),
                 result=res)
    for k in observe.PUBLIC_KEYS:
        if k in p:
            t[k] = p[k]
    if p.get("outage_share") not in ("", None):
        t["outage_share"] = p["outage_share"]
    if p.get("outage_day"):
        t["outage_day"] = p["outage_day"]
    return t

def _book_public(b):
    out = dict(cash=round(b["cash"], 9), equity=round(equity(b), 9), realized_pnl=round(b["realized_pnl"], 9),
               open=len(b["open"]), closed=len(b["closed"]), fills_today=b["fills_today"], would_halt=b["would_halt"][-5:])
    if "realized_gross" in b: out["realized_gross_pnl"] = round(b["realized_gross"], 9)
    return out

def paper_json(d, s, now):
    opn = [ticket(pid, p) for n in "FRS" for pid, p in s["books"][n]["open"].items()]
    cls = [ticket(c["id"], dict(c, book=n), closed=True) for n in "FRS" for c in s["books"][n]["closed"]]
    E = C.EXIT
    out = dict(schema_version=2, desk="solana-desk", book="F,R,S", chain="solana", unit="SOL",
               disclaimer="Paper trading only. No real orders. Research only, not advice.",
               ticket_size=C.TICKET_SOL, default_window_hours=E["time_stop_min"] / 60, generated_at=iso(now),
               cfg_version=C.CFG_VERSION, open=opn, closed=cls,
               books={n: _book_public(b) for n, b in s["books"].items()},
               costs=dict(model=C.COST_MODEL, started_at=s.get("cost_model_started_at") or "", note=C.COST_NOTE,
                          base_bps=C.COST["base_bps"], min_bps=C.COST["min_bps"], max_bps=C.COST["max_bps"],
                          impact_weight=C.COST["impact_weight"], stress_exit_bps=C.COST["stress_exit_bps"],
                          stress_exit_reasons=list(C.COST["stress_exit_reasons"]),
                          network_fee_sol=C.COST["network_fee_sol"], haircut_per_side=C.COST["haircut_per_side"],
                          verified_impact="constant_product_dx_over_pool_plus_dx", applied="entry_and_exit"),
               stats=window_stats(read_trades(d), now, s.get("cost_model_started_at") or "", read_tasks(d)),
               rules=[dict(id="entry", rule=f"Fixed {C.TICKET_SOL} SOL paper entry from a Jupiter quote; F max {C.MAX_OPEN_F} open, {C.MAX_NEW_F_PER_DAY} new/day; R and S capped at {C.R_MATCH_CAP}x F fills"),
                      dict(id="exit", rule=f"Stop {int(E['hard_stop']*100)}%, take +40%/+100% (1/3 each), trail {int(E['trail']*100)}% after first take, time stop {E['time_stop_min']} min unless up {int(E['time_stop_keep_if_up']*100)}%, liquidity pull {int(E['liq_drop']*100)}%, -100% after {E['no_route_kill_checks']} no-route checks"),
                      dict(id="void", rule=(
                          f"New entries are voided when data failures exceed {int(C.DATA_FAIL_VOID*100)}% today, "
                          f"or after a loop outage over {C.OUTAGE_VOID_H}h. From 2026-12-01T00:00:00Z, "
                          f"a RugCheck provider outage skips that lead. If those skips exceed {int(C.PROVIDER_OUTAGE_CAP*100)}% "
                          "of the day's checks, new entries are voided (provider_outage_cap). Earlier days are not rewritten.")),
                      dict(id="costs", rule=C.COST_NOTE)],
               summaries=[dict(at=v["ts"], type="void", note=", ".join(v["why"])) for v in s["voids"][-10:]] +
                         [dict(at=w["ts"], type="would_halt", note=f"{w['book']} drawdown {w['drawdown']*100:.1f}%") for n in "FRS" for w in s["books"][n]["would_halt"][-3:]])
    notes = _refill_notes(s)
    if notes:
        out["refills"] = [r for r in (s.get("refills") or []) if isinstance(r, dict)]
        out["summaries"] = notes + out["summaries"]
    with open(os.path.join(d, "paper.json"), "w") as f: json.dump(out, f, indent=1)
    return out

def step(d, now, run_id, seed, leads, st, sell_quote, liquidity, sleep=lambda s: None, *, log=True):
    """One fill-mode run. Returns a small summary for health.json.
    log=False skips the additive reserve, quote, and held-price fields. Decisions stay on the same path.
    """
    day = time.strftime("%Y-%m-%d", time.gmtime(now))
    s = load(d)
    apply_cash_refill(d, s, now)
    share = _day_share(st)
    for name in "FRS":
        for pos in s["books"][name]["open"].values():
            _touch_share(pos, now, share)
    manage(d, s, now, sell_quote, liquidity, sleep, log=log)
    v = void_reasons(s, st, now)
    opened = 0
    if v: s["voids"].append(dict(ts=iso(now), run_id=run_id, why=v)); s["voids"] = s["voids"][-100:]
    else: opened = enter(d, s, now, run_id, seed, leads, day, log=log, st=st)
    would_halt(s, now, day)
    s["last_run_ts"] = int(now); s["cfg_version"] = C.CFG_VERSION
    save(d, s); paper_json(d, s, now)
    return dict(opened=opened, void=v, open={n: len(s["books"][n]["open"]) for n in "FRS"},
                equity={n: round(equity(s["books"][n]), 4) for n in "FRS"})
