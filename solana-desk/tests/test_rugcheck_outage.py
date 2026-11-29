"""RugCheck upstream report failures retry, then skip the lead.

A 400 unable to generate report, or a timeout, is the provider failing.
That lead is not entered. It does not void the day. Other data failures still do.
"""
import calendar, csv, inspect, io, json, os, sys, tempfile, time, unittest, urllib.error
from desk import fills, run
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


def pair_for(m, now=NOW):
    return {
        "chainId": "solana", "dexId": "raydium", "pairAddress": "P",
        "quoteToken": {"address": run.SOL},
        "baseToken": {"address": m, "symbol": "TST"},
        "liquidity": {"quote": 500, "usd": 1e5},
        "pairCreatedAt": (now - 3600) * 1000,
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


def run_scan(mints, rug, mode="fill", now=NOW, jup=None, data_dir=None):
    calls, sleeps = [], []

    def get(url, headers=None):
        calls.append(url)
        if "token-profiles" in url:
            return [{"chainId": "solana", "tokenAddress": m} for m in mints]
        if "token-boosts" in url:
            return []
        if "/latest/dex/tokens/" in url:
            m = url.rstrip("/").split("/")[-1]
            return {"pairs": [pair_for(m, now)]}
        if "rugcheck" in url:
            m = url.split("/tokens/")[1].split("/")[0]
            return rug(m)
        if "jup.ag" in url:
            if jup is not None:
                return jup(url)
            return quote_doc()
        raise AssertionError(url)

    d = data_dir or tempfile.mkdtemp()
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
                d, h, rows, calls, sleeps = run_scan([m], rug, now=EFF)
                self.assertEqual(len(rug_calls(calls, m)), 2)
                self.assertEqual(sleeps, [run.RUG_RETRY_WAIT_S])
                self.assertEqual(rows[0]["result"], "pass")
                self.assertEqual(rows[0]["skip_type"], "")
                self.assertNotIn("rugcheck:", rows[0]["fail_reason"])
                self.assertIn("recovered:1", rows[0]["fail_reason"])
                self.assertEqual(h["rug_recovered"], 1)
                self.assertEqual(h["rug_retries"], 1)
                self.assertEqual(h["provider_outages"], 0)
                self.assertFalse(h["provider_outage"])
                self.assertEqual(h["data_failure_rate"], 0.0)
                self.assertFalse(h["void_day"])
                self.assertEqual(h["fill"]["void"], [])
                self.assertGreaterEqual(h["fill"]["opened"], 1)
                self.assertIn(m, {row["mint"] for row in buys(d)})
                with open(os.path.join(d, "tasks.csv")) as fh:
                    blob = fh.read()
                self.assertNotIn("timed out", blob)
                if name == "400":
                    self.assertIn("snippet:", rows[0]["fail_reason"])
                else:
                    self.assertNotIn(run.RUG_UNAVAILABLE, blob)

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
                d, h, rows, calls, sleeps = run_scan([m], rug, now=EFF)
                self.assertEqual(len(rug_calls(calls)), run.RUG_RETRY_ATTEMPTS + 1)
                self.assertEqual(sleeps, [run.RUG_RETRY_WAIT_S] * run.RUG_RETRY_ATTEMPTS)
                self.assertEqual(rows[0]["result"], "skip")
                self.assertEqual(rows[0]["skip_type"], run.PROVIDER_SKIP_TYPE)
                self.assertEqual(rows[0]["reason"], run.PROVIDER_SKIP_REASON)
                self.assertTrue(rows[0]["fail_reason"].startswith(reason))
                self.assertIn("retries:%d" % run.RUG_RETRY_ATTEMPTS, rows[0]["fail_reason"])
                if name == "400":
                    self.assertIn("snippet:", rows[0]["fail_reason"])
                    self.assertIn(run.RUG_UNAVAILABLE, rows[0]["fail_reason"])
                self.assertNotEqual(rows[0]["skip_type"], "")
                self.assertEqual(h["fill"]["opened"], 0)
                self.assertEqual(h["fill"]["void"], ["provider_outage_cap"])
                self.assertTrue(h["provider_outage_void"])
                self.assertFalse(h["void_day"])
                self.assertEqual(h["data_failure_rate"], 0.0)
                self.assertEqual(h["provider_outages"], 1)
                self.assertTrue(h["provider_outage"])
                self.assertEqual(buys(d), [])
                with open(os.path.join(d, "tasks.csv")) as fh:
                    self.assertNotIn("timed out", fh.read())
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

        d, h, rows, calls, _sleeps = run_scan([good] + bad, rug, now=NOW)
        by = {row["mint"]: row for row in rows}
        self.assertEqual(by[good]["result"], "pass")
        for m in bad:
            self.assertEqual((by[m]["skip_type"], by[m]["reason"]), ("data", "missing_data"))
            self.assertEqual(len(rug_calls(calls, m)), 1)
            self.assertNotIn("retries:", by[m]["fail_reason"])
        self.assertEqual(h["checks"], 10)
        self.assertEqual(h["data_failure_rate"], 0.9)
        self.assertTrue(h["void_day"])
        self.assertEqual(h["provider_outages"], 0)
        self.assertFalse(h["provider_outage_void"])
        self.assertEqual(h["fill"]["void"], ["data_failures_over_10pct"])
        self.assertEqual(h["fill"]["opened"], 0)
        self.assertEqual(buys(d), [])
        self.assertNotIn("leads skipped", " ".join(h["notes"]))
        self.assertEqual([row for row in rows if row["reason"] == "provider_outage"], [])
        self.assertIn('snippet:{"error":"%s"}' % run.RUG_UNAVAILABLE, by[bad[0]]["fail_reason"])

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
        self.assertEqual(one.exhausted, 1)
        self.assertEqual(one.lead_retries, 1)
        self.assertIn("budget:1", one.lead_log())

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


EFF = calendar.timegm(time.strptime(run.C.VOID_RULE_EFFECTIVE_FROM, "%Y-%m-%dT%H:%M:%SZ"))


class OutageCap(unittest.TestCase):
    def test_jupiter_failure_beside_an_outage_is_not_counted_as_a_provider_skip(self):
        m = mint(50)

        def rug(_m):
            raise unavailable()

        def jup(_url):
            raise RuntimeError("quote down")

        d, h, rows, _calls, _sleeps = run_scan([m], rug, mode="scan", jup=jup)
        self.assertEqual((rows[0]["skip_type"], rows[0]["reason"]), ("data", "missing_data"))
        self.assertEqual(h["provider_outages"], 0)
        self.assertEqual(h["data_failure_rate"], 1.0)
        self.assertNotIn("leads skipped", " ".join(h["notes"]))
        self.assertIn("jupiter:", rows[0]["fail_reason"])
        self.assertIn("rugcheck:", rows[0]["fail_reason"])

    def test_http_200_error_body_is_an_outage_and_is_retried(self):
        m = mint(51)

        def rug(_m):
            return {"error": run.RUG_UNAVAILABLE}

        d, h, rows, calls, sleeps = run_scan([m], rug, mode="fill", now=EFF)
        self.assertEqual(len(rug_calls(calls)), run.RUG_RETRY_ATTEMPTS + 1)
        self.assertEqual(sleeps, [run.RUG_RETRY_WAIT_S] * run.RUG_RETRY_ATTEMPTS)
        self.assertEqual((rows[0]["skip_type"], rows[0]["reason"]), ("provider", "provider_outage"))
        self.assertIn("rugcheck:report", rows[0]["fail_reason"])
        self.assertIn('snippet:{"error":"%s"}' % run.RUG_UNAVAILABLE, rows[0]["fail_reason"])
        self.assertEqual(h["provider_outages"], 1)
        self.assertEqual(h["fill"]["opened"], 0)
        self.assertEqual(buys(d), [])

    def test_oversized_400_keeps_a_short_snippet_and_drops_the_rest(self):
        m = mint(52)
        pad = b"A" * 70000

        def rug(_m):
            body = b'{"error":"unable to generate report","pad":"' + pad + b'"}'
            raise http(400, body)

        d, h, rows, calls, _sleeps = run_scan([m], rug, mode="scan", now=EFF)
        self.assertEqual(len(rug_calls(calls)), run.RUG_RETRY_ATTEMPTS + 1)
        self.assertEqual((rows[0]["skip_type"], rows[0]["reason"]), ("provider", "provider_outage"))
        self.assertIn('snippet:{"error":"%s"}' % run.RUG_UNAVAILABLE, rows[0]["fail_reason"])
        self.assertNotIn("pad", rows[0]["fail_reason"])
        with open(os.path.join(d, "tasks.csv")) as fh:
            blob = fh.read()
        self.assertNotIn("A" * 40, blob)
        self.assertEqual(h["provider_outages"], 1)

    def test_just_under_and_just_over_25pct(self):
        under = [mint(60)] + [mint(61 + i) for i in range(3)]

        def rug_under(m):
            if m == under[0]:
                raise unavailable()
            return good_report()

        d, h, rows, _c, _s = run_scan(under, rug_under, now=EFF)
        self.assertEqual(h["checks"], 4)
        self.assertEqual(h["provider_outages"], 1)
        self.assertEqual(h["provider_outage_rate"], 0.25)
        self.assertFalse(h["provider_outage_void"])
        self.assertEqual(h["fill"]["void"], [])
        self.assertGreaterEqual(h["fill"]["opened"], 1)
        self.assertEqual(h["void_rule"], "provider-outage-cap-v1")
        bought = {row["mint"] for row in buys(d)}
        self.assertNotIn(under[0], bought)
        self.assertTrue(set(under[1:]).issubset(bought))

        over = [mint(70)] + [mint(71 + i) for i in range(2)]

        def rug_over(m):
            if m == over[0]:
                raise unavailable()
            return good_report()

        d2, h2, _rows, _c2, _s2 = run_scan(over, rug_over, now=EFF)
        self.assertEqual(h2["checks"], 3)
        self.assertEqual(h2["provider_outages"], 1)
        self.assertGreater(h2["provider_outage_rate"], 0.25)
        self.assertTrue(h2["provider_outage_void"])
        self.assertFalse(h2["void_day"])
        self.assertEqual(h2["fill"]["void"], ["provider_outage_cap"])
        self.assertEqual(h2["fill"]["opened"], 0)
        self.assertEqual(buys(d2), [])

    def test_share_dropping_back_under_the_cap_allows_entries(self):
        first = [mint(80)] + [mint(81), mint(82)]

        def rug_first(m):
            if m == first[0]:
                raise unavailable()
            return good_report()

        d, h1, _r, _c, _s = run_scan(first, rug_first, now=EFF)
        self.assertEqual(h1["fill"]["void"], ["provider_outage_cap"])
        self.assertEqual(h1["fill"]["opened"], 0)
        later = [mint(90 + i) for i in range(9)]
        _d2, h2, _r2, _c2, _s2 = run_scan(later, lambda _m: good_report(), now=EFF + 1800, data_dir=d)
        self.assertEqual(h2["provider_outages"], 1)
        self.assertEqual(h2["checks"], 12)
        self.assertLessEqual(h2["provider_outage_rate"], 0.25)
        self.assertFalse(h2["provider_outage_void"])
        self.assertEqual(h2["fill"]["void"], [])
        self.assertGreaterEqual(h2["fill"]["opened"], 1)

    def test_counter_counts_only_provider_skips(self):
        pure = [mint(100), mint(101)]
        mixed = mint(102)
        good = [mint(110 + i) for i in range(8)]
        order = pure + [mixed] + good

        def rug(m):
            if m in pure or m == mixed:
                raise unavailable()
            return good_report()

        def jup(url):
            if mixed in url:
                raise RuntimeError("quote down")
            return quote_doc()

        _d, h, rows, _c, _s = run_scan(order, rug, mode="scan", now=EFF, jup=jup)
        by = {row["mint"]: row for row in rows}
        self.assertEqual(h["provider_outages"], 2)
        self.assertEqual(h["checks"], 11)
        self.assertEqual(sum(1 for row in rows if row["reason"] == "provider_outage"), 2)
        self.assertEqual((by[mixed]["skip_type"], by[mixed]["reason"]), ("data", "missing_data"))
        self.assertIn("rugcheck provider outage: 2 leads skipped", h["notes"])
        self.assertLess(h["data_failure_rate"], 0.10)
        self.assertFalse(h["provider_outage_void"])
        self.assertFalse(h["void_day"])

    def test_invalid_token_json_and_html_400_stay_data_failures(self):
        cases = {
            "invalid_token": b'{"error":"invalid token"}',
            "html": b"<html><body>unable to generate report</body></html>",
            "phrase_later": b'{"error":"invalid token","note":"unable to generate report"}',
        }
        for name, body in cases.items():
            with self.subTest(name=name):
                def rug(_m, body=body):
                    raise http(400, body)

                _d, h, rows, calls, sleeps = run_scan([mint(120)], rug, mode="scan", now=EFF)
                self.assertEqual(len(rug_calls(calls)), 1)
                self.assertEqual(sleeps, [])
                self.assertEqual((rows[0]["skip_type"], rows[0]["reason"]), ("data", "missing_data"))
                self.assertEqual(h["provider_outages"], 0)
                self.assertNotIn("snippet:", rows[0]["fail_reason"])
                self.assertEqual(h["data_failure_rate"], 1.0)

    def test_retry_counters_accumulate_across_the_utc_day(self):
        m = mint(130)
        seen = {"n": 0}

        def rug(_m):
            seen["n"] += 1
            if seen["n"] % 2 == 1:
                raise unavailable()
            return good_report()

        d, h1, rows1, _c, _s = run_scan([m], rug, mode="scan", now=EFF)
        self.assertEqual(h1["rug_retries"], 1)
        self.assertEqual(h1["rug_recovered"], 1)
        self.assertIn("recovered:1", rows1[0]["fail_reason"])
        seen["n"] = 0
        _d2, h2, _r2, _c2, _s2 = run_scan([mint(131)], rug, mode="scan", now=EFF + 1800, data_dir=d)
        self.assertEqual(h2["rug_retries"], 2)
        self.assertEqual(h2["rug_recovered"], 2)
        _d3, h3, _r3, _c3, _s3 = run_scan([mint(132)], rug, mode="scan", now=EFF + 86400, data_dir=d)
        self.assertEqual(h3["rug_retries"], 1)
        self.assertEqual(h3["rug_recovered"], 1)

    def test_retries_are_off_before_the_effective_time_and_on_after(self):
        seen = {"n": 0}

        def rug(_m):
            seen["n"] += 1
            if seen["n"] == 1:
                raise unavailable()
            return good_report()

        before = EFF - 1
        _d, h, rows, calls, sleeps = run_scan([mint(140)], rug, mode="scan", now=before)
        self.assertEqual(len(rug_calls(calls)), 1)
        self.assertEqual(sleeps, [])
        self.assertEqual((rows[0]["result"], rows[0]["skip_type"], rows[0]["reason"]),
                         ("skip", "data", "missing_data"))
        self.assertNotIn("retries:", rows[0]["fail_reason"])
        self.assertEqual(h["rug_retries"], 0)
        self.assertEqual(h["rug_recovered"], 0)
        self.assertEqual(h["data_failure_rate"], 1.0)
        self.assertTrue(h["void_day"])
        self.assertEqual(h["provider_outages"], 0)

        seen["n"] = 0
        _d2, h2, rows2, calls2, sleeps2 = run_scan([mint(141)], rug, mode="scan", now=EFF)
        self.assertEqual(len(rug_calls(calls2)), 2)
        self.assertEqual(sleeps2, [run.RUG_RETRY_WAIT_S])
        self.assertEqual(rows2[0]["result"], "pass")
        self.assertIn("recovered:1", rows2[0]["fail_reason"])
        self.assertEqual(h2["rug_retries"], 1)
        self.assertEqual(h2["rug_recovered"], 1)
        self.assertEqual(h2["data_failure_rate"], 0.0)
        self.assertFalse(h2["void_day"])

    def test_early_close_on_an_outage_day_counts_as_with(self):
        opened = calendar.timegm(time.strptime("2026-12-02T12:00:00Z", "%Y-%m-%dT%H:%M:%SZ"))
        closed = opened + 60
        outage_at = opened + 3600
        later = calendar.timegm(time.strptime("2026-12-03T12:00:00Z", "%Y-%m-%dT%H:%M:%SZ"))
        oct_open = calendar.timegm(time.strptime("2026-10-31T02:00:00Z", "%Y-%m-%dT%H:%M:%SZ"))
        rows = [
            dict(time=str(opened), book="F", action="buy", mint="Early", pnl="", cost_model="v3-exit-aware"),
            dict(time=str(closed), book="F", action="sell", mint="Early", pnl="0.1",
                 cost_model="v3-exit-aware", outage_share=""),
            dict(time=str(later), book="F", action="buy", mint="Clean", pnl="", cost_model="v3-exit-aware"),
            dict(time=str(later + 60), book="F", action="sell", mint="Clean", pnl="0.2",
                 cost_model="v3-exit-aware", outage_share=""),
            dict(time=str(oct_open), book="F", action="buy", mint="Oct", pnl="", cost_model="v3-exit-aware"),
            dict(time=str(oct_open + 30), book="F", action="sell", mint="Oct", pnl="-0.4",
                 cost_model="v3-exit-aware", outage_share=""),
        ]
        tasks = [
            dict(time=str(outage_at), skip_type="provider", reason="provider_outage"),
            dict(time=str(outage_at + 1), skip_type="", reason=""),
        ]
        stats = fills.window_stats(rows, later + 120, tasks=tasks)
        week = stats["windows"]["7"]
        self.assertEqual(week["with_outage_days"]["counted_closes"], 2)
        self.assertEqual(week["with_outage_days"]["net_pnl"], 0.3)
        self.assertEqual(week["without_outage_days"]["counted_closes"], 1)
        self.assertEqual(week["without_outage_days"]["net_pnl"], 0.2)
        self.assertEqual(week["oct31_void_window"]["counted_closes"], 0)
        early_nov = calendar.timegm(time.strptime("2026-11-05T12:00:00Z", "%Y-%m-%dT%H:%M:%SZ"))
        oct_rows = [row for row in rows if row["mint"] == "Oct"]
        oct_only = fills.window_stats(oct_rows, early_nov, tasks=tasks)
        self.assertEqual(oct_only["windows"]["7"]["with_outage_days"]["counted_closes"], 0)
        self.assertEqual(oct_only["windows"]["7"]["without_outage_days"]["counted_closes"], 0)
        self.assertEqual(oct_only["windows"]["7"]["oct31_void_window"]["counted_closes"], 1)
        self.assertEqual(oct_only["windows"]["7"]["oct31_void_window"]["net_pnl"], -0.4)


if __name__ == "__main__":
    unittest.main()
