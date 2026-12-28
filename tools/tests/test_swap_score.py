"""Swap-parser scores on synthetic balance fixtures. No network."""

import json
import subprocess
import sys
import unittest
from decimal import Decimal
from pathlib import Path

from tools.swap_score import (
    ScoreError,
    format_json,
    format_table,
    main,
    score_case,
    score_paths,
    score_records,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "swap_score"


def _outcomes(report):
    return {case.id: (case.outcome, case.reason) for case in report.cases}


def _dex(report, name):
    for row in report.dexes:
        if row.dex == name:
            return row
    raise AssertionError(name)


class SwapScore(unittest.TestCase):
    def test_exact_matches(self):
        report = score_paths([FIXTURES / "exact.json"])
        self.assertEqual(
            _outcomes(report),
            {
                "exact-buy": ("match", ""),
                "exact-sell": ("match", ""),
                "exact-summed-accounts": ("match", ""),
                "exact-equivalent-sell-label": ("match", ""),
            },
        )
        self.assertEqual(report.total.match, 4)
        self.assertEqual(report.total.scored, 4)
        self.assertFalse(report.failing())

    def test_missed_swaps(self):
        report = score_paths([FIXTURES / "missed.json"])
        self.assertEqual(
            _outcomes(report),
            {
                "missed-buy": ("missed", "no_parse"),
                "missed-sell": ("missed", "no_parse"),
            },
        )
        self.assertEqual(_dex(report, "pool-a").missed, 1)
        self.assertEqual(_dex(report, "pool-b").missed, 1)
        self.assertEqual(report.total.missed, 2)
        self.assertTrue(report.failing())

    def test_wrong_amounts(self):
        report = score_paths([FIXTURES / "wrong_amount.json"])
        self.assertEqual(
            _outcomes(report),
            {
                "wrong-token-amount": ("wrong_amount", "token"),
                "wrong-quote-amount": ("wrong_amount", "quote"),
            },
        )
        self.assertEqual(report.total.wrong_amount, 2)
        self.assertEqual(report.total.match, 0)

    def test_wrong_directions(self):
        report = score_paths([FIXTURES / "wrong_direction.json"])
        self.assertEqual(
            _outcomes(report),
            {
                "buy-parsed-as-sell": ("wrong_direction", "sign"),
                "sell-parsed-as-buy": ("wrong_direction", "sign"),
                "wrong-mint-set": ("wrong_direction", "mints"),
            },
        )
        self.assertEqual(_dex(report, "pool-a").wrong_direction, 2)
        self.assertEqual(_dex(report, "pool-b").wrong_direction, 1)
        self.assertEqual(report.total.wrong_direction, 3)

    def test_multi_dex_aggregation(self):
        report = score_paths([FIXTURES / "multi_dex.json"])
        self.assertEqual([row.dex for row in report.dexes], ["pool-a", "pool-b", "pool-c"])
        pool_a = _dex(report, "pool-a")
        self.assertEqual((pool_a.scored, pool_a.match, pool_a.missed), (2, 1, 1))
        pool_b = _dex(report, "pool-b")
        self.assertEqual(
            (pool_b.scored, pool_b.wrong_amount, pool_b.wrong_direction),
            (2, 1, 1),
        )
        pool_c = _dex(report, "pool-c")
        self.assertEqual((pool_c.scored, pool_c.match), (1, 1))
        total = report.total
        self.assertEqual(
            (
                total.scored,
                total.match,
                total.missed,
                total.wrong_amount,
                total.wrong_direction,
            ),
            (5, 2, 1, 1, 1),
        )
        table = format_table(report)
        self.assertIn("wrong_amount", table)
        self.assertIn("wrong_direction", table)
        self.assertIn("TOTAL", table)
        payload = json.loads(format_json(report))
        self.assertEqual(payload["total"]["match"], 2)
        self.assertEqual(payload["total"]["missed"], 1)
        self.assertEqual(payload["dexes"][1]["dex"], "pool-b")

    def test_tolerance_handling(self):
        report = score_paths([FIXTURES / "tolerance.json"])
        self.assertEqual(
            _outcomes(report),
            {
                "within-rel-tol": ("match", ""),
                "beyond-rel-tol": ("wrong_amount", "token"),
                "dust-leg-ignored": ("match", ""),
                "within-abs-tol": ("match", ""),
                "beyond-abs-tol": ("wrong_amount", "token"),
            },
        )
        self.assertEqual(report.total.match, 3)
        self.assertEqual(report.total.wrong_amount, 2)
        strict = score_paths([FIXTURES / "tolerance.json"], rel_tol=Decimal(0), dust_raw=0)
        strict_outcomes = _outcomes(strict)
        self.assertEqual(strict_outcomes["within-rel-tol"][0], "wrong_amount")
        self.assertEqual(strict_outcomes["dust-leg-ignored"][0], "spurious")

    def test_not_a_swap_is_unscored_or_spurious(self):
        report = score_paths([FIXTURES / "not_swap.json"])
        self.assertEqual(
            _outcomes(report),
            {
                "liquidity-not-scored": ("unscored", "not_a_swap"),
                "liquidity-parsed-as-swap": ("spurious", "not_a_swap"),
            },
        )
        self.assertEqual(report.total.unscored, 1)
        self.assertEqual(report.total.spurious, 1)
        self.assertEqual(report.total.scored, 1)
        self.assertTrue(report.failing())

    def test_cli_prints_table_and_json(self):
        proc = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "swap_score.py"), str(FIXTURES / "multi_dex.json")],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn("pool-a", proc.stdout)
        self.assertIn("TOTAL", proc.stdout)
        table, raw_json = proc.stdout.split("\n\n", 1)
        self.assertIn("wrong_direction", table)
        payload = json.loads(raw_json)
        self.assertEqual(payload["total"]["scored"], 5)
        self.assertEqual(payload["total"]["match"], 2)
        quiet = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "swap_score.py"),
                str(FIXTURES / "exact.json"),
                "--json",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(quiet.returncode, 0, quiet.stderr)
        exact = json.loads(quiet.stdout)
        self.assertEqual(exact["total"]["match"], 4)
        self.assertNotIn("TOTAL", quiet.stdout.split("{", 1)[0])

    def test_cli_table_only_and_bad_fixture(self):
        table_only = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "swap_score.py"),
                str(FIXTURES / "exact.json"),
                "--table",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(table_only.returncode, 0, table_only.stderr)
        self.assertTrue(table_only.stdout.startswith("dex"))
        self.assertNotIn("{", table_only.stdout)
        bad = FIXTURES / "exact.json"
        self.assertEqual(main([str(bad), "--rel-tol", "-1"]), 2)
        missing = FIXTURES / "missing.json"
        self.assertEqual(main([str(missing)]), 2)

    def test_bad_json_does_not_echo_the_file(self):
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "broken.json"
        path.write_text('{"cases": [{"id": "secret-marker-777"', encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "swap_score.py"), str(path)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 2)
        self.assertIn("swap-score:", proc.stderr)
        self.assertNotIn("secret-marker-777", proc.stderr)
        self.assertNotIn("secret-marker-777", proc.stdout)

    def test_library_rejects_duplicate_ids_and_total_dex(self):
        case = {
            "id": "dup",
            "dex": "pool-a",
            "owner": "acct-1",
            "pre": [
                {"mint": "quote-sol", "raw": "2", "decimals": 0},
                {"mint": "mint-alpha", "raw": "0", "decimals": 0},
            ],
            "post": [
                {"mint": "quote-sol", "raw": "1", "decimals": 0},
                {"mint": "mint-alpha", "raw": "1", "decimals": 0},
            ],
            "parsed": {
                "direction": "buy",
                "mint": "mint-alpha",
                "token_amount": "1",
                "quote_mint": "quote-sol",
                "quote_amount": "1",
            },
        }
        with self.assertRaises(ScoreError):
            score_records([case, dict(case)])
        bad = dict(case)
        bad["id"] = "total-dex"
        bad["dex"] = "TOTAL"
        with self.assertRaises(ScoreError):
            score_case(bad)

    def test_module_stays_offline(self):
        source = (ROOT / "tools" / "swap_score.py").read_text(encoding="utf-8")
        for banned in ("urllib", "socket", "http.client", "requests", "subprocess"):
            self.assertNotIn(banned, source)


if __name__ == "__main__":
    unittest.main()
