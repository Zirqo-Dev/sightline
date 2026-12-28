"""Schema checks on synthetic RugCheck, DexScreener, and Jupiter payloads.

No network. Fixtures are invented. Reports must not copy mint ids.
"""

import json
import math
import re
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from tools.collector_checks import (
    check_bundle,
    check_dexscreener,
    check_jupiter,
    check_payload,
    check_rugcheck,
    main,
)

ROOT = Path(__file__).resolve().parents[2]
MINT = "SYNTHMINT00000000000000000000000001"
POOL = "SYNTHPOOL00000000000000000000000001"
SOL = "SYNTHSOL000000000000000000000000001"
QUOTE_MINT = "SYNTHMINT00000000000000000000000002"


def _rug(**overrides):
    row = {
        "mint": MINT,
        "score_normalised": 12,
        "rugged": False,
        "mintAuthority": None,
        "freezeAuthority": None,
        "creator": "SYNTHCREATOR0000000000000000000001",
        "topHolders": [
            {"address": "SYNTHHOLD0000000000000000000000001", "owner": "SYNTHOWNR0000000000000000000000001", "pct": 4.5},
        ],
        "markets": [
            {
                "pubkey": POOL,
                "marketType": "pumpswap",
                "lp": {"lpLockedPct": 100},
            }
        ],
        "token": {"supply": 1_000_000, "decimals": 6},
        "risks": [{"name": "Low Liquidity", "level": "warn", "score": 100}],
        "totalHolders": 20,
        "price": 0.01,
        "totalMarketLiquidity": 5000,
        "creatorBalance": 0,
        "score": 400,
    }
    row.update(overrides)
    return row


def _pair(**overrides):
    row = {
        "chainId": "solana",
        "dexId": "pumpswap",
        "pairAddress": POOL,
        "baseToken": {"address": MINT, "symbol": "SYN"},
        "quoteToken": {"address": SOL, "symbol": "SOL"},
        "priceNative": "0.25",
        "priceUsd": "1.5",
        "pairCreatedAt": 1_700_000_000_000,
        "liquidity": {"usd": 8000, "base": 1_000_000, "quote": 80},
        "txns": {"h1": {"buys": 3, "sells": 2}},
        "fdv": 9000,
        "marketCap": 9000,
    }
    row.update(overrides)
    return row


def _quote(**overrides):
    row = {
        "inputMint": SOL,
        "inAmount": "500000000",
        "outputMint": QUOTE_MINT,
        "outAmount": "23603784947638",
        "swapMode": "ExactIn",
        "slippageBps": 300,
        "priceImpactPct": "0.049",
        "routePlan": [{"percent": 100}],
    }
    row.update(overrides)
    return row


def _codes(report):
    return {(item["code"], item["path"]) for item in report["issues"]}


class RugcheckChecks(unittest.TestCase):
    def test_valid_report_passes(self):
        report = check_rugcheck(_rug())
        self.assertTrue(report["ok"])
        self.assertEqual(report["issue_count"], 0)
        self.assertEqual(report["source"], "rugcheck")
        blob = json.dumps(report)
        self.assertNotIn(MINT, blob)
        self.assertNotIn(POOL, blob)

    def test_missing_required_fields(self):
        payload = _rug()
        del payload["score_normalised"]
        del payload["token"]
        report = check_rugcheck(payload)
        self.assertFalse(report["ok"])
        self.assertIn(("missing_field", "score_normalised"), _codes(report))
        self.assertIn(("missing_field", "token"), _codes(report))

    def test_wrong_types_and_bool_score(self):
        report = check_rugcheck(_rug(score_normalised=True, rugged="no", topHolders={}, markets=None))
        self.assertFalse(report["ok"])
        codes = _codes(report)
        self.assertIn(("bad_type", "score_normalised"), codes)
        self.assertIn(("bad_type", "rugged"), codes)
        self.assertIn(("bad_type", "topHolders"), codes)
        self.assertIn(("bad_type", "markets"), codes)

    def test_score_and_holder_pct_ranges(self):
        high = check_rugcheck(_rug(score_normalised=101))
        self.assertIn(("out_of_range", "score_normalised"), _codes(high))
        low = check_rugcheck(_rug(score_normalised=-1))
        self.assertIn(("out_of_range", "score_normalised"), _codes(low))
        holder = check_rugcheck(_rug(topHolders=[{"pct": 140}]))
        self.assertIn(("out_of_range", "topHolders[0].pct"), _codes(holder))
        nan = check_rugcheck(_rug(score_normalised=math.nan))
        self.assertIn(("bad_type", "score_normalised"), _codes(nan))

    def test_token_decimals_and_lp_lock(self):
        bad_dec = check_rugcheck(_rug(token={"supply": 1, "decimals": 300}))
        self.assertIn(("out_of_range", "token.decimals"), _codes(bad_dec))
        bad_lp = check_rugcheck(_rug(markets=[{"pubkey": POOL, "marketType": "orca", "lp": {"lpLockedPct": -2}}]))
        self.assertIn(("out_of_range", "markets[0].lp.lpLockedPct"), _codes(bad_lp))
        missing_market = check_rugcheck(_rug(markets=[{"marketType": "orca"}]))
        self.assertIn(("missing_field", "markets[0].pubkey"), _codes(missing_market))

    def test_non_object_fails(self):
        report = check_rugcheck(["not", "a", "report"])
        self.assertFalse(report["ok"])
        self.assertIn(("not_object", "$"), _codes(report))


class DexscreenerChecks(unittest.TestCase):
    def test_valid_envelope_list_and_single_pair(self):
        for payload in ({"pairs": [_pair()]}, [_pair()], _pair()):
            report = check_dexscreener(payload)
            self.assertTrue(report["ok"], report)
            self.assertEqual(report["pair_count"], 1)
            self.assertNotIn(MINT, json.dumps(report))

    def test_empty_list_and_null_pairs_are_flagged(self):
        empty_list = check_dexscreener([])
        self.assertFalse(empty_list["ok"])
        self.assertIn(("empty", "$"), _codes(empty_list))
        null_pairs = check_dexscreener({"pairs": None})
        self.assertFalse(null_pairs["ok"])
        self.assertIn(("empty", "pairs"), _codes(null_pairs))
        self.assertEqual(null_pairs["pair_count"], 0)

    def test_empty_pairs_list_is_a_shaped_page(self):
        report = check_dexscreener({"pairs": []})
        self.assertTrue(report["ok"])
        self.assertEqual(report["pair_count"], 0)

    def test_unknown_txn_key_is_not_echoed(self):
        marker = "windowSECRET99"
        report = check_dexscreener(_pair(txns={marker: {"buys": 1, "sells": 1}, "h1": {"buys": 3, "sells": 2}}))
        self.assertFalse(report["ok"])
        self.assertIn(("unknown_key", "pairs[0].txns"), _codes(report))
        self.assertNotIn(marker, json.dumps(report))

    def test_missing_pair_fields(self):
        pair = _pair()
        del pair["pairCreatedAt"]
        del pair["baseToken"]
        report = check_dexscreener({"pairs": [pair]})
        self.assertFalse(report["ok"])
        codes = _codes(report)
        self.assertIn(("missing_field", "pairs[0].pairCreatedAt"), codes)
        self.assertIn(("missing_field", "pairs[0].baseToken"), codes)

    def test_price_and_liquidity_types(self):
        report = check_dexscreener(_pair(priceNative="nope", liquidity={"quote": -1, "base": "x"}))
        codes = _codes(report)
        self.assertIn(("bad_type", "pairs[0].priceNative"), codes)
        self.assertIn(("out_of_range", "pairs[0].liquidity.quote"), codes)
        self.assertIn(("bad_type", "pairs[0].liquidity.base"), codes)

    def test_txn_counts_reject_bool_and_negative(self):
        report = check_dexscreener(_pair(txns={"h1": {"buys": True, "sells": -1}}))
        codes = _codes(report)
        self.assertIn(("bad_type", "pairs[0].txns.h1.buys"), codes)
        self.assertIn(("out_of_range", "pairs[0].txns.h1.sells"), codes)

    def test_created_at_must_be_positive_number(self):
        self.assertIn(("out_of_range", "pairs[0].pairCreatedAt"), _codes(check_dexscreener(_pair(pairCreatedAt=0))))
        self.assertIn(("bad_type", "pairs[0].pairCreatedAt"), _codes(check_dexscreener(_pair(pairCreatedAt="soon"))))

    def test_bonding_pair_without_liquidity_still_schema_ok(self):
        pair = _pair(dexId="pumpfun")
        del pair["liquidity"]
        report = check_dexscreener(pair)
        self.assertTrue(report["ok"], report)

    def test_unknown_envelope_fails(self):
        report = check_dexscreener({"schemaVersion": "1"})
        self.assertIn(("missing_field", "pairs"), _codes(report))


class JupiterChecks(unittest.TestCase):
    def test_valid_quote_and_int_amounts(self):
        self.assertTrue(check_jupiter(_quote())["ok"])
        self.assertTrue(check_jupiter(_quote(inAmount=500000000, outAmount=10, priceImpactPct=0.01))["ok"])
        self.assertFalse(check_jupiter(_quote())["no_route"])

    def test_empty_object_is_no_route(self):
        report = check_jupiter({})
        self.assertTrue(report["ok"])
        self.assertTrue(report["no_route"])

    def test_missing_route_and_amounts(self):
        payload = _quote()
        del payload["outAmount"]
        del payload["routePlan"]
        report = check_jupiter(payload)
        codes = _codes(report)
        self.assertIn(("missing_field", "outAmount"), codes)
        self.assertIn(("missing_field", "routePlan"), codes)

    def test_bad_out_amount_and_empty_route(self):
        self.assertIn(("bad_type", "outAmount"), _codes(check_jupiter(_quote(outAmount="nope"))))
        self.assertIn(("out_of_range", "outAmount"), _codes(check_jupiter(_quote(outAmount="0"))))
        self.assertIn(("empty", "routePlan"), _codes(check_jupiter(_quote(routePlan=[]))))
        self.assertIn(("bad_type", "routePlan[0]"), _codes(check_jupiter(_quote(routePlan=[None]))))
        self.assertIn(("bad_type", "routePlan[0]"), _codes(check_jupiter(_quote(routePlan=["step"]))))

    def test_impact_and_slippage_ranges(self):
        self.assertIn(("out_of_range", "priceImpactPct"), _codes(check_jupiter(_quote(priceImpactPct="1.5"))))
        self.assertIn(("out_of_range", "priceImpactPct"), _codes(check_jupiter(_quote(priceImpactPct="-0.1"))))
        self.assertIn(("bad_type", "priceImpactPct"), _codes(check_jupiter(_quote(priceImpactPct="wide"))))
        self.assertIn(("out_of_range", "slippageBps"), _codes(check_jupiter(_quote(slippageBps=20_000))))
        self.assertIn(("bad_type", "slippageBps"), _codes(check_jupiter(_quote(slippageBps=True))))

    def test_non_object_fails(self):
        self.assertIn(("not_object", "$"), _codes(check_jupiter(None)))


class DispatchAndCli(unittest.TestCase):
    def test_unknown_source(self):
        report = check_payload("otherSECRET", {})
        self.assertFalse(report["ok"])
        self.assertIsNone(report["source"])
        self.assertIn(("unknown_source", "source"), _codes(report))
        self.assertNotIn("otherSECRET", json.dumps(report))

    def test_bundle_requires_a_known_source(self):
        empty = check_bundle({})
        self.assertFalse(empty["ok"])
        mixed = check_bundle({"rugcheck": _rug(), "jupiter": _quote(outAmount="0")})
        self.assertFalse(mixed["ok"])
        self.assertTrue(mixed["reports"]["rugcheck"]["ok"])
        self.assertFalse(mixed["reports"]["jupiter"]["ok"])
        good = check_bundle({"dexscreener": {"pairs": [_pair()]}})
        self.assertTrue(good["ok"])

    def test_bundle_rejects_unknown_keys(self):
        report = check_bundle({"jupiter": {}, "rugCheck": {}})
        self.assertFalse(report["ok"])
        self.assertIn(("unknown_key", "bundle"), _codes(report))
        blob = json.dumps(report)
        self.assertNotIn("rugCheck", blob)
        self.assertTrue(report["reports"]["jupiter"]["ok"])

        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "bundle.json"
        path.write_text(json.dumps({"jupiter": {}, "rugCheck": {}}), encoding="utf-8")
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--bundle", "--file", str(path)])
        self.assertNotEqual(code, 0)
        self.assertEqual(code, 1)
        self.assertNotIn("rugCheck", out.getvalue())

    def test_cli_reads_a_file_and_hides_ids(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "rug.json"
        path.write_text(json.dumps(_rug()), encoding="utf-8")
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--source", "rugcheck", "--file", str(path)])
        self.assertEqual(code, 0, err.getvalue())
        body = json.loads(out.getvalue())
        self.assertTrue(body["ok"])
        self.assertNotIn(MINT, out.getvalue())

        bad = Path(tmp.name) / "jup.json"
        bad.write_text(json.dumps(_quote(outAmount="0")), encoding="utf-8")
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--source", "jupiter", "--file", str(bad)])
        self.assertEqual(code, 1)
        self.assertFalse(json.loads(out.getvalue())["ok"])

    def _cli(self, argv, stdin_text=None):
        out, err = StringIO(), StringIO()
        stdin = StringIO(stdin_text) if stdin_text is not None else None
        with redirect_stdout(out), redirect_stderr(err):
            if stdin is None:
                code = main(argv)
            else:
                old = __import__("sys").stdin
                __import__("sys").stdin = stdin
                try:
                    code = main(argv)
                finally:
                    __import__("sys").stdin = old
        return code, out.getvalue(), err.getvalue()

    def test_malformed_inputs_exit_2(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)

        bad_json = root / "bad.json"
        bad_json.write_text("{not json", encoding="utf-8")
        code, _out, err = self._cli(["--source", "jupiter", "--file", str(bad_json)])
        self.assertEqual(code, 2)
        self.assertIn("could not be read", err)

        raw = root / "latin1.json"
        raw.write_bytes(b"\xff\xfe not utf-8")
        code, _out, err = self._cli(["--source", "jupiter", "--file", str(raw)])
        self.assertEqual(code, 2)
        self.assertNotIn("\xff", err)

        huge = root / "huge.json"
        huge.write_text('{"n": ' + ("1" * 5000) + "}", encoding="utf-8")
        code, _out, err = self._cli(["--source", "rugcheck", "--file", str(huge)])
        self.assertEqual(code, 2)

        deep = root / "deep.json"
        deep.write_text("[" * 20000 + "]" * 20000, encoding="utf-8")
        code, _out, err = self._cli(["--source", "dexscreener", "--file", str(deep)])
        self.assertEqual(code, 2)

        code, _out, err = self._cli(["--source", "jupiter"], stdin_text="{")
        self.assertEqual(code, 2)

    def test_refuses_book_desk_data_and_lst_paths_before_open(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        secret = json.dumps({"onset": 12.5, "d_bps": 77.7, "mint": MINT})

        for name in ("positions.json", "paper.json", "trades.csv", "captures.jsonl"):
            missing = root / "absent" / name
            code, out, err = self._cli(["--source", "rugcheck", "--file", str(missing)])
            self.assertEqual(code, 2, name)
            self.assertIn("refused", err)
            self.assertNotIn("12.5", err)
            self.assertNotIn(MINT, out)

        book = root / "positions.json"
        book.write_text(secret, encoding="utf-8")
        code, out, err = self._cli(["--source", "rugcheck", "--file", str(book)])
        self.assertEqual(code, 2)
        self.assertNotIn("12.5", err)
        self.assertNotIn("77.7", err)
        self.assertNotIn(MINT, err)

        nested = root / "lst-count-data"
        nested.mkdir()
        lst = nested / "payload.json"
        lst.write_text(secret, encoding="utf-8")
        code, out, err = self._cli(["--source", "jupiter", "--file", str(lst)])
        self.assertEqual(code, 2)
        self.assertIn("lst-count-data", err)
        self.assertNotIn("12.5", err)

        desk = root / "desk-data" / "payload.json"
        desk.parent.mkdir()
        desk.write_text(secret, encoding="utf-8")
        code, out, err = self._cli(["--bundle", "--file", str(desk)])
        self.assertEqual(code, 2)
        self.assertIn("desk-data", err)
        self.assertNotIn("77.7", err)
        self.assertNotIn(MINT, out)

        folded_book = root / "POSITIONS.JSON"
        folded_book.write_text(secret, encoding="utf-8")
        code, out, err = self._cli(["--source", "rugcheck", "--file", str(folded_book)])
        self.assertEqual(code, 2)
        self.assertIn("refused", err)
        self.assertNotIn("12.5", err)

        books = root / "Books.json"
        books.write_text(secret, encoding="utf-8")
        code, out, err = self._cli(["--source", "rugcheck", "--file", str(books)])
        self.assertEqual(code, 2)
        self.assertIn("refused", err)

        folded_lst = root / "LST-COUNT-DATA" / "payload.json"
        folded_lst.parent.mkdir()
        folded_lst.write_text(secret, encoding="utf-8")
        code, out, err = self._cli(["--source", "jupiter", "--file", str(folded_lst)])
        self.assertEqual(code, 2)
        self.assertIn("lst-count-data", err)

        folded_desk = root / "Desk-Data" / "payload.json"
        folded_desk.parent.mkdir()
        folded_desk.write_text(secret, encoding="utf-8")
        code, out, err = self._cli(["--bundle", "--file", str(folded_desk)])
        self.assertEqual(code, 2)
        self.assertIn("desk-data", err)

    def test_huge_digit_integers_do_not_crash(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        digits = (309, 400, 4300)

        def huge(n):
            return int("1" * n)

        for n in digits:
            rug_score = _rug(score_normalised=huge(n))
            rug_supply = _rug(token={"supply": huge(n), "decimals": 6})
            pair = _pair(priceUsd=huge(n))
            quote = _quote(priceImpactPct=huge(n))
            cases = (
                ("rugcheck", rug_score, "score_normalised"),
                ("rugcheck", rug_supply, "token.supply"),
                ("dexscreener", pair, "pairs[0].priceUsd"),
                ("jupiter", quote, "priceImpactPct"),
            )
            for source, payload, path in cases:
                blob = json.dumps(payload)
                path_file = root / f"{source}-{path}-{n}.json"
                path_file.write_text(blob, encoding="utf-8")
                for argv, stdin_text in (
                    (["--source", source, "--file", str(path_file)], None),
                    (["--source", source], blob),
                ):
                    code, out, err = self._cli(argv, stdin_text=stdin_text)
                    self.assertIn(code, (0, 1), err)
                    self.assertNotIn("Traceback", err)
                    self.assertNotIn("OverflowError", err)
                    report = json.loads(out)
                    must_fail = path in ("score_normalised", "priceImpactPct") or n >= 400
                    if must_fail:
                        self.assertEqual(code, 1, (source, path, n, report))
                        self.assertFalse(report["ok"], (source, path, n, report))
                        codes = {item["code"] for item in report["issues"] if item["path"] == path}
                        self.assertTrue(codes & {"out_of_range", "bad_type"}, (source, path, n, report))
                    else:
                        self.assertIn(code, (0, 1))

    def test_real_repo_fixtures_pass(self):
        fixtures = ROOT / "solana-desk" / "tests" / "fixtures"
        dex = json.loads((fixtures / "dex_pairs.json").read_text(encoding="utf-8"))
        report = check_dexscreener(dex)
        self.assertTrue(report["ok"], report)
        quote = json.loads((fixtures / "jup_lite_quote.json").read_text(encoding="utf-8"))
        report = check_jupiter(quote)
        self.assertTrue(report["ok"], report)
        for name in (
            "rugcheck_full_SNS8DJ.json",
            "rugcheck_full_5dvXTZ.json",
            "rugcheck_full_7qLou7.json",
            "rugcheck_full_DUxnHr.json",
        ):
            payload = json.loads((fixtures / name).read_text(encoding="utf-8"))
            report = check_rugcheck(payload)
            self.assertTrue(report["ok"], (name, report))
            blob = json.dumps(report)
            mint = payload.get("mint")
            if isinstance(mint, str):
                self.assertNotIn(mint, blob)

    def test_sources_have_no_network(self):
        text = (ROOT / "tools" / "collector_checks.py").read_text(encoding="utf-8")
        banned = re.compile(r"(?m)^\s*(import|from)\s+(urllib|requests|socket|http\.client)\b|urlopen\(")
        self.assertIsNone(banned.search(text))
        self.assertNotIn("pandera", text)
        self.assertNotIn("jsonschema", text)


if __name__ == "__main__":
    unittest.main()
