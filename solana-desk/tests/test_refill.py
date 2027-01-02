"""One-time paper cash refill. Does not rewrite trades or per-trade returns."""
import csv, importlib.util, json, os, tempfile, unittest
from decimal import Decimal
from desk import config as C, fills, ledger

from tests.test_fills import Market, T0, lead, trades

# desk-data solana-desk/positions.json at 2026-11-05T02:30:27Z. Nothing open.
STALL = {
    "F": (0.4718103045614711, -9.528189695438533),
    "R": (0.1993308264770182, -9.800669173522987),
    "S": (0.4021697001625057, -9.597830299837497),
}
# Flat books approved for the Nov 25 paper top-up. Cash is under one ticket.
STALL_10 = {
    "F": (0.115, -9.885),
    "R": (0.395, -9.605),
    "S": (0.363, -9.637),
}
# Flat books approved for the Jan 2 2027 paper top-up. Cash is under one ticket.
STALL_JAN2 = {
    "F": (0.4955, -23.917775778),
    "R": (0.3581, -24.047557583),
    "S": (0.4353, -23.799900069),
}

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _load(rel):
    path = os.path.join(REPO, rel)
    name = os.path.splitext(os.path.basename(path))[0]
    spec = importlib.util.spec_from_file_location(name + "_refill_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _book(cash, realized, open_lots=None):
    return dict(cash=cash, open=open_lots or {}, fills_day="2026-11-05", fills_today=0,
                realized_pnl=realized, realized_gross=realized, closed=[], would_halt=[],
                peak_equity=C.START_BALANCE_SOL)


def _write(d, books, refills=None):
    doc = dict(cfg_version=C.CFG_VERSION, last_run_ts=T0, voids=[], books=books)
    if refills is not None:
        doc["refills"] = refills
    with open(os.path.join(d, "positions.json"), "w") as fh:
        json.dump(doc, fh)


def _nov4_event():
    return dict(id=fills.REFILL_ID, at="2026-11-04T15:00:00Z", reason=fills.REFILL_REASON,
                target_cash=fills.REFILL_CASH, ticket_sol=C.TICKET_SOL,
                books={name: dict(cash_before=0.4, added=4.6, cash_after=5.0,
                                  peak_before=C.START_BALANCE_SOL, peak_after=5.0, halt_cleared=[])
                       for name in "FRS"})


def _nov25_event():
    return dict(id=fills.REFILL_NOV25_ID, at="2026-11-25T16:30:42Z", reason=fills.REFILL_NOV25_REASON,
                target_cash=fills.REFILL_NOV25_CASH, ticket_sol=C.TICKET_SOL,
                books={name: dict(cash_before=0.3, added=9.7, cash_after=10.0,
                                  peak_before=5.0, peak_after=10.0, halt_cleared=[])
                       for name in "FRS"})


def _sell_row():
    row = {k: "" for k in ledger.TRADE_COLS}
    row.update(time=str(T0), book="F", agent="EXIT", mint="MintOld" + "x" * 20, symbol="OLD",
               action="sell", frac="1", sol="0.2", quote_px="1", why="hard_stop", pnl="-0.11",
               gross_pnl="-0.1", net_pnl="-0.11", cost_model="")
    return row


class Refill(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.mk = Market()
        self.st = dict(checks=12, data_failures=0)

    def step(self, now, leads=(), run_id=None):
        return fills.step(self.d, now, run_id or f"R{now}", now // 60, list(leads), self.st,
                          self.mk.sell, self.mk.liquidity)

    def test_stall_tops_up_once_and_leaves_past_trades(self):
        self.assertEqual(C.TICKET_SOL, 0.5)
        self.assertEqual(C.START_BALANCE_SOL, 10.0)
        self.assertTrue(C.FROZEN)
        books = {name: _book(cash, pnl) for name, (cash, pnl) in STALL.items()}
        _write(self.d, books)
        ledger.trade(self.d, _sell_row())
        path = os.path.join(self.d, "trades.csv")
        before = open(path, "rb").read()
        now = T0 + 60
        self.step(now)
        after = open(path, "rb").read()
        self.assertTrue(after.startswith(before))
        state = json.load(open(os.path.join(self.d, "positions.json")))
        self.assertEqual([r["id"] for r in state["refills"]], [fills.REFILL_ID])
        event = state["refills"][0]
        self.assertEqual(event["at"], fills.iso(now))
        self.assertEqual(event["reason"], "owner-approved refill Nov 4 2026, rule change")
        self.assertEqual(event["ticket_sol"], 0.5)
        self.assertEqual(event["target_cash"], 5.0)
        for name, (cash, pnl) in STALL.items():
            b = state["books"][name]
            self.assertEqual(b["cash"], 5.0)
            self.assertEqual(b["realized_pnl"], pnl)
            self.assertEqual(b["open"], {})
            self.assertEqual(b["closed"], [])
            self.assertEqual(b["peak_equity"], 5.0)
            self.assertEqual(b["would_halt"], [])
            info = event["books"][name]
            self.assertEqual(info["cash_before"], cash)
            self.assertAlmostEqual(info["added"], 5.0 - cash)
            self.assertEqual(info["cash_after"], 5.0)
            self.assertEqual(info["peak_before"], C.START_BALANCE_SOL)
            self.assertEqual(info["peak_after"], 5.0)
            self.assertEqual(info["halt_cleared"], [])
        rows = trades(self.d)
        old = [r for r in rows if r["symbol"] == "OLD"]
        self.assertEqual(len(old), 1)
        self.assertEqual(old[0]["pnl"], "-0.11")
        self.assertEqual(old[0]["action"], "sell")
        refills = [r for r in rows if r["action"] == "refill"]
        self.assertEqual([r["book"] for r in refills], ["F", "R", "S"])
        for r in refills:
            self.assertEqual(r["why"], event["reason"])
            self.assertEqual(r["pnl"], "")
            self.assertEqual(r["gross_pnl"], "")
            self.assertEqual(r["net_pnl"], "")
            self.assertEqual(r["agent"], "REFILL")
            self.assertEqual(r["time"], str(now))
            self.assertAlmostEqual(float(r["sol"]), event["books"][r["book"]]["added"])
        stats = fills.window_stats(rows, now)
        self.assertEqual(stats["windows"]["7"]["counted_closes"], 0)
        self.assertAlmostEqual(stats["windows"]["7"]["older_net_pnl"], -0.11)
        self.assertEqual(stats["windows"]["7"]["older_closes"], 1)
        paper = json.load(open(os.path.join(self.d, "paper.json")))
        self.assertEqual(paper["ticket_size"], 0.5)
        self.assertEqual(paper["refills"][0]["id"], fills.REFILL_ID)
        self.assertEqual(paper["summaries"][0]["type"], "refill")
        self.assertIn("F +4.528189695", paper["summaries"][0]["note"])
        self.assertIn("R +4.800669174", paper["summaries"][0]["note"])
        self.assertIn("S +4.5978303", paper["summaries"][0]["note"])
        for name in "FRS":
            self.assertEqual(paper["books"][name]["cash"], 5.0)
            self.assertEqual(paper["books"][name]["realized_pnl"], round(STALL[name][1], 9))
        from jsonschema import Draft202012Validator
        sch = json.load(open(os.path.join(REPO, "schema", "paper-book.schema.json")))
        self.assertEqual(list(Draft202012Validator(sch).iter_errors(paper)), [])

        self.step(now + 60)
        again = json.load(open(os.path.join(self.d, "positions.json")))
        self.assertEqual(len(again["refills"]), 1)
        self.assertEqual([r["book"] for r in trades(self.d) if r["action"] == "refill"], ["F", "R", "S"])
        for name in "FRS":
            self.assertEqual(again["books"][name]["cash"], 5.0)

        self.step(now + 120, [lead(1)])
        bought = json.load(open(os.path.join(self.d, "positions.json")))
        self.assertEqual(len(bought["books"]["F"]["open"]), 1)
        self.assertEqual(len(bought["refills"]), 1)
        buys = [r for r in trades(self.d) if r["action"] == "buy"]
        self.assertTrue(buys)
        self.assertTrue(all(float(r["sol"]) == 0.5 for r in buys))
        self.assertLess(bought["books"]["F"]["cash"], 5.0)
        self.assertEqual(bought["books"]["F"]["realized_pnl"], STALL["F"][1])

        twin = _load("scripts/analysis/random_twin_check.py")
        day14 = _load("solana-desk/specs/day14_verdict.py")
        lots = twin.build_closes(trades(self.d))
        self.assertEqual(len(lots), 0)  # the seeded sell has no matching buy; refill rows add none
        seeded = [
            dict(book="F", mint="MintOld", action="buy", time=str(T0 - 10), frac="1", pnl="", cost_model=""),
            dict(book="F", mint="MintOld", action="sell", time=str(T0), frac="1", pnl="-0.11", cost_model=""),
        ] + [r for r in trades(self.d) if r["action"] == "refill"]
        built = twin.build_closes(seeded)
        self.assertEqual(len(built), 1)
        self.assertAlmostEqual(built[0]["ret"], -0.11 / 0.5)
        closes, ok = day14.build_closes(seeded)
        self.assertTrue(ok)
        self.assertEqual(len(closes), 1)
        self.assertAlmostEqual(closes[0]["pnl"], -0.11)

    def test_stall_clears_halts_and_s_opens(self):
        """One step refills, S buys, and the first later mark does not log a new halt."""
        books = {name: _book(cash, pnl) for name, (cash, pnl) in STALL.items()}
        books["F"]["would_halt"] = [dict(day="2026-11-05", ts="2026-11-05T00:00:37Z", book="F", drawdown=0.9528)]
        books["R"]["would_halt"] = [dict(day="2026-11-05", ts="2026-11-05T00:00:37Z", book="R", drawdown=0.9801)]
        books["S"]["peak_equity"] = 10.89800187930826
        books["S"]["would_halt"] = [dict(day="2026-11-05", ts="2026-11-05T00:00:37Z", book="S", drawdown=0.9598)]
        _write(self.d, books)
        now = T0 + 60
        # S only gets a slot when F fills, so the step needs a pass lead and a safety lead.
        self.step(now, [lead(1), lead(2, "safety", "risk_score")])
        state = json.load(open(os.path.join(self.d, "positions.json")))
        event = state["refills"][0]
        for name in "FRS":
            self.assertEqual(state["books"][name]["would_halt"], [], name)
        self.assertEqual(len(state["books"]["S"]["open"]), 1)
        self.assertAlmostEqual(event["books"]["S"]["peak_before"], 10.89800187930826)
        self.assertEqual(event["books"]["S"]["peak_after"], 5.0)
        self.assertEqual(event["books"]["S"]["halt_cleared"], books["S"]["would_halt"])
        self.assertEqual(len(event["books"]["F"]["halt_cleared"]), 1)
        self.mk.ratio[lead(1)["mint"]] = 1.0
        self.mk.ratio[lead(2)["mint"]] = 1.0
        self.step(now + 600, [], run_id="mark")
        marked = json.load(open(os.path.join(self.d, "positions.json")))
        for name in "FRS":
            self.assertEqual(marked["books"][name]["would_halt"], [], name)
        self.assertEqual(len(marked["books"]["S"]["open"]), 1)
        self.assertEqual(len(marked["refills"]), 1)

    def test_readers_ignore_refill_rows(self):
        status = _load("scripts/status/daily_status.py")
        rows = [
            dict(book="F", action="buy", mint="M", time=str(T0), frac="1", pnl="", sol="0.5", cost_model=""),
            dict(book="F", action="sell", mint="M", time=str(T0 + 10), frac="1", pnl="-0.11", sol="0.2", cost_model=""),
            dict(book="F", action="refill", mint="", time=str(T0 + 20), frac="", pnl="", sol="4.528189695", cost_model=""),
        ]
        closed, incomplete = status.book_closes(rows, "F")
        self.assertEqual(incomplete, 0)
        self.assertEqual(len(closed), 1)
        self.assertEqual(closed[0]["pnl"], Decimal("-0.11"))
        stats = fills.window_stats(rows, T0 + 30)
        self.assertEqual(stats["windows"]["7"]["counted_closes"], 0)
        self.assertAlmostEqual(stats["windows"]["7"]["older_net_pnl"], -0.11)
        self.assertNotAlmostEqual(stats["windows"]["7"]["older_net_pnl"], -0.11 + 4.528189695)

    def test_skips_when_any_book_can_still_buy_or_is_open(self):
        books = {name: _book(0.2, -1) for name in "FRS"}
        books["S"]["cash"] = 0.6
        _write(self.d, books)
        self.step(T0 + 60)
        state = json.load(open(os.path.join(self.d, "positions.json")))
        self.assertNotIn("refills", state)
        self.assertEqual(state["books"]["F"]["cash"], 0.2)
        self.assertEqual(state["books"]["S"]["cash"], 0.6)
        self.assertFalse(os.path.exists(os.path.join(self.d, "trades.csv")))

        books = {name: _book(0.2, -1) for name in "FRS"}
        books["F"]["open"] = {"F-old": {"mint": "m", "frac": 1}}
        _write(self.d, books)
        state = fills.load(self.d)
        self.assertIsNone(fills.apply_cash_refill(self.d, state, T0 + 60))
        self.assertNotIn("refills", state)
        self.assertEqual(state["books"]["R"]["cash"], 0.2)
        self.assertEqual(state["books"]["F"]["cash"], 0.2)

    def test_fresh_book_is_unchanged(self):
        self.step(T0, [lead(1)])
        state = json.load(open(os.path.join(self.d, "positions.json")))
        self.assertNotIn("refills", state)
        self.assertGreater(state["books"]["F"]["cash"], 5.0)
        self.assertEqual([r["action"] for r in trades(self.d)], ["buy", "buy"])

    def test_logged_rows_are_not_appended_twice_if_state_was_not_saved(self):
        books = {name: _book(cash, pnl) for name, (cash, pnl) in STALL.items()}
        _write(self.d, books)
        now = T0 + 60
        for name, (cash, _) in STALL.items():
            fills._refill_row(self.d, now, name, 5.0 - cash)
        self.step(now + 30, run_id="retry")
        state = json.load(open(os.path.join(self.d, "positions.json")))
        self.assertEqual(len(state["refills"]), 1)
        self.assertEqual([r["book"] for r in trades(self.d) if r["action"] == "refill"], ["F", "R", "S"])
        for name in "FRS":
            self.assertEqual(state["books"][name]["cash"], 5.0)

    def test_nov25_fires_once_and_leaves_past_trades(self):
        """After the Nov 4 id is stored, a flat book under one ticket tops up to 10 once."""
        self.assertEqual(fills.REFILL_NOV25_ID, "2026-11-25-cash-10")
        self.assertEqual(fills.REFILL_NOV25_CASH, 10.0)
        self.assertEqual(fills.REFILL_CASH, 5.0)
        prior = _nov4_event()
        books = {name: _book(cash, pnl) for name, (cash, pnl) in STALL_10.items()}
        books["F"]["peak_equity"] = 5.0
        books["R"]["peak_equity"] = 5.0
        books["S"]["peak_equity"] = 15.0
        halted = dict(day="2026-11-25", ts="2026-11-25T14:00:00Z", book="S", drawdown=0.9758)
        books["S"]["would_halt"] = [halted]
        _write(self.d, books, refills=[prior])
        ledger.trade(self.d, _sell_row())
        path = os.path.join(self.d, "trades.csv")
        before = open(path, "rb").read()
        now = T0 + 60
        self.step(now)
        after = open(path, "rb").read()
        self.assertTrue(after.startswith(before))
        state = json.load(open(os.path.join(self.d, "positions.json")))
        self.assertEqual([r["id"] for r in state["refills"]], [fills.REFILL_ID, fills.REFILL_NOV25_ID])
        self.assertEqual(state["refills"][0], prior)
        event = state["refills"][1]
        self.assertEqual(event["at"], fills.iso(now))
        self.assertEqual(event["reason"], fills.REFILL_NOV25_REASON)
        self.assertEqual(event["ticket_sol"], 0.5)
        self.assertEqual(event["target_cash"], 10.0)
        for name, (cash, pnl) in STALL_10.items():
            b = state["books"][name]
            self.assertEqual(b["cash"], 10.0)
            self.assertEqual(b["realized_pnl"], pnl)
            self.assertEqual(b["open"], {})
            self.assertEqual(b["closed"], [])
            self.assertEqual(b["peak_equity"], 10.0)
            self.assertEqual(b["would_halt"], [])
            info = event["books"][name]
            self.assertEqual(info["cash_before"], cash)
            self.assertAlmostEqual(info["added"], 10.0 - cash)
            self.assertEqual(info["cash_after"], 10.0)
            self.assertEqual(info["peak_after"], 10.0)
        self.assertEqual(event["books"]["F"]["peak_before"], 5.0)
        self.assertEqual(event["books"]["S"]["peak_before"], 15.0)
        self.assertEqual(event["books"]["S"]["halt_cleared"], [halted])
        rows = trades(self.d)
        old = [r for r in rows if r["symbol"] == "OLD"]
        self.assertEqual(len(old), 1)
        self.assertEqual(old[0]["pnl"], "-0.11")
        self.assertEqual(old[0]["action"], "sell")
        self.assertEqual(old[0]["gross_pnl"], "-0.1")
        self.assertEqual(old[0]["net_pnl"], "-0.11")
        refills = [r for r in rows if r["action"] == "refill"]
        self.assertEqual([r["book"] for r in refills], ["F", "R", "S"])
        for r in refills:
            self.assertEqual(r["why"], event["reason"])
            self.assertEqual(r["pnl"], "")
            self.assertEqual(r["gross_pnl"], "")
            self.assertEqual(r["net_pnl"], "")
            self.assertEqual(r["agent"], "REFILL")
            self.assertEqual(r["time"], str(now))
            self.assertAlmostEqual(float(r["sol"]), event["books"][r["book"]]["added"])
        stats = fills.window_stats(rows, now)
        self.assertEqual(stats["windows"]["7"]["counted_closes"], 0)
        self.assertAlmostEqual(stats["windows"]["7"]["older_net_pnl"], -0.11)
        self.assertEqual(stats["windows"]["7"]["older_closes"], 1)
        paper = json.load(open(os.path.join(self.d, "paper.json")))
        self.assertEqual(paper["ticket_size"], 0.5)
        self.assertEqual([r["id"] for r in paper["refills"]], [fills.REFILL_ID, fills.REFILL_NOV25_ID])
        notes = [s for s in paper["summaries"] if s["type"] == "refill"]
        self.assertEqual(len(notes), 2)
        self.assertIn("F +9.885", notes[1]["note"])
        self.assertIn("R +9.605", notes[1]["note"])
        self.assertIn("S +9.637", notes[1]["note"])
        for name in "FRS":
            self.assertEqual(paper["books"][name]["cash"], 10.0)
            self.assertEqual(paper["books"][name]["realized_pnl"], round(STALL_10[name][1], 9))
        from jsonschema import Draft202012Validator
        sch = json.load(open(os.path.join(REPO, "schema", "paper-book.schema.json")))
        self.assertEqual(list(Draft202012Validator(sch).iter_errors(paper)), [])

        self.step(now + 60)
        again = json.load(open(os.path.join(self.d, "positions.json")))
        self.assertEqual([r["id"] for r in again["refills"]], [fills.REFILL_ID, fills.REFILL_NOV25_ID])
        self.assertEqual([r["book"] for r in trades(self.d) if r["action"] == "refill"], ["F", "R", "S"])
        for name in "FRS":
            self.assertEqual(again["books"][name]["cash"], 10.0)
            self.assertEqual(again["books"][name]["would_halt"], [])
            self.assertEqual(again["books"][name]["realized_pnl"], STALL_10[name][1])

        loaded = fills.load(self.d)
        self.assertIsNone(fills.apply_cash_refill(self.d, loaded, now + 90))
        self.assertEqual(len(loaded["refills"]), 2)

    def test_nov25_stays_done_when_cash_falls_below_a_ticket(self):
        books = {name: _book(cash, pnl) for name, (cash, pnl) in STALL_10.items()}
        _write(self.d, books, refills=[_nov4_event()])
        now = T0 + 60
        self.step(now)
        state = json.load(open(os.path.join(self.d, "positions.json")))
        for name in "FRS":
            state["books"][name]["cash"] = 0.1
            state["books"][name]["open"] = {}
        with open(os.path.join(self.d, "positions.json"), "w") as fh:
            json.dump(state, fh)
        rows_before = [r for r in trades(self.d) if r["action"] == "refill"]
        self.step(now + 60)
        again = json.load(open(os.path.join(self.d, "positions.json")))
        # Nov 25 stays stored. The later Jan 2 id is the one that can still fire.
        self.assertEqual([r["id"] for r in again["refills"]],
                         [fills.REFILL_ID, fills.REFILL_NOV25_ID, fills.REFILL_JAN2_ID])
        self.assertEqual(again["refills"][1]["id"], fills.REFILL_NOV25_ID)
        self.assertEqual([r["why"] for r in trades(self.d) if r["action"] == "refill"][:3],
                         [r["why"] for r in rows_before])
        for name, (_cash, pnl) in STALL_10.items():
            self.assertEqual(again["books"][name]["cash"], 10.0)
            self.assertEqual(again["books"][name]["realized_pnl"], pnl)
        past = [r for r in trades(self.d) if r["action"] == "refill"]
        for r in past:
            self.assertEqual(r["pnl"], "")
        for name in "FRS":
            again["books"][name]["cash"] = 0.1
            again["books"][name]["open"] = {}
        with open(os.path.join(self.d, "positions.json"), "w") as fh:
            json.dump(again, fh)
        self.step(now + 120)
        done = json.load(open(os.path.join(self.d, "positions.json")))
        self.assertEqual([r["id"] for r in done["refills"]],
                         [fills.REFILL_ID, fills.REFILL_NOV25_ID, fills.REFILL_JAN2_ID])
        for name in "FRS":
            self.assertEqual(done["books"][name]["cash"], 0.1)

    def test_nov25_skips_when_any_book_can_still_buy_or_is_open(self):
        books = {name: _book(0.2, -1) for name in "FRS"}
        books["S"]["cash"] = 0.6
        _write(self.d, books, refills=[_nov4_event()])
        self.step(T0 + 60)
        state = json.load(open(os.path.join(self.d, "positions.json")))
        self.assertEqual([r["id"] for r in state["refills"]], [fills.REFILL_ID])
        self.assertEqual(state["books"]["F"]["cash"], 0.2)
        self.assertEqual(state["books"]["S"]["cash"], 0.6)
        self.assertFalse(os.path.exists(os.path.join(self.d, "trades.csv")))

        books = {name: _book(0.2, -1) for name in "FRS"}
        books["F"]["open"] = {"F-old": {"mint": "m", "frac": 1}}
        _write(self.d, books, refills=[_nov4_event()])
        state = fills.load(self.d)
        self.assertIsNone(fills.apply_cash_refill(self.d, state, T0 + 60))
        self.assertEqual([r["id"] for r in state["refills"]], [fills.REFILL_ID])
        self.assertEqual(state["books"]["R"]["cash"], 0.2)
        self.assertEqual(state["books"]["F"]["cash"], 0.2)

    def test_nov25_logged_rows_are_not_appended_twice(self):
        books = {name: _book(cash, pnl) for name, (cash, pnl) in STALL_10.items()}
        _write(self.d, books, refills=[_nov4_event()])
        now = T0 + 60
        for name, (cash, _) in STALL_10.items():
            fills._refill_row(self.d, now, name, fills.REFILL_NOV25_CASH - cash, fills.REFILL_NOV25_REASON)
        self.step(now + 30, run_id="retry")
        state = json.load(open(os.path.join(self.d, "positions.json")))
        self.assertEqual([r["id"] for r in state["refills"]], [fills.REFILL_ID, fills.REFILL_NOV25_ID])
        refills = [r for r in trades(self.d) if r["action"] == "refill"]
        self.assertEqual([r["book"] for r in refills], ["F", "R", "S"])
        for r in refills:
            self.assertEqual(r["why"], fills.REFILL_NOV25_REASON)
            self.assertEqual(r["pnl"], "")
            self.assertEqual(r["gross_pnl"], "")
            self.assertEqual(r["net_pnl"], "")
        for name in "FRS":
            self.assertEqual(state["books"][name]["cash"], 10.0)
        self.step(now + 90)
        self.assertEqual([r["book"] for r in trades(self.d) if r["action"] == "refill"], ["F", "R", "S"])

    def test_jan2_fires_once_and_leaves_past_trades(self):
        """After the Nov 25 id is stored, a flat book under one ticket tops up to 10 once."""
        self.assertEqual(fills.REFILL_JAN2_ID, "2027-01-02-cash-10")
        self.assertEqual(fills.REFILL_JAN2_CASH, 10.0)
        self.assertEqual(fills.REFILL_NOV25_CASH, 10.0)
        prior = [_nov4_event(), _nov25_event()]
        books = {name: _book(cash, pnl) for name, (cash, pnl) in STALL_JAN2.items()}
        books["F"]["peak_equity"] = 14.455376100048777
        books["R"]["peak_equity"] = 10.0
        books["S"]["peak_equity"] = 10.0
        halted = dict(day="2027-01-02", ts="2027-01-02T00:00:45Z", book="F", drawdown=0.9657)
        books["F"]["would_halt"] = [halted]
        _write(self.d, books, refills=prior)
        ledger.trade(self.d, _sell_row())
        path = os.path.join(self.d, "trades.csv")
        before = open(path, "rb").read()
        now = T0 + 60
        self.step(now)
        after = open(path, "rb").read()
        self.assertTrue(after.startswith(before))
        state = json.load(open(os.path.join(self.d, "positions.json")))
        self.assertEqual([r["id"] for r in state["refills"]],
                         [fills.REFILL_ID, fills.REFILL_NOV25_ID, fills.REFILL_JAN2_ID])
        self.assertEqual(state["refills"][0], prior[0])
        self.assertEqual(state["refills"][1], prior[1])
        event = state["refills"][2]
        self.assertEqual(event["at"], fills.iso(now))
        self.assertEqual(event["reason"], fills.REFILL_JAN2_REASON)
        self.assertEqual(event["ticket_sol"], 0.5)
        self.assertEqual(event["target_cash"], 10.0)
        for name, (cash, pnl) in STALL_JAN2.items():
            b = state["books"][name]
            self.assertEqual(b["cash"], 10.0)
            self.assertEqual(b["realized_pnl"], pnl)
            self.assertEqual(b["open"], {})
            self.assertEqual(b["closed"], [])
            self.assertEqual(b["peak_equity"], 10.0)
            self.assertEqual(b["would_halt"], [])
            info = event["books"][name]
            self.assertEqual(info["cash_before"], cash)
            self.assertAlmostEqual(info["added"], 10.0 - cash)
            self.assertEqual(info["cash_after"], 10.0)
            self.assertEqual(info["peak_after"], 10.0)
        self.assertEqual(event["books"]["F"]["peak_before"], 14.455376100048777)
        self.assertEqual(event["books"]["F"]["halt_cleared"], [halted])
        rows = trades(self.d)
        old = [r for r in rows if r["symbol"] == "OLD"]
        self.assertEqual(len(old), 1)
        self.assertEqual(old[0]["pnl"], "-0.11")
        self.assertEqual(old[0]["action"], "sell")
        self.assertEqual(old[0]["gross_pnl"], "-0.1")
        self.assertEqual(old[0]["net_pnl"], "-0.11")
        refills = [r for r in rows if r["action"] == "refill"]
        self.assertEqual([r["book"] for r in refills], ["F", "R", "S"])
        for r in refills:
            self.assertEqual(r["why"], event["reason"])
            self.assertEqual(r["pnl"], "")
            self.assertEqual(r["gross_pnl"], "")
            self.assertEqual(r["net_pnl"], "")
            self.assertEqual(r["agent"], "REFILL")
            self.assertEqual(r["time"], str(now))
            self.assertAlmostEqual(float(r["sol"]), event["books"][r["book"]]["added"])
        stats = fills.window_stats(rows, now)
        self.assertEqual(stats["windows"]["7"]["counted_closes"], 0)
        self.assertAlmostEqual(stats["windows"]["7"]["older_net_pnl"], -0.11)
        self.assertEqual(stats["windows"]["7"]["older_closes"], 1)
        paper = json.load(open(os.path.join(self.d, "paper.json")))
        self.assertEqual(paper["ticket_size"], 0.5)
        self.assertEqual([r["id"] for r in paper["refills"]],
                         [fills.REFILL_ID, fills.REFILL_NOV25_ID, fills.REFILL_JAN2_ID])
        notes = [s for s in paper["summaries"] if s["type"] == "refill"]
        self.assertEqual(len(notes), 3)
        self.assertIn("F +9.5045", notes[2]["note"])
        self.assertIn("R +9.6419", notes[2]["note"])
        self.assertIn("S +9.5647", notes[2]["note"])
        for name in "FRS":
            self.assertEqual(paper["books"][name]["cash"], 10.0)
            self.assertEqual(paper["books"][name]["realized_pnl"], round(STALL_JAN2[name][1], 9))
        from jsonschema import Draft202012Validator
        sch = json.load(open(os.path.join(REPO, "schema", "paper-book.schema.json")))
        self.assertEqual(list(Draft202012Validator(sch).iter_errors(paper)), [])

        self.step(now + 60)
        again = json.load(open(os.path.join(self.d, "positions.json")))
        self.assertEqual([r["id"] for r in again["refills"]],
                         [fills.REFILL_ID, fills.REFILL_NOV25_ID, fills.REFILL_JAN2_ID])
        self.assertEqual([r["book"] for r in trades(self.d) if r["action"] == "refill"], ["F", "R", "S"])
        for name in "FRS":
            self.assertEqual(again["books"][name]["cash"], 10.0)
            self.assertEqual(again["books"][name]["would_halt"], [])
            self.assertEqual(again["books"][name]["realized_pnl"], STALL_JAN2[name][1])

        loaded = fills.load(self.d)
        self.assertIsNone(fills.apply_cash_refill(self.d, loaded, now + 90))
        self.assertEqual(len(loaded["refills"]), 3)

        self.step(now + 120, [lead(1)])
        bought = json.load(open(os.path.join(self.d, "positions.json")))
        self.assertEqual(len(bought["books"]["F"]["open"]), 1)
        self.assertEqual(len(bought["refills"]), 3)
        buys = [r for r in trades(self.d) if r["action"] == "buy"]
        self.assertTrue(buys)
        self.assertTrue(all(float(r["sol"]) == 0.5 for r in buys))
        self.assertLess(bought["books"]["F"]["cash"], 10.0)
        self.assertEqual(bought["books"]["F"]["realized_pnl"], STALL_JAN2["F"][1])

    def test_jan2_stays_done_when_cash_falls_below_a_ticket(self):
        books = {name: _book(cash, pnl) for name, (cash, pnl) in STALL_JAN2.items()}
        _write(self.d, books, refills=[_nov4_event(), _nov25_event()])
        now = T0 + 60
        self.step(now)
        state = json.load(open(os.path.join(self.d, "positions.json")))
        for name in "FRS":
            state["books"][name]["cash"] = 0.1
            state["books"][name]["open"] = {}
        with open(os.path.join(self.d, "positions.json"), "w") as fh:
            json.dump(state, fh)
        rows_before = [r for r in trades(self.d) if r["action"] == "refill"]
        self.step(now + 60)
        again = json.load(open(os.path.join(self.d, "positions.json")))
        self.assertEqual([r["id"] for r in again["refills"]],
                         [fills.REFILL_ID, fills.REFILL_NOV25_ID, fills.REFILL_JAN2_ID])
        self.assertEqual([r["book"] for r in trades(self.d) if r["action"] == "refill"],
                         [r["book"] for r in rows_before])
        for name, (_cash, pnl) in STALL_JAN2.items():
            self.assertEqual(again["books"][name]["cash"], 0.1)
            self.assertEqual(again["books"][name]["realized_pnl"], pnl)
        past = [r for r in trades(self.d) if r["action"] == "refill"]
        for r in past:
            self.assertEqual(r["pnl"], "")

    def test_jan2_skips_when_any_book_can_still_buy_or_is_open(self):
        books = {name: _book(0.2, -1) for name in "FRS"}
        books["S"]["cash"] = 0.6
        _write(self.d, books, refills=[_nov4_event(), _nov25_event()])
        self.step(T0 + 60)
        state = json.load(open(os.path.join(self.d, "positions.json")))
        self.assertEqual([r["id"] for r in state["refills"]], [fills.REFILL_ID, fills.REFILL_NOV25_ID])
        self.assertEqual(state["books"]["F"]["cash"], 0.2)
        self.assertEqual(state["books"]["S"]["cash"], 0.6)
        self.assertFalse(os.path.exists(os.path.join(self.d, "trades.csv")))

        books = {name: _book(0.2, -1) for name in "FRS"}
        books["F"]["open"] = {"F-old": {"mint": "m", "frac": 1}}
        _write(self.d, books, refills=[_nov4_event(), _nov25_event()])
        state = fills.load(self.d)
        self.assertIsNone(fills.apply_cash_refill(self.d, state, T0 + 60))
        self.assertEqual([r["id"] for r in state["refills"]], [fills.REFILL_ID, fills.REFILL_NOV25_ID])
        self.assertEqual(state["books"]["R"]["cash"], 0.2)
        self.assertEqual(state["books"]["F"]["cash"], 0.2)

    def test_jan2_waits_until_nov25_is_stored(self):
        books = {name: _book(cash, pnl) for name, (cash, pnl) in STALL_JAN2.items()}
        _write(self.d, books, refills=[_nov4_event()])
        self.step(T0 + 60)
        state = json.load(open(os.path.join(self.d, "positions.json")))
        self.assertEqual([r["id"] for r in state["refills"]], [fills.REFILL_ID, fills.REFILL_NOV25_ID])
        self.assertEqual(state["refills"][1]["reason"], fills.REFILL_NOV25_REASON)
        for name in "FRS":
            self.assertEqual(state["books"][name]["cash"], 10.0)

    def test_jan2_logged_rows_are_not_appended_twice(self):
        books = {name: _book(cash, pnl) for name, (cash, pnl) in STALL_JAN2.items()}
        _write(self.d, books, refills=[_nov4_event(), _nov25_event()])
        now = T0 + 60
        for name, (cash, _) in STALL_JAN2.items():
            fills._refill_row(self.d, now, name, fills.REFILL_JAN2_CASH - cash, fills.REFILL_JAN2_REASON)
        self.step(now + 30, run_id="retry")
        state = json.load(open(os.path.join(self.d, "positions.json")))
        self.assertEqual([r["id"] for r in state["refills"]],
                         [fills.REFILL_ID, fills.REFILL_NOV25_ID, fills.REFILL_JAN2_ID])
        refills = [r for r in trades(self.d) if r["action"] == "refill"]
        self.assertEqual([r["book"] for r in refills], ["F", "R", "S"])
        for r in refills:
            self.assertEqual(r["why"], fills.REFILL_JAN2_REASON)
            self.assertEqual(r["pnl"], "")
            self.assertEqual(r["gross_pnl"], "")
            self.assertEqual(r["net_pnl"], "")
        for name in "FRS":
            self.assertEqual(state["books"][name]["cash"], 10.0)
        self.step(now + 90)
        self.assertEqual([r["book"] for r in trades(self.d) if r["action"] == "refill"], ["F", "R", "S"])


if __name__ == "__main__":
    unittest.main()
