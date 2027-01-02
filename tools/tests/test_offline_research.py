"""Offline research tools on synthetic fixtures. No network, no desk books."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.offline_research.bundled_launch import caution_launch, score_launches
from tools.offline_research.common import ResearchError, load_records
from tools.offline_research.liquidity_cost import evaluate_candidate as evaluate_liquidity
from tools.offline_research.liquidity_cost import evaluate_candidates as evaluate_liquidity_candidates
from tools.offline_research.pit_eval import evaluate_signals, score_signal, write_log
from tools.offline_research.rug_auditor import CHECKS, audit_candidate, audit_candidates
from tools.offline_research.wash_roundtrip import score_transaction, score_transactions, subtract_flagged_volume
from tools.offline_research.whale_confirm import RULE, evaluate_candidate as evaluate_whale
from tools.offline_research.whale_confirm import evaluate_candidates as evaluate_whale_candidates

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "offline_research"


class WashRoundTrip(unittest.TestCase):
    def test_same_tx_round_trip_does_not_need_the_same_signer(self):
        report = score_transactions(load_records(FIXTURES / "wash.json"))
        by_id = {row["tx_id"]: row for row in report["rows"]}
        self.assertTrue(by_id["tx-sol-round"]["flagged"])
        self.assertEqual(by_id["tx-sol-round"]["tag"], "same_tx_round_trip")
        self.assertFalse(report["same_signer_required"])
        self.assertTrue(by_id["tx-ada-round"]["flagged"])
        self.assertEqual(report["n_flagged"], 2)
        dumped = json.dumps(report)
        self.assertNotIn("buyer-a", dumped)
        self.assertNotIn("seller-b", dumped)

    def test_one_way_other_pool_net_and_failed_are_clean(self):
        report = score_transactions(load_records(FIXTURES / "wash.json"))
        by_id = {row["tx_id"]: row for row in report["rows"]}
        self.assertFalse(by_id["tx-sol-one-way"]["flagged"])
        self.assertFalse(by_id["tx-sol-other-pool"]["flagged"])
        self.assertFalse(by_id["tx-ada-net"]["flagged"])
        self.assertEqual(by_id["tx-sol-failed"]["tag"], "failed_tx")

    def test_net_tol_is_configurable(self):
        tx = {
            "chain": "solana",
            "tx_id": "tx-tol",
            "legs": [
                {"token": "tok-a", "pool": "pool-a", "side": "buy", "token_amount": 100, "quote_amount": 10},
                {"token": "tok-a", "pool": "pool-a", "side": "sell", "token_amount": 90, "quote_amount": 9},
            ],
        }
        self.assertFalse(score_transaction(tx)["flagged"])
        self.assertTrue(score_transaction(tx, {"net_tol": 0.10})["flagged"])

    def test_optional_volume_output_subtracts_flagged_quote_and_leaves_input(self):
        wash = score_transactions(load_records(FIXTURES / "wash.json"))
        volume_path = FIXTURES / "wash_volume.json"
        before = volume_path.read_text(encoding="utf-8")
        payload = json.loads(before)
        adjusted = subtract_flagged_volume(wash, payload)
        self.assertEqual(volume_path.read_text(encoding="utf-8"), before)
        self.assertEqual(payload, json.loads(before))
        self.assertFalse(adjusted["input_modified"])
        by_pool = {(row["chain"], row["token"], row["pool"]): row for row in adjusted["rows"]}
        sol = by_pool[("solana", "tok-a", "pool-a")]
        self.assertEqual(sol["volume"], 50)
        self.assertAlmostEqual(sol["flagged_quote"], 19.8)
        self.assertAlmostEqual(sol["adjusted_volume"], 30.2)
        ada = by_pool[("cardano", "tok-c", "pool-c")]
        self.assertAlmostEqual(ada["flagged_quote"], 40)
        self.assertAlmostEqual(ada["adjusted_volume"], 60)
        other = by_pool[("solana", "tok-a", "pool-b")]
        self.assertEqual(other["adjusted_volume"], 10)
        self.assertEqual(other["flagged_quote"], 0)
        self.assertNotIn("adjusted_volume", wash)

    def test_repeated_wash_tx_is_counted_once_in_adjusted_volume(self):
        records = load_records(FIXTURES / "wash.json")
        repeated = records + [records[0]]
        wash = score_transactions(repeated)
        payload = json.loads((FIXTURES / "wash_volume.json").read_text(encoding="utf-8"))
        adjusted = subtract_flagged_volume(wash, payload)
        by_pool = {(row["chain"], row["token"], row["pool"]): row for row in adjusted["rows"]}
        sol = by_pool[("solana", "tok-a", "pool-a")]
        self.assertAlmostEqual(sol["flagged_quote"], 19.8)
        self.assertAlmostEqual(sol["adjusted_volume"], 30.2)

    def test_repeated_flagged_tx_does_not_double_summary_counts(self):
        tx = {
            "chain": "solana",
            "tx_id": "tx-repeat",
            "legs": [
                {"token": "tok-a", "pool": "pool-a", "side": "buy", "token_amount": 100, "quote_amount": 5},
                {"token": "tok-a", "pool": "pool-a", "side": "sell", "token_amount": 100, "quote_amount": 5},
            ],
        }
        once = score_transactions([tx])
        twice = score_transactions([tx, tx])
        self.assertEqual(once["n_flagged"], 1)
        self.assertAlmostEqual(once["excluded_quote"], 10)
        self.assertEqual(twice["n_flagged"], 1)
        self.assertAlmostEqual(twice["excluded_quote"], 10)
        payload = {"volumes": [{"chain": "solana", "token": "tok-a", "pool": "pool-a", "volume": 50}]}
        adjusted = subtract_flagged_volume(twice, payload)
        self.assertAlmostEqual(adjusted["rows"][0]["flagged_quote"], 10)
        self.assertAlmostEqual(twice["excluded_quote"], adjusted["rows"][0]["flagged_quote"])

    def test_duplicate_volume_rows_fail_closed(self):
        wash = score_transactions(load_records(FIXTURES / "wash.json"))
        payload = {
            "volumes": [
                {"chain": "solana", "token": "tok-a", "pool": "pool-a", "volume": 50},
                {"chain": "solana", "token": "tok-a", "pool": "pool-a", "volume": 40},
            ]
        }
        with self.assertRaises(ResearchError):
            subtract_flagged_volume(wash, payload)


class BundledLaunch(unittest.TestCase):
    def test_same_slot_or_bundle_is_caution_not_veto(self):
        report = score_launches(load_records(FIXTURES / "bundle.json"))
        by_mint = {row["mint"]: row for row in report["rows"]}
        self.assertFalse(by_mint["mint-clear"]["caution"])
        self.assertEqual(by_mint["mint-clear"]["tag"], "clear")
        self.assertTrue(by_mint["mint-slot"]["caution"])
        self.assertEqual(by_mint["mint-slot"]["reasons"], ["same_slot_buys"])
        self.assertTrue(by_mint["mint-bundle"]["caution"])
        self.assertEqual(by_mint["mint-bundle"]["reasons"], ["same_bundle_buys"])
        for row in report["rows"]:
            self.assertFalse(row["veto"])
        self.assertFalse(report["veto"])
        dumped = json.dumps(report)
        self.assertNotIn("wallet_tag", dumped)
        self.assertNotIn("w1", dumped)

    def test_min_wallets_is_configurable(self):
        launch = {
            "mint": "mint-three",
            "create_slot": 1,
            "buys": [
                {"slot": 1, "wallet_tag": "a"},
                {"slot": 1, "wallet_tag": "b"},
                {"slot": 1, "wallet_tag": "c"},
            ],
        }
        self.assertFalse(caution_launch(launch)["caution"])
        flagged = caution_launch(launch, {"min_wallets": 3, "strong_wallets": 3})
        self.assertTrue(flagged["caution"])
        self.assertEqual(flagged["tag"], "strong_caution")
        self.assertFalse(flagged["veto"])


class PointInTime(unittest.TestCase):
    def test_scores_decision_time_inputs_net_of_costs(self):
        report = evaluate_signals(load_records(FIXTURES / "pit.json"))
        by_id = {row["id"]: row for row in report["rows"]}
        scored = by_id["sig-long"]
        self.assertEqual(scored["status"], "scored")
        self.assertAlmostEqual(scored["gross_return"], 0.2)
        self.assertAlmostEqual(scored["cost_frac"], 0.027)
        self.assertAlmostEqual(scored["net_return"], 0.173)
        self.assertEqual(scored["inputs"]["price"]["as_of"], 1000)
        self.assertEqual(by_id["sig-lookahead"]["status"], "lookahead")
        self.assertEqual(by_id["sig-lookahead"]["lookahead_fields"], ["future_volume"])
        self.assertIsNone(by_id["sig-lookahead"]["net_return"])
        self.assertEqual(by_id["sig-open"]["status"], "unresolved")
        self.assertEqual(report["n_scored"], 1)
        self.assertAlmostEqual(report["mean_net_return"], 0.173)

    def test_later_mark_before_horizon_is_not_used(self):
        signal = {
            "id": "sig-early-mark",
            "chain": "solana",
            "decision_ts": 1000,
            "inputs": {"price": {"value": 1.0, "as_of": 1000}},
            "marks": [{"ts": 1500, "price": 9.0}, {"ts": 87400, "price": 1.1}],
        }
        row = score_signal(signal)
        self.assertEqual(row["exit_price"], 1.1)
        self.assertEqual(row["exit_ts"], 87400)

    def test_log_writes_each_signal_and_outcome(self):
        report = evaluate_signals(load_records(FIXTURES / "pit.json"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pit-log.jsonl"
            write_log(path, report["rows"])
            lines = path.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 3)
        first = json.loads(lines[0])
        self.assertEqual(first["id"], "sig-long")
        self.assertEqual(first["status"], "scored")
        self.assertIn("inputs", first)
        self.assertIn("net_return", first)

    def test_log_appends_instead_of_overwriting(self):
        report = evaluate_signals(load_records(FIXTURES / "pit.json"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pit-log.jsonl"
            write_log(path, report["rows"])
            write_log(path, report["rows"])
            lines = path.read_text(encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 6)
        self.assertEqual(json.loads(lines[0])["id"], "sig-long")
        self.assertEqual(json.loads(lines[3])["id"], "sig-long")

    def test_log_adds_a_missing_final_newline_before_append(self):
        report = evaluate_signals(load_records(FIXTURES / "pit.json"))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pit-log.jsonl"
            path.write_text('{"id":"prior"}', encoding="utf-8")
            write_log(path, report["rows"][:1])
            text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertEqual(len(lines), 2)
        self.assertEqual(json.loads(lines[0])["id"], "prior")
        self.assertEqual(json.loads(lines[1])["id"], "sig-long")
        self.assertTrue(text.endswith("\n"))

    def test_log_refuses_hard_links_before_writing(self):
        report = evaluate_signals(load_records(FIXTURES / "pit.json"))
        with tempfile.TemporaryDirectory() as tmp:
            infile = Path(tmp) / "signals.json"
            infile.write_text((FIXTURES / "pit.json").read_text(encoding="utf-8"), encoding="utf-8")
            before = infile.read_text(encoding="utf-8")
            linked = Path(tmp) / "pit-log.jsonl"
            linked.hardlink_to(infile)
            with self.assertRaises(ResearchError):
                write_log(linked, report["rows"], protected=(infile,))
            self.assertEqual(infile.read_text(encoding="utf-8"), before)
            lone = Path(tmp) / "other.jsonl"
            lone.write_text("{}\n", encoding="utf-8")
            alias = Path(tmp) / "alias.jsonl"
            alias.hardlink_to(lone)
            with self.assertRaises(ResearchError):
                write_log(alias, report["rows"])
            self.assertEqual(lone.read_text(encoding="utf-8"), "{}\n")

    def test_log_refuses_the_input_file_and_protected_files(self):
        report = evaluate_signals(load_records(FIXTURES / "pit.json"))
        with tempfile.TemporaryDirectory() as tmp:
            infile = Path(tmp) / "signals.json"
            infile.write_text((FIXTURES / "pit.json").read_text(encoding="utf-8"), encoding="utf-8")
            before = infile.read_text(encoding="utf-8")
            with self.assertRaises(ResearchError):
                write_log(infile, report["rows"], protected=(infile,))
            self.assertEqual(infile.read_text(encoding="utf-8"), before)
            alias = Path(tmp) / "alias.json"
            alias.symlink_to(infile)
            with self.assertRaises(ResearchError):
                write_log(alias, report["rows"], protected=(infile,))
            self.assertEqual(infile.read_text(encoding="utf-8"), before)
        with self.assertRaises(ResearchError):
            write_log("/tmp/books.json", report["rows"])
        with self.assertRaises(ResearchError):
            write_log("/tmp/desk-data/pit-log.jsonl", report["rows"])

    def test_horizon_and_costs_are_configurable(self):
        signal = {
            "id": "sig-cfg",
            "chain": "cardano",
            "decision_ts": 0,
            "inputs": {"price": {"value": 1.0, "as_of": 0}},
            "marks": [{"ts": 10, "price": 1.1}],
        }
        row = score_signal(signal, {
            "horizon_s": 10,
            "fee_bps_per_side": 0,
            "slippage_bps_per_side": 0,
            "haircut_bps_per_side": 0,
        })
        self.assertEqual(row["status"], "scored")
        self.assertAlmostEqual(row["net_return"], 0.1)


class RugAuditor(unittest.TestCase):
    def test_fixed_order_and_first_named_reject(self):
        report = audit_candidates(load_records(FIXTURES / "rug.json"))
        by_id = {row["id"]: row for row in report["rows"]}
        self.assertEqual(report["order"], list(CHECKS))
        self.assertEqual(by_id["cand-pass"]["decision"], "pass")
        self.assertEqual(by_id["cand-lp"]["reason"], "lp_unlocked")
        self.assertEqual(by_id["cand-lp"]["check"], "lp_pulled_or_unlocked")
        self.assertEqual(by_id["cand-lp"]["value"], 40)
        self.assertEqual(by_id["cand-dev"]["reason"], "dev_holding")
        self.assertEqual(by_id["cand-dev"]["value"], 18)
        self.assertEqual(by_id["cand-missing"]["reason"], "missing_bundled_wallet_count")

    def test_later_checks_do_not_replace_the_first_failure(self):
        candidate = {
            "id": "cand-order",
            "lp_pulled": True,
            "lp_locked_pct": 0,
            "dev_pct": 90,
            "bundled_wallet_count": 40,
            "delegated_drain_pct": 90,
            "mint_authority": "set",
            "freeze_authority": "set",
            "top10_pct": 90,
        }
        row = audit_candidate(candidate)
        self.assertEqual(row["check"], "lp_pulled_or_unlocked")
        self.assertEqual(row["reason"], "lp_pulled")

    def test_thresholds_are_configurable(self):
        candidate = {
            "id": "cand-loose",
            "lp_pulled": False,
            "lp_locked_pct": 80,
            "dev_pct": 4,
            "bundled_wallet_count": 3,
            "delegated_drain_pct": 10,
            "mint_authority": "revoked",
            "freeze_authority": "revoked",
            "top10_pct": 20,
        }
        self.assertEqual(audit_candidate(candidate)["reason"], "lp_unlocked")
        self.assertEqual(audit_candidate(candidate, {"min_lp_locked_pct": 80})["decision"], "pass")


class LiquidityCost(unittest.TestCase):
    def test_named_reasons_for_thin_cost_and_missing(self):
        report = evaluate_liquidity_candidates(load_records(FIXTURES / "liquidity.json"))
        by_id = {row["id"]: row for row in report["rows"]}
        self.assertEqual(by_id["sol-pass"]["decision"], "pass")
        self.assertEqual(by_id["sol-pass"]["reason"], "pass")
        self.assertEqual(by_id["ada-pass"]["decision"], "pass")
        self.assertEqual(by_id["sol-thin"]["decision"], "reject")
        self.assertIn("quote_liquidity_below_min", by_id["sol-thin"]["reasons"])
        self.assertEqual(by_id["ada-thin"]["reasons"], ["quote_liquidity_below_min"])
        self.assertEqual(by_id["sol-cost"]["decision"], "reject")
        self.assertIn("round_trip_cost_above_cap", by_id["sol-cost"]["reasons"])
        self.assertEqual(by_id["sol-missing"]["reasons"], ["missing_quote_liquidity"])
        self.assertEqual(by_id["ada-missing-ticket"]["reasons"], ["missing_ticket_size"])
        self.assertIsNone(by_id["sol-missing"]["round_trip_frac"])

    def test_thresholds_are_configurable(self):
        candidate = {
            "id": "sol-cfg",
            "chain": "solana",
            "quote_liquidity": 8,
            "ticket_size": 0.5,
        }
        self.assertEqual(evaluate_liquidity(candidate)["decision"], "reject")
        loosened = evaluate_liquidity(candidate, {
            "solana_min_quote": 8,
            "max_round_trip_frac": 0.20,
        })
        self.assertEqual(loosened["decision"], "pass")

    def test_supplied_slippage_is_used_when_both_sides_are_present(self):
        candidate = {
            "id": "sol-slip",
            "chain": "solana",
            "quote_liquidity": 80,
            "ticket_size": 0.5,
            "buy_slippage_bps": 10,
            "sell_slippage_bps": 10,
        }
        row = evaluate_liquidity(candidate)
        self.assertEqual(row["slippage_source"], "supplied")
        self.assertAlmostEqual(row["round_trip_frac"], 0.007)
        missing = dict(candidate)
        del missing["sell_slippage_bps"]
        self.assertEqual(evaluate_liquidity(missing)["reasons"], ["missing_slippage"])


class WhaleConfirm(unittest.TestCase):
    def test_whale_activity_cannot_trigger_an_entry_alone(self):
        report = evaluate_whale_candidates(load_records(FIXTURES / "whale.json"))
        by_id = {row["id"]: row for row in report["rows"]}
        self.assertEqual(report["rule"], RULE)
        self.assertFalse(report["whale_can_trigger"])
        self.assertTrue(by_id["sol-confirmed"]["entry_allowed"])
        self.assertEqual(by_id["sol-confirmed"]["reason"], "confirmed")
        self.assertTrue(by_id["sol-independent"]["entry_allowed"])
        self.assertEqual(by_id["sol-independent"]["reason"], "independent_signal")
        self.assertFalse(by_id["sol-whale-only"]["entry_allowed"])
        self.assertEqual(by_id["sol-whale-only"]["reason"], "whale_only")
        self.assertFalse(by_id["ada-smart-only"]["entry_allowed"])
        self.assertEqual(by_id["ada-smart-only"]["reason"], "whale_only")
        self.assertTrue(by_id["ada-confirmed"]["confirmed"])
        self.assertEqual(by_id["ada-missing"]["reasons"], ["missing_independent_signal"])
        for row in report["rows"]:
            self.assertFalse(row["whale_can_trigger"])

    def test_negative_and_whale_derived_independent_signal_fail_closed(self):
        false_string = evaluate_whale({
            "id": "sol-false-string",
            "chain": "solana",
            "independent_signal": "false",
            "whale_activity": True,
        })
        self.assertFalse(false_string["entry_allowed"])
        self.assertFalse(false_string["confirmed"])
        self.assertEqual(false_string["reason"], "whale_only")
        whale_buy = evaluate_whale({
            "id": "sol-whale-buy",
            "chain": "solana",
            "independent_signal": "whale_buy",
            "whale_activity": True,
        })
        self.assertFalse(whale_buy["entry_allowed"])
        self.assertFalse(whale_buy["confirmed"])
        self.assertEqual(whale_buy["reason"], "whale_derived_signal")
        unknown = evaluate_whale({
            "id": "ada-unknown",
            "chain": "cardano",
            "independent_signal": "headline",
            "whale_activity": False,
        })
        self.assertEqual(unknown["reason"], "unknown_independent_signal")
        labeled = evaluate_whale({
            "id": "sol-pass-label",
            "chain": "solana",
            "independent_signal": "pass",
            "whale_activity": True,
        })
        self.assertTrue(labeled["entry_allowed"])
        self.assertEqual(labeled["reason"], "confirmed")

    def test_desk_entry_source_text_does_not_mention_whale_flow(self):
        """Source-text check only: entry-path files are read as text."""
        desk = ROOT / "solana-desk" / "desk"
        entry_files = (
            "run.py",
            "fills.py",
            "books.py",
            "skips.py",
            "observe.py",
            "config.py",
        )
        whale_flow = (desk / "whale_flow.py").read_text(encoding="utf-8")
        self.assertIn("TODO", whale_flow)
        self.assertIn("return False", whale_flow)
        for name in entry_files:
            body = (desk / name).read_text(encoding="utf-8")
            self.assertNotIn("whale_flow", body, name)
        cardano_entry = (
            ROOT / "solada-prefilter" / "prefilter.py",
            ROOT / "solada-prefilter" / "sw01.py",
            ROOT / "solada-prefilter" / "flags.py",
        )
        for path in cardano_entry:
            body = path.read_text(encoding="utf-8")
            self.assertNotIn("whale_flow", body, path.name)
        flags = (ROOT / "solada-prefilter" / "flags.py").read_text(encoding="utf-8")
        self.assertIn("Flag-only", flags)
        sw01 = (ROOT / "solada-prefilter" / "sw01.py").read_text(encoding="utf-8")
        self.assertIn("A codenamed whale-watch wallet bought after launch+24h", sw01)
        self.assertIn("Swarm-flagged at launch", sw01)
        self.assertIn("recorded, not posted", (ROOT / "solada-prefilter" / "README.md").read_text(encoding="utf-8"))


class CliAndGuards(unittest.TestCase):
    def _run(self, args):
        return subprocess.run(
            [sys.executable, "-m", "tools.offline_research", *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_cli_commands_print_json(self):
        config = str(ROOT / "tools" / "offline_research" / "defaults.json")
        wash = self._run(["wash", "--in", str(FIXTURES / "wash.json"), "--config", config])
        wash_volume = self._run([
            "wash", "--in", str(FIXTURES / "wash.json"),
            "--volume", str(FIXTURES / "wash_volume.json"),
        ])
        bundle = self._run(["bundle", "--in", str(FIXTURES / "bundle.json"), "--config", config])
        pit = self._run(["pit", "--in", str(FIXTURES / "pit.json"), "--config", config])
        rug = self._run(["rug", "--in", str(FIXTURES / "rug.json"), "--config", config])
        liquidity = self._run(["liquidity", "--in", str(FIXTURES / "liquidity.json"), "--config", config])
        whale = self._run(["whale", "--in", str(FIXTURES / "whale.json")])
        for proc in (wash, wash_volume, bundle, pit, rug, liquidity, whale):
            self.assertEqual(proc.returncode, 0, proc.stderr)
            json.loads(proc.stdout)
        volume_report = json.loads(wash_volume.stdout)
        self.assertIn("adjusted_volume", volume_report)
        self.assertFalse(volume_report["adjusted_volume"]["input_modified"])
        self.assertNotIn("adjusted_volume", json.loads(wash.stdout))

    def test_refuses_desk_data_and_book_files(self):
        with self.assertRaises(ResearchError):
            load_records("/tmp/desk-data/solana-desk/tasks.json")
        with self.assertRaises(ResearchError):
            load_records("/tmp/paper.json")
        with self.assertRaises(ResearchError):
            load_records("/tmp/books.json")

    def test_cli_log_appends_and_refuses_input_or_books(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "pit-log.jsonl"
            first = self._run(["pit", "--in", str(FIXTURES / "pit.json"), "--log", str(log_path)])
            second = self._run(["pit", "--in", str(FIXTURES / "pit.json"), "--log", str(log_path)])
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(second.returncode, 0, second.stderr)
            lines = log_path.read_text(encoding="utf-8").strip().splitlines()
            self.assertEqual(len(lines), 6)
            infile = Path(tmp) / "signals.json"
            infile.write_text((FIXTURES / "pit.json").read_text(encoding="utf-8"), encoding="utf-8")
            before = infile.read_text(encoding="utf-8")
            same = self._run(["pit", "--in", str(infile), "--log", str(infile)])
            self.assertEqual(same.returncode, 2)
            self.assertIn("refused log path", same.stderr)
            self.assertEqual(infile.read_text(encoding="utf-8"), before)
            books = self._run(["pit", "--in", str(FIXTURES / "pit.json"), "--log", str(Path(tmp) / "books.json")])
            self.assertEqual(books.returncode, 2)
            self.assertIn("refused book file", books.stderr)
            config = Path(tmp) / "pit-config.json"
            config.write_text('{"horizon_s": 86400}', encoding="utf-8")
            same_config = self._run([
                "pit", "--in", str(FIXTURES / "pit.json"),
                "--config", str(config), "--log", str(config),
            ])
            self.assertEqual(same_config.returncode, 2)
            self.assertIn("refused log path", same_config.stderr)
            self.assertEqual(config.read_text(encoding="utf-8"), '{"horizon_s": 86400}')

    def test_bad_chain_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.json"
            path.write_text(json.dumps([{
                "chain": "ethereum",
                "tx_id": "tx-bad",
                "legs": [],
            }]), encoding="utf-8")
            proc = self._run(["wash", "--in", str(path)])
        self.assertEqual(proc.returncode, 2)
        self.assertIn("chain must be solana or cardano", proc.stderr)
