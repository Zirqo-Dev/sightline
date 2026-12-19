"""Malformed scan mints are not sent to RugCheck or Jupiter.

Desk-data 64fbb37 run 20261105T1930 has one tasks.csv mint of length 42 that
contains the character 0. That cell is not copied. The stand-in has the same
defect. A string of 44 ones is base58 and 44 characters, and it decodes to
44 zero bytes, so length alone is not an address.

A chainId of solana can still carry an EVM-style 0x address. The skip row
keeps a shape tag. The raw string is not stored or printed.
"""
import os
import re
import tempfile
import unittest

from desk import run
from tests.decision_market import _b58_32

# Length 42 and contains 0, which is not in the base58 alphabet.
BAD = "Mint" + ("0" * 38)
# Base58, 44 characters, 44 zero bytes. Not a 32-byte address.
COARSE = "1" * 44
VALID = run.SOL
# Synthetic. 0x and forty a's. Not a wallet.
EVM = "0x" + ("a" * 40)
_OX40 = re.compile(r"0x[0-9a-fA-F]{40}")


def _written_text(path):
    parts = []
    for root, _dirs, files in os.walk(path):
        for name in files:
            with open(os.path.join(root, name), encoding="utf-8", errors="replace") as fh:
                parts.append(fh.read())
    return "\n".join(parts)


def _b58(raw):
    alphabet = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
    n = int.from_bytes(raw, "big")
    chars = []
    while n:
        n, rem = divmod(n, 58)
        chars.append(alphabet[rem])
    pad = len(raw) - len(raw.lstrip(b"\x00"))
    return ("1" * pad) + ("".join(reversed(chars)) or "1")


class SolanaAddress(unittest.TestCase):
    def test_decoded_length_not_character_length(self):
        self.assertEqual(len(BAD), 42)
        self.assertIn("0", BAD)
        self.assertFalse(run.solana_address(BAD))
        self.assertEqual(len(COARSE), 44)
        self.assertTrue(set(COARSE) <= set(run._B58))
        self.assertFalse(run.solana_address(COARSE))
        self.assertTrue(run.solana_address(VALID))
        self.assertTrue(run.solana_address("1" * 32))
        self.assertFalse(run.solana_address(_b58(b"\x11" * 31)))
        self.assertTrue(run.solana_address(_b58_32(b"\x02" + (b"\x11" * 31))))
        self.assertFalse(run.solana_address(""))
        self.assertFalse(run.solana_address(None))

    def test_rejected_mint_tag_hides_the_string(self):
        self.assertEqual(run.rejected_mint_tag(EVM), "invalid:0x40")
        self.assertEqual(run.rejected_mint_tag("0X" + ("a" * 40)), "invalid:0x40")
        self.assertNotIn("a" * 40, run.rejected_mint_tag(EVM))
        self.assertIsNone(_OX40.search(run.rejected_mint_tag(EVM)))
        self.assertEqual(run.rejected_mint_tag(BAD), "invalid:len42")
        self.assertEqual(run.rejected_mint_tag(COARSE), "invalid:len44")
        self.assertEqual(run.rejected_mint_tag(EVM + "b"), "invalid:len43")
        self.assertNotIn("a" * 40, run.rejected_mint_tag(EVM + "b"))
        self.assertNotIn(BAD, run.rejected_mint_tag(BAD))
        self.assertEqual(run.rejected_mint_tag(""), "")
        self.assertEqual(run.rejected_mint_tag(None), "")

    def test_padded_base58_rejected_mint_tag_uses_length(self):
        # "1"*32 is 32 zero bytes and a valid address. These padded strings are not.
        padded = (
            "1" * 31,
            "1" * 33,
            COARSE,
            "11" + _b58(b"\x11" * 31),
        )
        for text in padded:
            self.assertTrue(text.startswith("1"))
            self.assertTrue(set(text) <= set(run._B58))
            self.assertFalse(run.solana_address(text))
            tag = run.rejected_mint_tag(text)
            self.assertEqual(tag, "invalid:len%d" % len(text))
            self.assertNotEqual(tag, text)
            self.assertNotIn(text, tag)

    def _get(self, leads, calls):
        now = 1_793_500_000

        def get(url, headers=None):
            calls.append(url)
            if BAD in url or COARSE in url or EVM in url:
                raise AssertionError("invalid mint was requested")
            if "token-profiles" in url:
                return [{"chainId": "solana", "tokenAddress": m} for m in leads]
            if "token-boosts" in url:
                return []
            if "/latest/dex/tokens/" in url:
                self.assertIn(VALID, url)
                return {"pairs": [dict(
                    chainId="solana", dexId="raydium", pairAddress="P",
                    quoteToken={"address": VALID},
                    baseToken={"address": VALID, "symbol": "SOL"},
                    liquidity={"quote": 500, "usd": 1e5},
                    pairCreatedAt=(now - 3600) * 1000,
                    txns={"h1": {"sells": 5}},
                )]}
            if "rugcheck" in url:
                self.assertIn(VALID, url)
                return {
                    "markets": [{"marketType": "raydium", "pubkey": "P", "lp": {"lpLockedPct": 100}}],
                    "topHolders": [], "score_normalised": 1, "creatorBalance": 0,
                    "token": {"supply": 1},
                }
            if "jup.ag" in url:
                self.assertIn(VALID, url)
                return {"outAmount": "1000000", "priceImpactPct": "0.001", "routePlan": [1]}
            raise AssertionError(url)

        return get, now

    def test_invalid_mint_is_not_requested_and_does_not_pass(self):
        import contextlib
        import csv
        import io
        calls = []
        get, now = self._get([BAD, COARSE, VALID], calls)
        d = tempfile.mkdtemp()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            run.scan(d, get, key=None, now=now, mode="scan", sleep=lambda s: None, v2_log=True)
        self.assertTrue(any("rugcheck" in url and VALID in url for url in calls))
        self.assertTrue(any("jup.ag" in url and VALID in url for url in calls))
        self.assertFalse(any(BAD in url or COARSE in url for url in calls))
        with open(os.path.join(d, "tasks.csv"), newline="") as fh:
            rows = list(csv.DictReader(fh))
        invalid = [row for row in rows if row["reason"] == "invalid_mint"]
        self.assertEqual(len(invalid), 2)
        self.assertEqual([row["mint"] for row in invalid], ["invalid:len42", "invalid:len44"])
        for row in invalid:
            self.assertEqual(row["result"], "skip")
            self.assertEqual(row["skip_type"], "data")
            self.assertEqual(row["fail_reason"], "skip:invalid_mint")
            self.assertFalse(row["fail_reason"].startswith(("rugcheck:", "jupiter:", "dexscreener:")))
            self.assertNotIn(BAD, ",".join(row.values()))
            self.assertNotIn(COARSE, ",".join(row.values()))
        self.assertTrue(any(row["mint"] == VALID and row["result"] == "pass" for row in rows))
        blob = _written_text(d) + out.getvalue() + err.getvalue()
        self.assertNotIn(BAD, blob)
        self.assertNotIn(COARSE, blob)
        with open(os.path.join(d, "v2", "seen.json"), encoding="utf-8") as fh:
            self.assertIn(VALID, fh.read())

    def test_invalid_mint_is_not_paper_traded(self):
        import csv
        import os
        calls = []
        get, now = self._get([BAD], calls)
        d = tempfile.mkdtemp()
        h = run.scan(d, get, key=None, now=now, mode="fill", sleep=lambda s: None)
        self.assertFalse(any("rugcheck" in url or "jup.ag" in url or "/latest/dex/tokens/" in url for url in calls))
        self.assertEqual(h["fill"]["open"]["F"], 0)
        trades = os.path.join(d, "trades.csv")
        if os.path.exists(trades):
            with open(trades, newline="") as fh:
                self.assertEqual([row for row in csv.DictReader(fh) if row["action"] == "buy"], [])

    def test_valid_mint_can_still_be_selected(self):
        calls = []
        get, now = self._get([VALID], calls)
        d = tempfile.mkdtemp()
        h = run.scan(d, get, key=None, now=now, mode="fill", sleep=lambda s: None)
        self.assertTrue(any("rugcheck" in url for url in calls))
        self.assertTrue(any("jup.ag" in url for url in calls))
        self.assertEqual(h["fill"]["open"]["F"], 1)

    def test_evm_shaped_mint_is_tagged_and_not_logged(self):
        import contextlib
        import csv
        import io
        calls = []
        get, now = self._get([EVM, VALID], calls)
        d = tempfile.mkdtemp()
        seen = {}
        real = run.fills.step

        def step(*args, **kwargs):
            seen["leads"] = [dict(row) for row in args[4]]
            return real(*args, **kwargs)

        run.fills.step = step
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                h = run.scan(d, get, key=None, now=now, mode="fill", sleep=lambda s: None, v2_log=True)
        finally:
            run.fills.step = real
        self.assertFalse(any(EVM in url for url in calls))
        self.assertTrue(any(VALID in url for url in calls))
        with open(os.path.join(d, "tasks.csv"), newline="") as fh:
            rows = list(csv.DictReader(fh))
        invalid = [row for row in rows if row["reason"] == "invalid_mint"]
        self.assertEqual(len(invalid), 1)
        row = invalid[0]
        self.assertEqual(row["mint"], "invalid:0x40")
        self.assertEqual(row["result"], "skip")
        self.assertEqual(row["skip_type"], "data")
        self.assertEqual(row["fail_reason"], "skip:invalid_mint")
        joined = ",".join(row.values())
        self.assertNotIn(EVM, joined)
        self.assertNotIn("a" * 40, joined)
        self.assertIsNone(_OX40.search(joined))
        self.assertIsNone(re.search(r"[0-9a-fA-F]{40}", joined))
        passed = [item for item in rows if item["mint"] == VALID]
        self.assertEqual(len(passed), 1)
        self.assertEqual(passed[0]["mint"], VALID)
        self.assertNotEqual(passed[0]["mint"], "invalid:0x40")
        tagged = [item for item in seen["leads"] if item["reason"] == "invalid_mint"]
        self.assertEqual([(item["mint"], item["reason"]) for item in tagged], [("invalid:0x40", "invalid_mint")])
        self.assertTrue(any(item["mint"] == VALID for item in seen["leads"]))
        self.assertNotIn(EVM, repr(seen["leads"]))
        blob = _written_text(d) + out.getvalue() + err.getvalue()
        self.assertNotIn(EVM, blob)
        self.assertNotIn("a" * 40, blob)
        self.assertIsNone(_OX40.search(blob))
        self.assertIn(VALID, blob)
        v2 = _written_text(os.path.join(d, "v2"))
        self.assertTrue(v2)
        self.assertNotIn(EVM, v2)
        self.assertNotIn("a" * 40, v2)
        self.assertIsNone(_OX40.search(v2))
        self.assertIn(VALID, v2)
        self.assertNotIn(EVM, out.getvalue())
        self.assertIn("pass", {item["result"] for item in passed})
        self.assertEqual(h["leads_this_run"], 2)
        self.assertEqual(h["checks"], 2)

    def test_rejected_mints_increment_state_data_failures(self):
        import json
        import time
        calls = []
        rejected = [EVM, COARSE]
        get, now = self._get(rejected + [VALID], calls)
        d = tempfile.mkdtemp()
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        prior = 3
        with open(os.path.join(d, "state.json"), "w", encoding="utf-8") as fh:
            json.dump(dict(day=day, runs=0, checks=0, errors=0, data_failures=prior, slots=[]), fh)
        run.scan(d, get, key=None, now=now, mode="scan", sleep=lambda s: None)
        with open(os.path.join(d, "state.json"), encoding="utf-8") as fh:
            st = json.load(fh)
        self.assertEqual(st["data_failures"] - prior, len(rejected))
        self.assertEqual(st["data_failures"], prior + len(rejected))
        self.assertEqual(st["checks"], len(rejected) + 1)
        blob = _written_text(d)
        self.assertNotIn(EVM, blob)
        self.assertNotIn(COARSE, blob)
        self.assertNotIn("a" * 40, blob)
