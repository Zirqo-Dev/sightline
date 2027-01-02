"""Daily status JSON. Offline. Missing inputs stay null."""
import csv
import importlib.util
import json
import os
import shutil
import tempfile
import unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
MINT = "1" * 32
MINT_B = "2" * 32


def valid_twin(marker=1):
    return {
        "analysis": "random_twin",
        "marker": marker,
        "cost_model": "v3-exit-aware",
        "data_ref": "origin/desk-data:solana-desk",
        "sample": {"post_v3": 3, "pre_v3": 0, "mixed_excluded": 0},
        "scans": {
            "n": 4,
            "first": "20261102T0000",
            "last": "20261102T0400",
            "first_t": "2026-11-02T00:00:00Z",
            "last_t": "2026-11-02T04:00:00Z",
        },
    }


def load_mod():
    path = os.path.join(ROOT, "scripts", "status", "daily_status.py")
    spec = importlib.util.spec_from_file_location("daily_status", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


status = load_mod()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def trade_row(when, book, action, frac, pnl, why, mint, symbol, sol="0.5", cost_model=""):
    return {
        "time": str(when), "book": book, "agent": "EXIT" if action == "sell" else "EXECUTE",
        "mint": mint, "symbol": symbol, "action": action, "frac": str(frac), "sol": sol,
        "quote_px": "1", "impact_pct": "", "fee_sol": "0.00001", "haircut_pct": "0.6",
        "why": why, "pnl": "" if pnl is None else str(pnl), "check_delay_s": "0", "stale": "0",
        "cost_model": cost_model,
    }


class DailyStatusTest(unittest.TestCase):
    def setUp(self):
        self.data = tempfile.mkdtemp()
        self.out = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.data, True)
        self.addCleanup(shutil.rmtree, self.out, True)

    def fixture(self, extra_sell=None, symbol="AAA", steps=0):
        header = list(trade_row(0, "F", "buy", 1, None, "pass", MINT, "AAA"))
        rows = [
            trade_row(100, "F", "buy", 1, None, "pass", MINT, "AAA"),
            trade_row(200, "F", "sell", 1, "-0.1", "hard_stop", MINT, "AAA"),
            trade_row(100, "F", "buy", 1, None, "pass", MINT_B, "BBB"),
            trade_row(300, "F", "sell", 1, "0.2", "take_profit_40", MINT_B, "BBB"),
            trade_row(100, "R", "buy", 1, None, "random_match", MINT, "AAA"),
            trade_row(400, "R", "sell", 1, "-0.25", "hard_stop", MINT, "AAA"),
        ]
        if extra_sell:
            rows.append(extra_sell)
        path = os.path.join(self.data, "solana-desk", "trades.csv")
        write(path, "")
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=header)
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
        positions = {
            "last_run_ts": 1762051200,
            "books": {
                "F": {"open": {"F-1-open": {
                    "mint": MINT, "symbol": symbol, "opened": 1762051200,
                    "frac": 1, "steps": steps, "why": "pass",
                }}, "closed": []},
                "R": {"open": {}, "closed": []},
                "S": {"open": {}, "closed": []},
            },
        }
        write(os.path.join(self.data, "solana-desk", "positions.json"), json.dumps(positions))
        health = {
            "day": "2026-11-02", "loop_ran": True, "runs": 4, "expected_runs": 48,
            "checks": 10, "error_rate": 0.0, "data_failure_rate": 0.1, "void_day": False,
            "ai": False, "last_run_utc": "20261102T0400", "mode": "fill",
            "data_fail_by_source": {"rugcheck": 0, "jupiter": 1, "dexscreener": 0},
        }
        write(os.path.join(self.data, "solana-desk", "health.json"), json.dumps(health))
        paper = {
            "schema_version": 2, "desk": "solada", "book": "solada", "unit": "ADA",
            "open": [],
            "closed": [{
                "id": "T1", "ticker": "AAA", "status": "closed",
                "opened_at": "2026-10-01T00:00:00Z", "closed_at": "2026-10-02T00:00:00Z",
                "result": {"pct": -10, "pnl": -10},
            }],
            "tests": [{
                "id": "EST-01", "title": "Established", "status": "active",
                "registered_at": "2026-11-01T16:58:00-05:00",
                "exit": "7 days, or the kill line",
                "tickets": [{
                    "id": "EST-OPEN", "ticker": "BBB", "status": "open",
                    "opened_at": "2026-11-01T00:00:00Z",
                }],
            }],
        }
        write(os.path.join(self.data, "solada", "paper.json"), json.dumps(paper))
        write(os.path.join(self.data, "reports", "random_twin_2026-11-01.json"), json.dumps({"n": 1}))
        write(os.path.join(self.data, "reports", "random_twin_2026-11-02.json"), json.dumps(valid_twin(marker=2)))

    def build(self, **kw):
        date = kw.pop("date", "2026-11-02")
        return status.build(ROOT, self.data, date, kw.get("as_of"))

    def test_books_checkpoints_and_sources(self):
        self.fixture()
        doc = self.build()
        book = doc["books"]["F"]
        mixed = book["all_closes"]
        self.assertEqual(mixed["n"]["value"], 2)
        self.assertEqual(mixed["n"]["source"], "solana-desk/trades.csv")
        self.assertEqual(mixed["total_pnl_sol"]["value"], "0.100000000")
        self.assertEqual(mixed["mean"]["value"], "0.100000000")
        self.assertEqual(mixed["mean"]["percent"], "10.000000000")
        self.assertEqual(mixed["median"]["value"], "0.100000000")
        self.assertEqual(mixed["ticket_logged_lots"]["value"], 2)
        self.assertEqual(mixed["ticket_assumed_lots"]["value"], 0)
        self.assertIn("buy row's sol", mixed["ticket_assumption"])
        self.assertIn("pre-v3 and post-v3", mixed["note"])
        self.assertEqual(book["post_v3"]["n"]["value"], 0)
        self.assertEqual(book["ticket_sol"]["value"], "0.500000000")
        self.assertEqual(book["open_count"]["value"], 1)
        pos = book["open_positions"][0]
        self.assertEqual(pos["exit_codes"], [
            "pool_gone", "no_route_3x", "hard_stop", "liquidity_pulled", "time_stop", "take_profit_40",
        ])
        self.assertNotIn("trailing_stop", pos["exit_codes"])
        self.assertEqual(doc["books"]["R"]["all_closes"]["mean"]["value"], "-0.500000000")
        self.assertEqual(doc["books"]["R"]["not_overlapping_f"]["n"]["value"], 0)
        self.assertEqual(doc["books"]["R"]["not_overlapping_f"]["overlapping_f"]["value"], 1)
        self.assertTrue(doc["books"]["R"]["not_overlapping_f"]["diagnostic_only"])
        self.assertIn("Diagnostic only", doc["books"]["R"]["not_overlapping_f"]["diagnostic_note"])
        self.assertIn("Diagnostic only", doc["books"]["R"]["not_overlapping_f"]["note"])
        self.assertEqual(doc["books"]["S"]["all_closes"]["n"]["value"], 0)
        self.assertIsNone(doc["books"]["S"]["all_closes"]["mean"]["value"])
        self.assertIn("no closes", doc["books"]["S"]["all_closes"]["mean"]["reason"])
        day14 = doc["checkpoints"]["day14_verdict"]
        self.assertEqual(day14["at"]["value"], "2026-11-11T15:00:00Z")
        self.assertEqual(day14["days"]["value"], 9)
        day28 = doc["checkpoints"]["day28_checkpoint"]
        self.assertEqual(day28["at"]["value"], "2026-11-25T15:00:00Z")
        self.assertEqual(day28["at"]["source"], "scripts/status/daily_status.py DAY28_AT")
        self.assertEqual(day28["days"]["value"], 23)
        self.assertEqual(doc["random_twin"]["source"], "reports/random_twin_2026-11-02.json")
        self.assertEqual(doc["random_twin"]["root"], "data")
        self.assertEqual(doc["random_twin"]["value"]["marker"], 2)
        self.assertEqual(doc["random_twin"]["checked"]["cost_model"], "v3-exit-aware")
        self.assertEqual(doc["random_twin"]["checked"]["date"], "2026-11-02")
        self.assertFalse(doc["freshness"]["stale"])
        self.assertEqual(
            doc["freshness"]["rule"],
            "stale when the newest Solana desk timestamp is older than 19:00 America/Toronto on the Toronto date of 00:40 UTC on the report date",
        )
        self.assertIn("solada", doc["freshness"])
        self.assertIn("king", doc["freshness"])
        self.assertTrue(doc["freshness"]["solada"]["diagnostic_only"])
        self.assertTrue(doc["freshness"]["king"]["diagnostic_only"])
        match = doc["random_twin"]["books_match"]
        self.assertTrue(match["diagnostic_only"])
        self.assertFalse(match["match"])
        est = next(row for row in doc["registered_tests"] if row.get("id") == "EST-01")
        self.assertEqual(est["close_count"]["value"], 0)
        self.assertIsNone(est["mean_return_after_costs"]["value"])
        self.assertEqual(est["open_positions"][0]["exit_rule"], "7 days, or the kill line")
        self.assertIsNone(est["open_positions"][0]["exit_codes"])
        solada = next(row for row in doc["ledgers"] if row.get("id") == "solada")
        self.assertEqual(solada["close_count"]["value"], 1)
        self.assertEqual(solada["mean_stored_pct"]["value"], "-10.000000000")
        self.assertIsNone(solada["mean_return_after_costs"]["value"])
        self.assertIn("not label it as after costs", solada["mean_return_after_costs"]["reason"])
        health = doc["feed_health"]["solana_desk"]["fields"]
        self.assertEqual(health["data_failure_rate"], 0.1)
        self.assertEqual(health["data_fail_by_source"]["jupiter"], 1)
        self.assertFalse(health["ai"])
        paths = {row["path"]: row for row in doc["sources"]}
        self.assertTrue(paths["solana-desk/trades.csv"]["used"])
        self.assertTrue(paths["solana-desk/desk/config.py"]["used"])
        self.assertEqual(len(paths["solana-desk/trades.csv"]["sha256"]), 64)
        text = status.dumps(doc)
        self.assertIsNone(status.BANNED.search(text))
        one = status.dumps(self.build())
        self.assertEqual(text, one)

    def test_trailing_exit_and_withheld_symbol(self):
        self.fixture(symbol="bad symbol", steps=1)
        doc = self.build()
        pos = doc["books"]["F"]["open_positions"][0]
        self.assertIn("trailing_stop", pos["exit_codes"])
        self.assertIn("take_profit_100", pos["exit_codes"])
        self.assertNotIn("take_profit_40", pos["exit_codes"])
        self.assertIsNone(pos["symbol"])
        self.assertNotIn("bad symbol", status.dumps(doc))

    def test_blank_pnl_does_not_invent_a_mean(self):
        self.fixture(extra_sell=trade_row(500, "S", "sell", 1, None, "hard_stop", MINT, "AAA"))
        doc = self.build()
        book = doc["books"]["S"]
        self.assertIsNone(book["all_closes"]["value"])
        self.assertIn("blank pnl", book["all_closes"]["reason"])
        self.assertEqual(book["incomplete_rows"]["value"], 1)

    def test_missing_inputs_are_null(self):
        doc = self.build()
        for book in ("F", "R", "S"):
            self.assertIsNone(doc["books"][book]["all_closes"]["value"])
            self.assertIn("trades.csv is missing", doc["books"][book]["all_closes"]["reason"])
            self.assertIsNone(doc["books"][book]["open_count"]["value"])
        self.assertEqual(doc["random_twin"]["root"], "repo")
        self.assertEqual(doc["random_twin"]["checked"]["date"], "2026-11-02")
        self.assertEqual(doc["random_twin"]["checked"]["cost_model"], "v3-exit-aware")
        self.assertIn("solana-desk", doc["random_twin"]["checked"]["universe"])
        self.assertEqual(doc["checkpoints"]["day14_verdict"]["days"]["value"], 9)
        names = [row["path"] for row in doc["sources"] if not row["used"]]
        self.assertIn("solana-desk/trades.csv", names)
        self.assertNotIn("reports/random_twin_*.json", names)

    def test_twin_only_in_repo_checkout(self):
        repo = tempfile.mkdtemp()
        data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, repo, True)
        self.addCleanup(shutil.rmtree, data, True)
        write(os.path.join(repo, "solana-desk", "desk", "config.py"), 'COST_MODEL = "v3-exit-aware"\nTICKET_SOL = 0.5\n')
        write(os.path.join(repo, "reports", "random_twin_2026-11-02.json"), json.dumps(valid_twin()))
        found = status.random_twin(status.Roots(repo, data))
        self.assertEqual(found["root"], "repo")
        self.assertEqual(found["checked"]["post_v3"], 3)
        self.assertIsNone(found["reason"])

    def test_twin_metadata_mismatch_is_null(self):
        repo = tempfile.mkdtemp()
        data = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, repo, True)
        self.addCleanup(shutil.rmtree, data, True)
        write(os.path.join(repo, "solana-desk", "desk", "config.py"), 'COST_MODEL = "v3-exit-aware"\n')
        bad = valid_twin()
        bad["cost_model"] = "pre-v3"
        write(os.path.join(repo, "reports", "random_twin_2026-11-02.json"), json.dumps(bad))
        found = status.random_twin(status.Roots(repo, data))
        self.assertIsNone(found["value"])
        self.assertIn("cost_model", found["reason"])
        bad = valid_twin()
        bad["scans"]["last_t"] = "2026-11-01T04:00:00Z"
        write(os.path.join(repo, "reports", "random_twin_2026-11-02.json"), json.dumps(bad))
        found = status.random_twin(status.Roots(repo, data))
        self.assertIsNone(found["value"])
        self.assertIn("filename date", found["reason"])
        bad = valid_twin()
        bad["data_ref"] = "somewhere-else"
        write(os.path.join(data, "reports", "random_twin_2026-11-03.json"), json.dumps(bad))
        bad["scans"]["last_t"] = "2026-11-03T00:00:00Z"
        write(os.path.join(data, "reports", "random_twin_2026-11-03.json"), json.dumps(bad))
        found = status.random_twin(status.Roots(repo, data))
        self.assertIsNone(found["value"])
        self.assertIn("universe", found["reason"])

    def test_post_v3_applies_the_void_window(self):
        self.fixture()
        void_open = int(status.parse_time("2026-10-31T02:00:00Z"))
        kept_open = int(status.parse_time("2026-11-02T01:00:00Z"))
        rows = [
            trade_row(void_open, "F", "buy", 1, None, "pass", MINT, "AAA", cost_model="v3-exit-aware"),
            trade_row(void_open + 10, "F", "sell", 1, "-0.2", "hard_stop", MINT, "AAA", cost_model="v3-exit-aware"),
            trade_row(kept_open, "F", "buy", 1, None, "pass", MINT_B, "BBB", cost_model="v3-exit-aware"),
            trade_row(kept_open + 10, "F", "sell", 1, "0.1", "time_stop", MINT_B, "BBB", cost_model="v3-exit-aware"),
            trade_row(kept_open, "R", "buy", 1, None, "random_match", "3" * 32, "CCC", sol="", cost_model="v3-exit-aware"),
            trade_row(kept_open + 10, "R", "sell", 1, "-0.05", "hard_stop", "3" * 32, "CCC", cost_model="v3-exit-aware"),
        ]
        path = os.path.join(self.data, "solana-desk", "trades.csv")
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
        doc = self.build()
        post = doc["books"]["F"]["post_v3"]
        self.assertEqual(post["n"]["value"], 1)
        self.assertEqual(post["excluded_void_entry"]["value"], 1)
        self.assertEqual(post["mean"]["value"], "0.200000000")
        self.assertEqual(post["cost_model"], "v3-exit-aware")
        self.assertEqual(post["void_window"]["start"], "2026-10-31T01:30:00Z")
        lone = doc["books"]["R"]["not_overlapping_f"]
        self.assertEqual(lone["n"]["value"], 1)
        self.assertEqual(lone["ticket_assumed_lots"]["value"], 1)
        self.assertEqual(lone["mean"]["value"], "-0.100000000")
        self.assertTrue(lone["diagnostic_only"])
        later = self.build(date="2026-11-03")
        self.assertTrue(later["freshness"]["stale"])
        self.assertEqual(later["freshness"]["expected_evening"], "2026-11-03T00:00:00Z")

    def test_days_follow_the_report_date(self):
        doc = status.build(ROOT, self.data, "2026-11-11")
        self.assertEqual(doc["checkpoints"]["day14_verdict"]["days"]["value"], 0)
        self.assertEqual(doc["checkpoints"]["day28_checkpoint"]["days"]["value"], 14)
        self.assertEqual(doc["checkpoints"]["day28_checkpoint"]["at"]["value"], status.DAY28_AT)
        later = status.build(ROOT, self.data, "2026-11-26")
        self.assertEqual(later["checkpoints"]["day14_verdict"]["days"]["value"], -15)
        self.assertEqual(later["checkpoints"]["day28_checkpoint"]["days"]["value"], -1)

    def test_writes_dated_and_latest(self):
        self.fixture()
        doc = self.build(as_of="2026-11-02T04:00:00Z")
        self.assertEqual(doc["as_of"]["value"], "2026-11-02T04:00:00Z")
        self.assertEqual(doc["as_of"]["source"], "cli --as-of")
        dated, latest = status.write_report(doc, self.out, "2026-11-02")
        self.assertTrue(dated.endswith("daily_status_2026-11-02.json"))
        self.assertTrue(latest.endswith("daily_status_latest.json"))
        with open(dated, encoding="utf-8") as fh:
            left = fh.read()
        with open(latest, encoding="utf-8") as fh:
            right = fh.read()
        self.assertEqual(left, right)
        self.assertEqual(json.loads(left)["books"]["F"]["all_closes"]["n"]["value"], 2)

    def test_repo_ledgers_match_their_files(self):
        doc = self.build()
        for rel, book_id in (
            ("solada/pumpfun/paper.json", "pumpfun"),
            ("nft/paper.json", "nft"),
        ):
            with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
                paper = json.load(fh)
            closed = [row for row in paper.get("closed") or [] if row.get("closed_at")]
            ledger = next(row for row in doc["ledgers"] if row.get("id") == book_id)
            self.assertEqual(ledger["close_count"]["value"], len(closed))
            self.assertEqual(ledger["close_count"]["source"], rel)

    def test_workflow_is_daily_and_after_the_desk_run(self):
        path = os.path.join(ROOT, ".github", "workflows", "daily-status.yml")
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("scripts/status/daily_status.py", text)
        self.assertIn("desk-data", text)
        self.assertIn("cron:", text)
        self.assertNotIn("founder", text.lower())
        self.assertIn("secrets.PRIVACY_GUARD_PATTERNS", text)
        self.assertIn("secrets.PRIVACY_IDENTITY_HASHES", text)
        self.assertIn("secrets.SIGHTLINE_PRIVATE_TOKEN", text)
        self.assertIn("secrets.RUGGER_ID_PEPPER", text)
        self.assertNotIn("does not need", text)

    def test_missing_overlap_is_still_diagnostic_only(self):
        doc = self.build()
        block = doc["books"]["R"]["not_overlapping_f"]
        self.assertIsNone(block["value"])
        self.assertTrue(block["diagnostic_only"])
        self.assertIn("Diagnostic only", block["diagnostic_note"])

    def test_twin_books_match_and_mismatch(self):
        self.fixture()
        opened = int(status.parse_time("2026-11-02T01:00:00Z"))
        rows = [
            trade_row(opened, "F", "buy", 1, None, "pass", MINT, "AAA", cost_model="v3-exit-aware"),
            trade_row(opened + 10, "F", "sell", 1, "-0.1", "hard_stop", MINT, "AAA", cost_model="v3-exit-aware"),
            trade_row(opened, "R", "buy", 1, None, "random_match", MINT_B, "BBB", cost_model="v3-exit-aware"),
            trade_row(opened + 20, "R", "sell", 1, "0.05", "time_stop", MINT_B, "BBB", cost_model="v3-exit-aware"),
        ]
        path = os.path.join(self.data, "solana-desk", "trades.csv")
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
        twin = valid_twin()
        twin["sample"] = {"post_v3": 2, "pre_v3": 0, "mixed_excluded": 0}
        twin["books"] = {
            "F": {
                "n": 1,
                "opened_first": "2026-11-02T01:00:00Z",
                "opened_last": "2026-11-02T01:00:00Z",
                "closed_last": "2026-11-02T01:00:10Z",
            },
            "R": {
                "n": 1,
                "opened_first": "2026-11-02T01:00:00Z",
                "opened_last": "2026-11-02T01:00:00Z",
                "closed_last": "2026-11-02T01:00:20Z",
            },
            "S": {"n": 0, "opened_first": None, "opened_last": None, "closed_last": None},
        }
        write(os.path.join(self.data, "reports", "random_twin_2026-11-02.json"), json.dumps(twin))
        doc = self.build()
        match = doc["random_twin"]["books_match"]
        self.assertIsNotNone(doc["random_twin"]["value"])
        self.assertTrue(match["match"])
        self.assertTrue(match["n_match"])
        self.assertTrue(match["window_match"])
        self.assertEqual(match["books"]["F"]["n"], 1)
        self.assertEqual(match["twin_sample_post_v3"], 2)
        twin["books"]["F"]["n"] = 9
        twin["books"]["F"]["closed_last"] = "2026-11-02T02:00:00Z"
        write(os.path.join(self.data, "reports", "random_twin_2026-11-02.json"), json.dumps(twin))
        mismatched = self.build()["random_twin"]["books_match"]
        self.assertFalse(mismatched["match"])
        self.assertFalse(mismatched["n_match"])
        self.assertFalse(mismatched["window_match"])
        self.assertIn("F n twin 9 books 1", mismatched["reason"])

    def test_freshness_reports_solada_and_king_inputs(self):
        self.fixture()
        write(os.path.join(self.data, "solada", "pulse.json"), json.dumps({
            "updated_at": "2026-11-02T03:00:00Z",
        }))
        write(os.path.join(self.data, "solada", "log.json"), json.dumps({
            "asof": "2026-11-02T03:00:00Z",
        }))
        write(os.path.join(self.data, "solada", "pumpfun", "paper.json"), json.dumps({
            "open": [],
            "closed": [{"id": "P1", "status": "closed", "opened_at": "2026-11-02T02:00:00Z", "closed_at": "2026-11-02T03:10:00Z"}],
        }))
        write(os.path.join(self.data, "solada-prefilter", "last-run.json"), json.dumps({
            "at": "2026-11-02T03:20:00Z", "data_failures": {},
        }))
        write(os.path.join(self.data, "nft", "pulse.json"), json.dumps({
            "updated_at": "2026-11-02T03:00:00Z",
        }))
        write(os.path.join(self.data, "nft", "log.json"), json.dumps({
            "asof": "2026-11-02T03:00:00Z",
        }))
        write(os.path.join(self.data, "nft", "paper.json"), json.dumps({
            "open": [],
            "closed": [{"id": "N1", "status": "closed", "opened_at": "2026-11-02T02:00:00Z", "closed_at": "2026-11-02T03:05:00Z", "result": {"pct": -1}}],
        }))
        paper = {
            "schema_version": 2, "desk": "solada", "book": "solada", "unit": "ADA",
            "open": [],
            "closed": [{
                "id": "T1", "ticker": "AAA", "status": "closed",
                "opened_at": "2026-11-02T02:00:00Z", "closed_at": "2026-11-02T03:00:00Z",
                "result": {"pct": -10, "pnl": -10},
            }],
        }
        write(os.path.join(self.data, "solada", "paper.json"), json.dumps(paper))
        doc = self.build()
        self.assertFalse(doc["freshness"]["stale"])
        self.assertFalse(doc["freshness"]["solada"]["stale"])
        self.assertFalse(doc["freshness"]["king"]["stale"])
        solada_paths = {row["path"] for row in doc["freshness"]["solada"]["inputs"]}
        king_paths = {row["path"] for row in doc["freshness"]["king"]["inputs"]}
        self.assertEqual(solada_paths, {
            "solada/pulse.json", "solada/log.json", "solada/paper.json",
            "solada/pumpfun/paper.json", "solada-prefilter/last-run.json",
        })
        self.assertEqual(king_paths, {"nft/pulse.json", "nft/log.json", "nft/paper.json"})
        write(os.path.join(self.data, "solada", "pulse.json"), json.dumps({
            "updated_at": "2026-10-23T19:10:00-04:00",
        }))
        write(os.path.join(self.data, "nft", "pulse.json"), json.dumps({
            "updated_at": "2026-10-19T19:41:04-04:00",
        }))
        stale = self.build()
        self.assertFalse(stale["freshness"]["stale"])
        self.assertTrue(stale["freshness"]["solada"]["stale"])
        self.assertTrue(stale["freshness"]["king"]["stale"])
        solada_pulse = next(row for row in stale["freshness"]["solada"]["inputs"] if row["path"] == "solada/pulse.json")
        king_pulse = next(row for row in stale["freshness"]["king"]["inputs"] if row["path"] == "nft/pulse.json")
        self.assertTrue(solada_pulse["stale"])
        self.assertTrue(king_pulse["stale"])

    def _fresh_side_inputs(self):
        write(os.path.join(self.data, "solada", "pulse.json"), json.dumps({
            "updated_at": "2026-11-02T03:00:00Z",
        }))
        write(os.path.join(self.data, "solada", "log.json"), json.dumps({
            "asof": "2026-11-02T03:00:00Z",
        }))
        write(os.path.join(self.data, "solada", "pumpfun", "paper.json"), json.dumps({
            "open": [],
            "closed": [{"id": "P1", "status": "closed", "opened_at": "2026-11-02T02:00:00Z", "closed_at": "2026-11-02T03:10:00Z"}],
        }))
        write(os.path.join(self.data, "solada-prefilter", "last-run.json"), json.dumps({
            "at": "2026-11-02T03:20:00Z", "data_failures": {},
        }))
        write(os.path.join(self.data, "nft", "pulse.json"), json.dumps({
            "updated_at": "2026-11-02T03:00:00Z",
        }))
        write(os.path.join(self.data, "nft", "log.json"), json.dumps({
            "asof": "2026-11-02T03:00:00Z",
        }))
        write(os.path.join(self.data, "nft", "paper.json"), json.dumps({
            "open": [],
            "closed": [{"id": "N1", "status": "closed", "opened_at": "2026-11-02T02:00:00Z", "closed_at": "2026-11-02T03:05:00Z", "result": {"pct": -1}}],
        }))
        write(os.path.join(self.data, "solada", "paper.json"), json.dumps({
            "schema_version": 2, "desk": "solada", "book": "solada", "unit": "ADA",
            "open": [],
            "closed": [{
                "id": "T1", "ticker": "AAA", "status": "closed",
                "opened_at": "2026-11-02T02:00:00Z", "closed_at": "2026-11-02T03:00:00Z",
                "result": {"pct": -10, "pnl": -10},
            }],
        }))

    def test_out_of_range_log_timestamp_does_not_crash_the_report(self):
        self.fixture()
        self._fresh_side_inputs()
        write(os.path.join(self.data, "solada", "log.json"), json.dumps({"asof": 10 ** 20}))
        write(os.path.join(self.data, "nft", "log.json"), json.dumps({"asof": -(10 ** 20)}))
        doc = self.build()
        self.assertEqual(doc["kind"], "sightline_daily_status")
        self.assertEqual(doc["books"]["F"]["all_closes"]["n"]["value"], 2)
        self.assertIsNone(doc["freshness"]["solada"]["stale"])
        self.assertIsNone(doc["freshness"]["king"]["stale"])
        solada_log = next(row for row in doc["freshness"]["solada"]["inputs"] if row["path"] == "solada/log.json")
        king_log = next(row for row in doc["freshness"]["king"]["inputs"] if row["path"] == "nft/log.json")
        self.assertIsNone(solada_log["stale"])
        self.assertIsNone(king_log["stale"])
        self.assertIsNone(solada_log["as_of"])
        self.assertIsNone(king_log["as_of"])
        self.assertEqual(status.parse_time(10 ** 20), float(10 ** 20))
        self.assertIsNone(status.diagnostic_epoch(10 ** 20))
        self.assertIsNone(status.diagnostic_epoch(float("inf")))
        self.assertIsNone(status.diagnostic_epoch(float("nan")))
        write(os.path.join(self.data, "solada", "log.json"), json.dumps({"asof": 10 ** 400}))
        huge = self.build()
        self.assertEqual(huge["kind"], "sightline_daily_status")
        huge_log = next(row for row in huge["freshness"]["solada"]["inputs"] if row["path"] == "solada/log.json")
        self.assertIsNone(huge_log["stale"])
        self.assertIsNone(huge_log["as_of"])
        self.assertIsNone(status.diagnostic_epoch(10 ** 400))

    def test_future_timestamps_are_not_treated_as_fresh(self):
        self.fixture()
        self._fresh_side_inputs()
        write(os.path.join(self.data, "solada", "log.json"), json.dumps({
            "asof": "2099-01-01T00:00:00Z",
        }))
        write(os.path.join(self.data, "nft", "log.json"), json.dumps({
            "asof": "2099-01-01T00:00:00Z",
        }))
        doc = self.build(as_of="2026-11-02T04:00:00Z")
        self.assertIsNot(doc["freshness"]["solada"]["stale"], False)
        self.assertIsNot(doc["freshness"]["king"]["stale"], False)
        solada_log = next(row for row in doc["freshness"]["solada"]["inputs"] if row["path"] == "solada/log.json")
        king_log = next(row for row in doc["freshness"]["king"]["inputs"] if row["path"] == "nft/log.json")
        self.assertIsNot(solada_log["stale"], False)
        self.assertIsNot(king_log["stale"], False)
        self.assertIn("future", solada_log["reason"])
        self.assertIn("future", king_log["reason"])
        self.assertNotEqual(doc["freshness"]["solada"]["as_of"], "2099-01-01T00:00:00Z")
        self.assertNotEqual(doc["freshness"]["king"]["as_of"], "2099-01-01T00:00:00Z")

    def test_default_cutoff_accepts_a_log_five_minutes_after_other_evidence(self):
        self.fixture()
        self._fresh_side_inputs()
        write(os.path.join(self.data, "solada", "log.json"), json.dumps({
            "asof": "2026-11-02T04:05:00Z",
        }))
        write(os.path.join(self.data, "nft", "log.json"), json.dumps({
            "asof": "2026-11-02T04:05:00Z",
        }))
        doc = self.build()
        self.assertIsNone(doc["as_of"]["reason"])
        solada_log = next(row for row in doc["freshness"]["solada"]["inputs"] if row["path"] == "solada/log.json")
        king_log = next(row for row in doc["freshness"]["king"]["inputs"] if row["path"] == "nft/log.json")
        self.assertFalse(solada_log["stale"])
        self.assertFalse(king_log["stale"])
        self.assertIsNone(solada_log["reason"])
        self.assertIsNone(king_log["reason"])
        self.assertEqual(solada_log["as_of"], "2026-11-02T04:05:00Z")
        self.assertEqual(king_log["as_of"], "2026-11-02T04:05:00Z")

    def test_explicit_historical_as_of_is_the_future_cutoff(self):
        self.fixture()
        self._fresh_side_inputs()
        write(os.path.join(self.data, "solada", "log.json"), json.dumps({
            "asof": "2026-11-02T04:05:00Z",
        }))
        write(os.path.join(self.data, "nft", "log.json"), json.dumps({
            "asof": "2026-11-02T04:05:00Z",
        }))
        doc = self.build(as_of="2026-11-02T04:00:00Z")
        self.assertEqual(doc["as_of"]["source"], "cli --as-of")
        solada_log = next(row for row in doc["freshness"]["solada"]["inputs"] if row["path"] == "solada/log.json")
        king_log = next(row for row in doc["freshness"]["king"]["inputs"] if row["path"] == "nft/log.json")
        self.assertIsNot(solada_log["stale"], False)
        self.assertIsNot(king_log["stale"], False)
        self.assertIn("future", solada_log["reason"])
        self.assertIn("future", king_log["reason"])

    def test_injected_diagnostic_exception_does_not_stop_the_report(self):
        self.fixture()
        original = status.solada_freshness

        def boom(*_args, **_kwargs):
            raise RuntimeError("injected diagnostic failure")

        status.solada_freshness = boom
        self.addCleanup(setattr, status, "solada_freshness", original)
        doc = self.build()
        self.assertEqual(doc["kind"], "sightline_daily_status")
        self.assertEqual(doc["books"]["F"]["all_closes"]["n"]["value"], 2)
        self.assertIsNone(doc["freshness"]["solada"]["value"])
        self.assertIn("diagnostic failed", doc["freshness"]["solada"]["reason"])
        self.assertTrue(doc["freshness"]["solada"]["diagnostic_only"])
        self.assertIn("king", doc["freshness"])

    def test_solana_freshness_matches_main_behavior(self):
        self.fixture()
        doc = self.build()
        self.assertFalse(doc["freshness"]["stale"])
        self.assertIsNone(doc["freshness"]["reason"])
        self.assertEqual(doc["freshness"]["desk_as_of"], "2026-11-02T04:00:00Z")
        self.assertEqual(doc["freshness"]["desk_as_of_source"], "solana-desk/health.json last_run_utc")
        self.assertEqual(
            doc["freshness"]["rule"],
            "stale when the newest Solana desk timestamp is older than 19:00 America/Toronto on the Toronto date of 00:40 UTC on the report date",
        )
        self.assertEqual(status.parse_time(1762051200), 1762051200.0)
        self.assertEqual(status.parse_time(float("inf")), float("inf"))
        later = self.build(date="2026-11-03")
        self.assertTrue(later["freshness"]["stale"])
        self.assertEqual(later["freshness"]["reason"], "the newest Solana desk timestamp is older than the expected evening run")

    def test_offline_twin_n_matches_f_post_v3_39(self):
        """Synthetic stand-in for the first-run check. Does not dispatch a workflow."""
        alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZ"
        opened = int(status.parse_time("2026-11-02T01:00:00Z"))
        rows = []
        for i in range(39):
            mint = "1" * 30 + alphabet[i // 32] + alphabet[i % 32]
            rows.append(trade_row(opened + i * 60, "F", "buy", 1, None, "pass", mint, "AAA", cost_model="v3-exit-aware"))
            rows.append(trade_row(opened + i * 60 + 10, "F", "sell", 1, "-0.1", "hard_stop", mint, "AAA", cost_model="v3-exit-aware"))
        header = list(rows[0])
        path = os.path.join(self.data, "solana-desk", "trades.csv")
        write(path, "")
        with open(path, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=header)
            writer.writeheader()
            for row in rows:
                writer.writerow(row)
        write(os.path.join(self.data, "solana-desk", "positions.json"), json.dumps({
            "last_run_ts": opened + 40 * 60,
            "books": {"F": {"open": {}, "closed": []}, "R": {"open": {}, "closed": []}, "S": {"open": {}, "closed": []}},
        }))
        write(os.path.join(self.data, "solana-desk", "health.json"), json.dumps({
            "day": "2026-11-02", "loop_ran": True, "runs": 4, "expected_runs": 48,
            "checks": 10, "error_rate": 0.0, "data_failure_rate": 0.0, "void_day": False,
            "ai": False, "last_run_utc": "20261102T0400", "mode": "fill",
            "data_fail_by_source": {"rugcheck": 0, "jupiter": 0, "dexscreener": 0},
        }))
        twin = valid_twin()
        twin["sample"] = {"post_v3": 39, "pre_v3": 0, "mixed_excluded": 0}
        twin["books"] = {
            "F": {
                "n": 39,
                "opened_first": status.fmt_time(opened),
                "opened_last": status.fmt_time(opened + 38 * 60),
                "closed_last": status.fmt_time(opened + 38 * 60 + 10),
            },
            "R": {"n": 0, "opened_first": None, "opened_last": None, "closed_last": None},
            "S": {"n": 0, "opened_first": None, "opened_last": None, "closed_last": None},
        }
        twin["scans"]["last_t"] = "2026-11-02T04:00:00Z"
        write(os.path.join(self.data, "reports", "random_twin_2026-11-02.json"), json.dumps(twin))
        doc = self.build()
        self.assertIsNotNone(doc["random_twin"]["value"])
        self.assertIsNone(doc["random_twin"]["reason"])
        self.assertEqual(doc["books"]["F"]["post_v3"]["n"]["value"], 39)
        self.assertEqual(doc["random_twin"]["value"]["books"]["F"]["n"], 39)
        self.assertEqual(doc["random_twin"]["checked"]["post_v3"], 39)
        match = doc["random_twin"]["books_match"]
        self.assertTrue(match["diagnostic_only"])
        self.assertTrue(match["match"])
        self.assertEqual(match["books"]["F"]["n"], 39)
        self.assertEqual(match["books"]["F"]["status_post_v3_n"], 39)
        self.assertTrue(match["window_match"])
        workflow = os.path.join(ROOT, ".github", "workflows", "daily-status.yml")
        with open(workflow, encoding="utf-8") as fh:
            text = fh.read()
        self.assertIn("workflow_dispatch:", text)


if __name__ == "__main__":
    unittest.main()
