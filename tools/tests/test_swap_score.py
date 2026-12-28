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
        self.assertIn("unscored", table)
        self.assertIn("extra_leg", table)
        self.assertIn("ambiguous_extra_leg", table)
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
        self.assertEqual(strict_outcomes["dust-leg-ignored"][0], "extra_leg")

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

    def test_sol_fee_and_rent_are_not_wrong_amount(self):
        report = score_paths([FIXTURES / "sol_fee_rent.json"])
        self.assertEqual(
            _outcomes(report),
            {
                "sol-buy-fee-rent": ("match", ""),
                "sol-sell-fee": ("match", ""),
            },
        )
        self.assertFalse(report.failing())
        raw = score_paths([FIXTURES / "sol_fee_rent.json"])
        self.assertEqual(raw.total.wrong_amount, 0)

    def test_token_to_token_sol_fee_and_hop_remainder_are_not_spurious(self):
        report = score_paths([FIXTURES / "token_token_fee.json"])
        self.assertEqual(
            _outcomes(report),
            {
                "token-token-sol-fee": ("match", ""),
                "token-token-hop-remainder": ("extra_leg", "extra_leg"),
            },
        )
        self.assertEqual(report.total.spurious, 0)
        self.assertEqual(report.total.match, 1)
        self.assertEqual(report.total.extra_leg, 1)
        self.assertEqual(report.total.wrong_direction, 0)

    def test_wsol_unwrap_close_matches(self):
        report = score_paths([FIXTURES / "wsol_unwrap.json"])
        self.assertEqual(_outcomes(report), {"wsol-unwrap-close": ("match", "")})
        self.assertEqual(report.total.spurious, 0)
        self.assertFalse(report.failing())

    def test_split_fills_and_failed_tx(self):
        report = score_paths([FIXTURES / "split_fills.json"])
        self.assertEqual(
            _outcomes(report),
            {
                "split-fill-buy": ("match", ""),
                "failed-tx-unparsed": ("unscored", "failed_tx"),
            },
        )
        self.assertEqual(report.total.match, 1)
        self.assertEqual(report.total.unscored, 1)

    def test_empty_and_zero_scored_exit_nonzero(self):
        empty = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "swap_score.py"), str(FIXTURES / "empty.json")],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertNotEqual(empty.returncode, 0)
        self.assertEqual(main([str(FIXTURES / "empty.json")]), 1)
        unscored = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "swap_score.py"),
                str(FIXTURES / "not_swap.json"),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        # not_swap scores the spurious parse, so this is a failing scored run.
        self.assertEqual(unscored.returncode, 1)
        only_unscored = {
            "id": "only-unscored",
            "dex": "pool-a",
            "owner": "acct-1",
            "pre": [
                {"mint": "quote-sol", "raw": "1", "decimals": 0},
                {"mint": "mint-alpha", "raw": "1", "decimals": 0},
            ],
            "post": [
                {"mint": "quote-sol", "raw": "2", "decimals": 0},
                {"mint": "mint-alpha", "raw": "2", "decimals": 0},
            ],
            "parsed": None,
        }
        report = score_records([only_unscored])
        self.assertEqual(report.total.scored, 0)
        self.assertEqual(report.total.unscored, 1)
        self.assertTrue(report.failing())

    def test_extra_legs_are_not_wrong_direction(self):
        report = score_paths([FIXTURES / "extra_legs.json"])
        self.assertEqual(
            _outcomes(report),
            {
                "buy-plus-zero-decimal-airdrop": ("extra_leg", "extra_leg"),
                "buy-plus-outgoing-transfer": ("extra_leg", "extra_leg"),
            },
        )
        self.assertEqual(report.total.wrong_direction, 0)
        self.assertEqual(report.total.extra_leg, 2)
        self.assertEqual(report.total.match, 0)
        self.assertFalse(report.failing())
        self.assertEqual(main([str(FIXTURES / "extra_legs.json"), "--json"]), 0)

    def test_wrong_named_extra_mint_fails(self):
        report = score_paths([FIXTURES / "wrong_named_extra.json"])
        self.assertEqual(
            _outcomes(report),
            {
                "parse-names-airdrop-mint": ("ambiguous_extra_leg", "ambiguous_extra_leg"),
                "parse-names-transferred-mint-as-quote": (
                    "ambiguous_extra_leg",
                    "ambiguous_extra_leg",
                ),
            },
        )
        self.assertEqual(report.total.ambiguous_extra_leg, 2)
        self.assertEqual(report.total.extra_leg, 0)
        self.assertTrue(report.failing())
        self.assertEqual(main([str(FIXTURES / "wrong_named_extra.json"), "--json"]), 1)
        airdrop = subprocess.run(
            [
                sys.executable,
                str(ROOT / "tools" / "swap_score.py"),
                str(FIXTURES / "wrong_named_extra.json"),
                "--json",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(airdrop.returncode, 1, airdrop.stderr)

        declared_wrong = {
            "id": "declared-parse-names-airdrop",
            "dex": "pool-a",
            "owner": "acct-1",
            "swap_mints": ["mint-alpha", "quote-sol"],
            "pre": [
                {"mint": "quote-sol", "raw": "1000000000", "decimals": 9},
                {"mint": "mint-alpha", "raw": "0", "decimals": 6},
                {"mint": "mint-airdrop", "raw": "0", "decimals": 0},
            ],
            "post": [
                {"mint": "quote-sol", "raw": "900000000", "decimals": 9},
                {"mint": "mint-alpha", "raw": "2500000", "decimals": 6},
                {"mint": "mint-airdrop", "raw": "3", "decimals": 0},
            ],
            "parsed": {
                "direction": "buy",
                "mint": "mint-airdrop",
                "token_amount": "3",
                "quote_mint": "quote-sol",
                "quote_amount": "0.1",
            },
        }
        scored = score_case(declared_wrong)
        self.assertEqual((scored.outcome, scored.reason), ("wrong_direction", "mints"))

    def test_null_parse_ignores_fee_sized_sol_outflow(self):
        report = score_paths([FIXTURES / "null_fee_airdrop.json"])
        self.assertEqual(
            _outcomes(report),
            {
                "airdrop-plus-fee-sized-sol-out": ("unscored", "not_a_swap"),
                "real-sol-buy-null-parse": ("missed", "no_parse"),
            },
        )
        self.assertEqual(report.total.unscored, 1)
        self.assertEqual(report.total.missed, 1)
        self.assertTrue(report.failing())
        fee_only = score_case(
            {
                "id": "airdrop-plus-fee-sized-sol-out",
                "dex": "pool-a",
                "owner": "acct-1",
                "pre": [
                    {"mint": "quote-sol", "raw": "1000000000", "decimals": 9},
                    {"mint": "mint-airdrop", "raw": "0", "decimals": 0},
                ],
                "post": [
                    {"mint": "quote-sol", "raw": "999995000", "decimals": 9},
                    {"mint": "mint-airdrop", "raw": "3", "decimals": 0},
                ],
                "parsed": None,
            }
        )
        self.assertEqual((fee_only.outcome, fee_only.reason), ("unscored", "not_a_swap"))
        real = score_case(
            {
                "id": "real-sol-buy-null-parse",
                "dex": "pool-a",
                "owner": "acct-1",
                "pre": [
                    {"mint": "quote-sol", "raw": "1000000000", "decimals": 9},
                    {"mint": "mint-alpha", "raw": "0", "decimals": 6},
                ],
                "post": [
                    {"mint": "quote-sol", "raw": "900000000", "decimals": 9},
                    {"mint": "mint-alpha", "raw": "2500000", "decimals": 6},
                ],
                "parsed": None,
            }
        )
        self.assertEqual((real.outcome, real.reason), ("missed", "no_parse"))

    def test_fee_and_rent_bounds(self):
        case = {
            "id": "rent-hide",
            "dex": "pool-a",
            "owner": "acct-1",
            "rent_raw": -10000000,
            "pre": [
                {"mint": "quote-sol", "raw": "1000000000", "decimals": 9},
                {"mint": "mint-alpha", "raw": "0", "decimals": 6},
            ],
            "post": [
                {"mint": "quote-sol", "raw": "910000000", "decimals": 9},
                {"mint": "mint-alpha", "raw": "2500000", "decimals": 6},
            ],
            "parsed": {
                "direction": "buy",
                "mint": "mint-alpha",
                "token_amount": "2.5",
                "quote_mint": "quote-sol",
                "quote_amount": "0.1",
            },
        }
        with self.assertRaises(ScoreError):
            score_case(case)
        case["rent_raw"] = 0
        case["fee_raw"] = -1
        with self.assertRaises(ScoreError):
            score_case(case)
        case["fee_raw"] = 10_000_001
        with self.assertRaises(ScoreError):
            score_case(case)

    def test_rel_tol_cap(self):
        self.assertEqual(main([str(FIXTURES / "exact.json"), "--rel-tol", "0.02"]), 2)
        self.assertEqual(main([str(FIXTURES / "exact.json"), "--rel-tol", "0.01"]), 0)

    def test_abs_tol_cap(self):
        self.assertEqual(main([str(FIXTURES / "exact.json"), "--abs-tol", "1000000"]), 2)
        self.assertEqual(main([str(FIXTURES / "exact.json"), "--abs-tol", "1"]), 2)
        self.assertEqual(main([str(FIXTURES / "exact.json"), "--abs-tol", "0.001"]), 0)

    def test_malformed_inputs_exit_2(self):
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)

        def _run(name: str, data: bytes) -> subprocess.CompletedProcess:
            path = root / name
            path.write_bytes(data)
            return subprocess.run(
                [sys.executable, str(ROOT / "tools" / "swap_score.py"), str(path)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )

        nonfinite = _run("nonfinite.json", b'{"cases":[], "rel_tol": 1e999999999}')
        self.assertEqual(nonfinite.returncode, 2, nonfinite.stderr)
        self.assertNotIn("Traceback", nonfinite.stderr)

        nan = _run("nan.json", b'{"cases":[], "rel_tol": NaN}')
        self.assertEqual(nan.returncode, 2, nan.stderr)

        inf = _run("inf.json", b'{"cases":[], "abs_tol": Infinity}')
        self.assertEqual(inf.returncode, 2, inf.stderr)

        bad_utf = _run("bad-utf.json", b"\xff\xfe{\"cases\":[]}")
        self.assertEqual(bad_utf.returncode, 2, bad_utf.stderr)
        self.assertNotIn("Traceback", bad_utf.stderr)

        huge = "9" * 5000
        huge_int = _run("huge.json", ('{"cases":[], "dust_raw": ' + huge + "}").encode("utf-8"))
        self.assertEqual(huge_int.returncode, 2, huge_int.stderr)
        self.assertNotIn("Traceback", huge_int.stderr)

        deep = _run("deep.json", ("[" * 2000 + "]" * 2000).encode("utf-8"))
        self.assertEqual(deep.returncode, 2, deep.stderr)
        self.assertNotIn("Traceback", deep.stderr)

        dup = _run("dup.json", b'{"cases":[], "cases":[]}')
        self.assertEqual(dup.returncode, 2, dup.stderr)
        self.assertIn("duplicate", dup.stderr)

        overflow = _run(
            "overflow.json",
            b"""{"cases":[{
              "id":"overflow-amount","dex":"pool-a","owner":"acct-1",
              "pre":[{"mint":"quote-sol","raw":"2","decimals":0},{"mint":"mint-alpha","raw":"0","decimals":0}],
              "post":[{"mint":"quote-sol","raw":"1","decimals":0},{"mint":"mint-alpha","raw":"1","decimals":0}],
              "parsed":{"direction":"buy","mint":"mint-alpha","token_amount":"1e999999999","quote_mint":"quote-sol","quote_amount":"1"}
            }]}""",
        )
        self.assertEqual(overflow.returncode, 2, overflow.stderr)
        self.assertNotIn("Traceback", overflow.stderr)
        self.assertNotIn("Traceback", overflow.stdout)

    def test_null_parse_with_extra_legs_is_missed(self):
        import tempfile

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        mixed = root / "missed-plus-match.json"
        mixed.write_text(
            json.dumps(
                {
                    "cases": [
                        {
                            "id": "matched-buy",
                            "dex": "pool-a",
                            "owner": "acct-1",
                            "pre": [
                                {"mint": "quote-sol", "raw": "1000000000", "decimals": 9},
                                {"mint": "mint-alpha", "raw": "0", "decimals": 6},
                            ],
                            "post": [
                                {"mint": "quote-sol", "raw": "900000000", "decimals": 9},
                                {"mint": "mint-alpha", "raw": "2500000", "decimals": 6},
                            ],
                            "parsed": {
                                "direction": "buy",
                                "mint": "mint-alpha",
                                "token_amount": "2.5",
                                "quote_mint": "quote-sol",
                                "quote_amount": "0.1",
                            },
                        },
                        {
                            "id": "missed-buy-plus-airdrop",
                            "dex": "pool-a",
                            "owner": "acct-1",
                            "pre": [
                                {"mint": "quote-sol", "raw": "1000000000", "decimals": 9},
                                {"mint": "mint-alpha", "raw": "0", "decimals": 6},
                                {"mint": "mint-airdrop", "raw": "0", "decimals": 0},
                            ],
                            "post": [
                                {"mint": "quote-sol", "raw": "900000000", "decimals": 9},
                                {"mint": "mint-alpha", "raw": "2500000", "decimals": 6},
                                {"mint": "mint-airdrop", "raw": "3", "decimals": 0},
                            ],
                            "parsed": None,
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        report = score_paths([mixed])
        self.assertEqual(_outcomes(report)["matched-buy"], ("match", ""))
        self.assertEqual(_outcomes(report)["missed-buy-plus-airdrop"], ("missed", "no_parse"))
        proc = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "swap_score.py"), str(mixed), "--json"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 1, proc.stderr)

        token_fee = root / "token-token-fee-null.json"
        token_fee.write_text(
            json.dumps(
                {
                    "cases": [
                        {
                            "id": "missed-token-token-fee",
                            "dex": "pool-b",
                            "owner": "acct-2",
                            "pre": [
                                {"mint": "mint-alpha", "raw": "5000000", "decimals": 6},
                                {"mint": "mint-beta", "raw": "0", "decimals": 6},
                                {"mint": "quote-sol", "raw": "1000000000", "decimals": 9},
                            ],
                            "post": [
                                {"mint": "mint-alpha", "raw": "2000000", "decimals": 6},
                                {"mint": "mint-beta", "raw": "4000000", "decimals": 6},
                                {"mint": "quote-sol", "raw": "999995000", "decimals": 9},
                            ],
                            "parsed": None,
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        fee_report = score_paths([token_fee])
        self.assertEqual(_outcomes(fee_report)["missed-token-token-fee"], ("missed", "no_parse"))
        self.assertTrue(fee_report.failing())

    def test_module_stays_offline(self):
        source = (ROOT / "tools" / "swap_score.py").read_text(encoding="utf-8")
        for banned in ("urllib", "socket", "http.client", "requests", "subprocess"):
            self.assertNotIn(banned, source)


if __name__ == "__main__":
    unittest.main()
