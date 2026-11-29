"""RugCheck upstream report failures retry, then skip the lead.

A 400 unable to generate report, or a timeout, is the provider failing.
That lead is not entered. It does not void the day. Other data failures still do.
"""
import csv, inspect, io, json, os, sys, tempfile, unittest, urllib.error
from desk import run
from tests.decision_market import address_n

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import data_health_alert as alert  # noqa: E402

NOW = 1793500000
TOK = "1000000000"


def mint(i):
    return address_n(7000 + i)


def http(code, body=b""):
    if isinstance(body, str):
        body = body.encode()
    return urllib.error.HTTPError(
        "https://api.rugcheck.xyz/v1/tokens/x/report", code, "x", {}, io.BytesIO(body))


def unavailable():
    return http(400, json.dumps({"error": run.RUG_UNAVAILABLE}))


def pair_for(m):
    return {
        "chainId": "solana", "dexId": "raydium", "pairAddress": "P",
        "quoteToken": {"address": run.SOL},
        "baseToken": {"address": m, "symbol": "TST"},
        "liquidity": {"quote": 500, "usd": 1e5},
        "pairCreatedAt": (NOW - 3600) * 1000,
        "txns": {"h1": {"sells": 5}},
    }


def good_report():
    return {
        "markets": [{"marketType": "raydium", "pubkey": "P", "lp": {"lpLockedPct": 100}}],
        "topHolders": [], "score_normalised": 1,
    }


def quote_doc():
    return {"outAmount": TOK, "priceImpactPct": "0.001", "routePlan": [1]}


def rug_calls(calls, m=None):
    out = [u for u in calls if "rugcheck" in u]
    if m is None:
        return out
    return [u for u in out if "/tokens/%s/" % m in u]


def buys(d):
    path = os.path.join(d, "trades.csv")
    if not os.path.exists(path):
        return []
    with open(path, newline="") as fh:
        return [row for row in csv.DictReader(fh) if row["action"] == "buy"]


def run_scan(mints, rug, mode="fill", now=NOW):
    calls, sleeps = [], []

    def get(url, headers=None):
        calls.append(url)
        if "token-profiles" in url:
            return [{"chainId": "solana", "tokenAddress": m} for m in mints]
        if "token-boosts" in url:
            return []
        if "/latest/dex/tokens/" in url:
            m = url.rstrip("/").split("/")[-1]
            return {"pairs": [pair_for(m)]}
        if "rugcheck" in url:
            m = url.split("/tokens/")[1].split("/")[0]
            return rug(m)
        if "jup.ag" in url:
            return quote_doc()
        raise AssertionError(url)

    d = tempfile.mkdtemp()
    h = run.scan(d, get, key=None, now=now, mode=mode, sleep=sleeps.append)
    with open(os.path.join(d, "tasks.csv"), newline="") as fh:
        rows = list(csv.DictReader(fh))
    return d, h, rows, calls, sleeps


class RugCheckOutage(unittest.TestCase):
    def test_no_retry_on_success(self):
        mints = [mint(i) for i in range(3)]
        _d, h, rows, calls, sleeps = run_scan(mints, lambda _m: good_report(), mode="scan")
        self.assertEqual(len(rug_calls(calls)), len(mints))
        self.assertEqual(sleeps, [run.QUOTE_GAP_S, run.QUOTE_GAP_S])
        self.assertTrue(all(row["result"] == "pass" for row in rows))
        self.assertEqual(h["provider_outages"], 0)
        self.assertFalse(h["provider_outage"])
        self.assertEqual(h["data_failure_rate"], 0.0)
        self.assertFalse(h["void_day"])

    def test_retry_succeeds_on_the_second_try(self):
        cases = {
            "400": lambda n: unavailable() if n == 0 else good_report(),
            "timeout": lambda n: TimeoutError("timed out") if n == 0 else good_report(),
            "urlerror_timeout": lambda n: urllib.error.URLError(TimeoutError("timed out")) if n == 0 else good_report(),
        }
        for name, fail in cases.items():
            with self.subTest(name=name):
                seen = {"n": 0}

                def rug(_m, fail=fail, seen=seen):
                    n = seen["n"]
                    seen["n"] += 1
                    out = fail(n)
                    if isinstance(out, Exception):
                        raise out
                    return out

                m = mint(1)
                d, h, rows, calls, sleeps = run_scan([m], rug)
                self.assertEqual(len(rug_calls(calls, m)), 2)
                self.assertEqual(sleeps, [run.RUG_RETRY_WAIT_S])
                self.assertEqual(rows[0]["result"], "pass")
                self.assertEqual(rows[0]["skip_type"], "")
                self.assertNotIn("rugcheck:", rows[0]["fail_reason"])
                self.assertEqual(h["provider_outages"], 0)
                self.assertFalse(h["provider_outage"])
                self.assertEqual(h["data_failure_rate"], 0.0)
                self.assertFalse(h["void_day"])
                self.assertEqual(h["fill"]["void"], [])
                self.assertGreaterEqual(h["fill"]["opened"], 1)
                self.assertIn(m, {row["mint"] for row in buys(d)})
                with open(os.path.join(d, "tasks.csv")) as fh:
                    self.assertNotIn(run.RUG_UNAVAILABLE, fh.read())

    def test_exhausted_retry_skips_the_lead_and_does_not_enter_it(self):
        cases = {
            "400": (unavailable, "rugcheck:400;endpoint:rugcheck_report"),
            "timeout": (lambda: TimeoutError("timed out"), "rugcheck:timeout"),
        }
        for name, (exc, reason) in cases.items():
            with self.subTest(name=name):
                def rug(_m, exc=exc):
                    raise exc()

                m = mint(2)
                d, h, rows, calls, sleeps = run_scan([m], rug)
                self.assertEqual(len(rug_calls(calls)), run.RUG_RETRY_ATTEMPTS + 1)
                self.assertEqual(sleeps, [run.RUG_RETRY_WAIT_S] * run.RUG_RETRY_ATTEMPTS)
                self.assertEqual(rows[0]["result"], "skip")
                self.assertEqual(rows[0]["skip_type"], run.PROVIDER_SKIP_TYPE)
                self.assertEqual(rows[0]["reason"], run.PROVIDER_SKIP_REASON)
                self.assertEqual(rows[0]["fail_reason"], reason)
                self.assertNotEqual(rows[0]["skip_type"], "")
                self.assertEqual(h["fill"]["opened"], 0)
                self.assertEqual(h["fill"]["void"], [])
                self.assertFalse(h["void_day"])
                self.assertEqual(h["data_failure_rate"], 0.0)
                self.assertEqual(h["provider_outages"], 1)
                self.assertTrue(h["provider_outage"])
                self.assertEqual(buys(d), [])
                with open(os.path.join(d, "tasks.csv")) as fh:
                    self.assertNotIn(run.RUG_UNAVAILABLE, fh.read())
                pos = json.load(open(os.path.join(d, "positions.json")))
                held = [p["mint"] for book in pos["books"].values() for p in book["open"].values()]
                self.assertNotIn(m, held)
                # The data-health alert is unchanged. This skip is not a data failure in its share.
                # The fetch token is still counted, so a repeated RugCheck failure can still alert.
                runs = alert.collect(rows)
                bucket = runs[rows[0]["run_id"]]
                self.assertEqual(bucket["data_fails"], 0)
                self.assertEqual(bucket["sources"]["rugcheck"], 1)

    def test_provider_outage_keeps_complete_leads_and_does_not_void_the_day(self):
        good = mint(10)
        bad = [mint(11 + i) for i in range(9)]

        def rug(m):
            if m == good:
                return good_report()
            raise unavailable()

        d, h, rows, calls, _sleeps = run_scan([good] + bad, rug)
        by = {row["mint"]: row for row in rows}
        self.assertEqual(by[good]["result"], "pass")
        for m in bad:
            self.assertEqual(by[m]["result"], "skip")
            self.assertEqual(by[m]["skip_type"], run.PROVIDER_SKIP_TYPE)
            self.assertEqual(by[m]["reason"], run.PROVIDER_SKIP_REASON)
            self.assertEqual(len(rug_calls(calls, m)), run.RUG_RETRY_ATTEMPTS + 1)
        self.assertEqual(len(rug_calls(calls, good)), 1)
        self.assertEqual(h["checks"], 10)
        self.assertEqual(h["data_failure_rate"], 0.0)
        self.assertFalse(h["void_day"])
        self.assertEqual(h["provider_outages"], 9)
        self.assertTrue(h["provider_outage"])
        self.assertEqual(h["fill"]["void"], [])
        self.assertGreaterEqual(h["fill"]["opened"], 1)
        bought = {row["mint"] for row in buys(d)}
        self.assertIn(good, bought)
        self.assertTrue(set(bad).isdisjoint(bought))
        self.assertIn("rugcheck provider outage: 9 leads skipped", h["notes"])
        paper = json.load(open(os.path.join(d, "paper.json")))
        rule = next(row["rule"] for row in paper["rules"] if row["id"] == "void")
        self.assertIn("provider outage", rule)
        self.assertIn("10%", rule)
        with open(os.path.join(d, "tasks.csv")) as fh:
            self.assertNotIn(run.RUG_UNAVAILABLE, fh.read())

    def test_non_provider_data_failure_above_10pct_still_voids(self):
        good, bad = mint(20), mint(21)

        def rug(m):
            if m == bad:
                raise http(500)
            return good_report()

        d, h, rows, calls, sleeps = run_scan([good, bad], rug)
        by = {row["mint"]: row for row in rows}
        self.assertEqual(by[good]["result"], "pass")
        self.assertEqual((by[bad]["skip_type"], by[bad]["reason"]), ("data", "missing_data"))
        self.assertIn("rugcheck:5xx", by[bad]["fail_reason"])
        self.assertEqual(len(rug_calls(calls, good)), 1)
        self.assertEqual(len(rug_calls(calls, bad)), 1)
        self.assertEqual(sleeps, [run.QUOTE_GAP_S])
        self.assertEqual(h["data_failure_rate"], 0.5)
        self.assertTrue(h["void_day"])
        self.assertEqual(h["provider_outages"], 0)
        self.assertFalse(h["provider_outage"])
        self.assertEqual(h["fill"]["void"], ["data_failures_over_10pct"])
        self.assertEqual(h["fill"]["opened"], 0)
        self.assertEqual(buys(d), [])

    def test_other_rugcheck_400_is_not_retried(self):
        m = mint(30)

        def rug(_m):
            raw = json.dumps({"errorCode": "TOKEN_NOT_TRADABLE", "message": "rejected"})
            raise http(400, raw)

        _d, h, rows, calls, sleeps = run_scan([m], rug, mode="scan")
        self.assertEqual(len(rug_calls(calls)), 1)
        self.assertEqual(sleeps, [])
        self.assertEqual((rows[0]["skip_type"], rows[0]["reason"]), ("data", "missing_data"))
        self.assertIn("detail:token_not_tradable", rows[0]["fail_reason"])
        self.assertNotIn("rejected", rows[0]["fail_reason"])
        self.assertEqual(h["data_failure_rate"], 1.0)
        self.assertTrue(h["void_day"])
        self.assertEqual(h["provider_outages"], 0)
        self.assertFalse(h["provider_outage"])

    def test_retry_budget_stops_before_another_full_timeout(self):
        calls = {"n": 0}

        def get(url, headers=None):
            calls["n"] += 1
            raise TimeoutError("timed out")

        sleeps = []
        short = run.RugRetryBudget(run.RUG_RETRY_WAIT_S + run.RUG_CALL_TIMEOUT_S - 0.01)
        with self.assertRaises(TimeoutError):
            run.rug_report(get, mint(40), sleeps.append, short)
        self.assertEqual(calls["n"], 1)
        self.assertEqual(sleeps, [])

        calls["n"] = 0
        sleeps.clear()
        one = run.RugRetryBudget(run.RUG_RETRY_WAIT_S + run.RUG_CALL_TIMEOUT_S)
        with self.assertRaises(TimeoutError):
            run.rug_report(get, mint(40), sleeps.append, one)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(sleeps, [run.RUG_RETRY_WAIT_S])
        self.assertLess(one.left, run.RUG_RETRY_WAIT_S + run.RUG_CALL_TIMEOUT_S)

    def test_only_the_upstream_400_and_timeouts_retry(self):
        self.assertTrue(run.rug_provider_outage(TimeoutError("t")))
        self.assertTrue(run.rug_provider_outage(urllib.error.URLError(TimeoutError("t"))))
        self.assertTrue(run.rug_provider_outage(unavailable()))
        self.assertFalse(run.rug_provider_outage(http(400, b'{"error":"nope"}')))
        self.assertFalse(run.rug_provider_outage(http(400, b'{"errorCode":"TOKEN_NOT_TRADABLE"}')))
        self.assertFalse(run.rug_provider_outage(http(429)))
        self.assertFalse(run.rug_provider_outage(http(500)))
        self.assertFalse(run.rug_provider_outage(urllib.error.URLError(ConnectionResetError("reset"))))
        self.assertFalse(run.rug_provider_outage(RuntimeError("down")))

    def test_retry_gap_stays_within_one_request_per_second(self):
        self.assertGreaterEqual(run.RUG_RETRY_WAIT_S, 1.0)
        self.assertLessEqual(1.0 / run.RUG_RETRY_WAIT_S, 1.0)
        self.assertEqual(run.RUG_RETRY_WAIT_S, run.QUOTE_GAP_S)
        self.assertEqual(run.RUG_RETRY_ATTEMPTS, 2)
        self.assertEqual(
            run.RUG_CALL_TIMEOUT_S,
            inspect.signature(run.http_json).parameters["timeout"].default,
        )
        self.assertLessEqual(run.RUG_RETRY_BUDGET_S, 60)


if __name__ == "__main__":
    unittest.main()
