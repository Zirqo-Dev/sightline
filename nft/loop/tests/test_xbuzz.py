"""NH-05 option B xbuzz. Fixture only: no live HTTP."""
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.request
from datetime import date, timedelta

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import opensea
import pricing as P
import xbuzz
from xbuzz import names, run, universe
from xbuzz.cli import main
from xbuzz.public import assert_public

NOW = "2026-11-30T00:00:00Z"
TUESDAY = "2026-12-01"
MONDAY = "2026-12-07"


def coll(slug, volume=10, **extra):
    row = {
        "slug": slug,
        "chain": extra.pop("chain", "ethereum"),
        "name": extra.pop("name", "Name " + slug),
        "safelist_status": extra.pop("safelist_status", "verified"),
        "is_disabled": extra.pop("is_disabled", False),
        "total_supply": extra.pop("total_supply", 1000),
        "num_owners": extra.pop("num_owners", 500),
        "volume_7d": extra.pop("volume_7d", volume),
        "sales_7d": extra.pop("sales_7d", 40),
        "unique_buyers_7d": extra.pop("unique_buyers_7d", 20),
        "top3_wallet_share": extra.pop("top3_wallet_share", 0.1),
        "redeemable": extra.pop("redeemable", False),
    }
    row.update(extra)
    return row


def primary(rows, bodies=None):
    return {
        "ok": True,
        "key_health": "ok",
        "endpoint": "/api/v2/collections",
        "params": {"order_by": "seven_day_volume", "chains": ["ethereum", "base"], "limit": 100},
        "collections": rows,
        "bodies": bodies if bodies is not None else rows,
    }


def freeze(rows, previous=None, now=NOW, sources=None):
    if sources is None:
        sources = {"primary": primary(rows)}
    return universe.build_snapshot(sources, previous or {"members": [], "formers": []}, now)


ARM = {
    "universe_version": "B1",
    "names_version": "v4",
    "query_version": "v2",
}
TUESDAY_AT = "2026-11-30T12:00:00Z"
MONDAY_AT = "2026-12-06T12:00:00Z"


def _snap(slugs, frozen_at="2026-11-30T00:00:00Z"):
    doc = dict(ARM)
    doc["members"] = [b1_member(slug) for slug in slugs]
    doc["formers"] = []
    doc["frozen_at"] = frozen_at
    return doc


def daily(members, formers=None, **extra):
    doc = dict(ARM)
    doc["members"] = members
    doc["formers"] = formers or []
    doc["status"] = "ok"
    doc.update(extra)
    return doc


def b1_member(slug, **extra):
    row = dict(ARM)
    row["slug"] = slug
    row.update(extra)
    return row


def meas(slug, rank=1, **extra):
    row = b1_member(
        slug,
        rank=rank,
        chain="ethereum",
        safe_name=extra.pop("safe_name", "Name " + slug),
        measurement=extra.pop("measurement", "MEASURABLE"),
    )
    row.update(extra)
    return row


def named_unknown(slug, rank=1):
    return meas(slug, rank, measurement="UNKNOWN")


def unnamed(slug, rank=1):
    return b1_member(slug, rank=rank, chain="ethereum", safe_name=None, measurement="UNKNOWN")


def page(posts, full=False, status=200):
    return {"posts": posts, "full": full, "status": status}


def labelled(on=True, at=TUESDAY_AT):
    row = {"on_topic": on, "evidence": "label"}
    if at is not None:
        row["created_at"] = at
    return row


class XBuzzCase(unittest.TestCase):
    def setUp(self):
        self._urlopen = urllib.request.urlopen

        def blocked(*_args, **_kwargs):
            raise AssertionError("live call")

        urllib.request.urlopen = blocked

    def tearDown(self):
        urllib.request.urlopen = self._urlopen

    def rows_by(self, result):
        return {row["slug"]: row for row in result["rows"]}


class VersionTests(XBuzzCase):
    def test_stamps_and_existing_snapshot_order(self):
        self.assertEqual(xbuzz.__version__, "nh05-xbuzz-v1")
        self.assertEqual(xbuzz.UNIVERSE_VERSION, "B1")
        self.assertEqual(xbuzz.NAMES_VERSION, "v4")
        self.assertEqual(xbuzz.QUERY_VERSION, "v2")
        self.assertEqual(xbuzz.DAILY_READ_CAP, 40)
        self.assertEqual(P.ORDER_BY, "market_cap")
        self.assertEqual(universe.CHAINS, P.CHAINS)
        self.assertNotIn("solana", universe.CHAINS)
        self.assertFalse(xbuzz.stamps.FEEDS_CALL)
        root = os.path.join(os.path.dirname(__file__), "..", "xbuzz", "VERSION")
        with open(root, encoding="utf-8") as fh:
            self.assertEqual(fh.read().strip(), "nh05-xbuzz-v1")


class NameTests(XBuzzCase):
    def test_alias_queries_are_v2_and_have_no_account(self):
        cases = {
            "clonex": '(clonex OR "CloneX") -is:retweet -is:reply',
            "pudgy-present": '(pudgy-present OR "Pudgy Present" OR "PudgyPresent" OR "Pudgy Rods") -is:retweet -is:reply',
            "potatoz": '(potatoz OR "Potatoz") -is:retweet -is:reply',
            "otherdeed": '(otherdeed OR "Otherdeed") -is:retweet -is:reply',
            "lil-bangers-": '(lil-bangers- OR "Lil Bangers" OR "Lil\' Bangers") -is:retweet -is:reply',
            "hytopia-worlds": (
                '(hytopia-worlds OR "HYTOPIA Worlds" OR "TOPIA") '
                "(nft OR opensea OR floor OR mint OR hytopia-worlds) -is:retweet -is:reply"
            ),
        }
        names_for = {
            "clonex": "CloneX",
            "pudgy-present": "Pudgy Present",
            "potatoz": "Potatoz",
            "otherdeed": "Otherdeed",
            "lil-bangers-": "Lil Bangers",
            "hytopia-worlds": "HYTOPIA Worlds",
        }
        for slug, query in cases.items():
            snap = freeze([coll(slug, name=names_for[slug], onchain_name=names_for[slug])])
            member = snap["members"][0]
            self.assertEqual(member["query"], query, slug)
            self.assertNotIn("@", member["query"])
            self.assertNotIn("-from:", member["query"])
            self.assertEqual(member["names_version"], "v4")
            self.assertEqual(member["query_version"], "v2")
            self.assertNotIn("pudgy-rods", member["query"])
        hytopia = freeze([coll("hytopia-worlds", name="HYTOPIA Worlds")])["members"][0]
        self.assertTrue(hytopia["needs_coterm"])
        self.assertFalse(freeze([coll("potatoz", name="Potatoz")])["members"][0]["needs_coterm"])

    def test_lookalike_slug_stays_out(self):
        snap = freeze([coll("pudgy-rods", name="Pudgy Rods", volume=500), coll("keeper", volume=1)])
        slugs = [member["slug"] for member in snap["members"]]
        self.assertNotIn("pudgy-rods", slugs)
        reasons = {row["slug"]: row["reasons"] for row in snap["exclusions"]}
        self.assertEqual(reasons["pudgy-rods"], ["lookalike"])

    def test_box_query_is_not_part_of_the_public_snapshot(self):
        public = names.build_query("clonex", "CloneX", ["CloneX"], False)
        token = "not-an-account"
        private = names.box_query(public, exclude_from=[token])
        self.assertIn("-from:" + token, private)
        snap = freeze([coll("clonex", name="CloneX")])
        self.assertNotIn("-from:", json.dumps(snap))
        assert_public(snap)


class UniverseTests(XBuzzCase):
    def test_hysteresis_keeps_rank_40_and_drops_rank_41(self):
        rows = [coll("n%02d" % index, volume=1000 - index) for index in range(1, 40)]
        rows.append(coll("held", volume=1000 - 40))
        rows.append(coll("extra", volume=1000 - 41))
        previous = daily([
            b1_member("held", safe_name="Name held"),
            b1_member("extra", safe_name="Name extra"),
        ])
        snap = freeze(rows, previous)
        slugs = [member["slug"] for member in snap["members"]]
        self.assertEqual(len(slugs), 30)
        self.assertIn("held", slugs)
        self.assertNotIn("extra", slugs)
        self.assertNotIn("n30", slugs)
        self.assertIn("n29", slugs)
        held = next(member for member in snap["members"] if member["slug"] == "held")
        self.assertEqual(held["rank"], 40)
        exited = {item["slug"]: item for item in snap["exited"]}
        self.assertEqual(exited["extra"]["reasons"], ["rank_beyond_hysteresis"])
        self.assertEqual(exited["extra"]["former_until"], "2026-12-14")
        self.assertNotIn("held", exited)
        self.assertNotIn("n30", [row["slug"] for row in snap["exclusions"]])

    def test_ties_break_on_sales_then_slug(self):
        snap = freeze([
            coll("aaa", 10, sales_7d=30),
            coll("ccc", 10, sales_7d=50),
            coll("bbb", 10, sales_7d=50),
        ])
        self.assertEqual([member["slug"] for member in snap["members"]], ["bbb", "ccc", "aaa"])

    def test_size_is_30(self):
        snap = freeze([coll("c%02d" % index, volume=100 - index) for index in range(31)])
        slugs = [member["slug"] for member in snap["members"]]
        self.assertEqual(len(slugs), 30)
        self.assertNotIn("c30", slugs)
        self.assertNotIn("c30", [row["slug"] for row in snap["exclusions"]])

    def test_exclusions_and_wash_flag(self):
        creator = "Widgets " + "by " + "marker"
        rows = [
            coll("keeper", volume=5),
            coll("unchecked", volume=4, top3_wallet_share=None),
            coll("courtyard", name="Courtyard", volume=99),
            coll("redeem-pass", name="Redeem Pass", redeemable=True, volume=98),
            coll("pudgy-rods", name="Pudgy Rods", volume=97),
            coll("approved", safelist_status="approved", volume=96),
            coll("thin", sales_7d=24, volume=95),
            coll("edge-sales", sales_7d=25, volume=3),
            coll("few-buyers", unique_buyers_7d=9, volume=94),
            coll("edge-buyers", unique_buyers_7d=10, volume=2),
            coll("concentrated", num_owners=40, total_supply=1000, volume=93),
            coll("edge-ratio", num_owners=50, total_supply=1000, volume=1),
            coll("washed", top3_wallet_share=0.51, volume=92),
            coll("wash-edge", top3_wallet_share=0.50, volume=6),
            coll("disabled", is_disabled=True, volume=91),
            coll("sol-watch", chain="solana", volume=1000),
            coll("widgets", name=creator, volume=90),
            coll("no-stats", volume_7d=None, volume=89),
            coll("both", safelist_status="approved", sales_7d=1, volume=88),
        ]
        snap = freeze(rows)
        slugs = {member["slug"] for member in snap["members"]}
        self.assertIn("keeper", slugs)
        self.assertIn("unchecked", slugs)
        self.assertIn("edge-sales", slugs)
        self.assertIn("edge-buyers", slugs)
        self.assertIn("edge-ratio", slugs)
        self.assertIn("wash-edge", slugs)
        self.assertNotIn("sol-watch", slugs)
        flags = next(member["flags"] for member in snap["members"] if member["slug"] == "unchecked")
        self.assertEqual(flags, ["WASH_UNCHECKED"])
        self.assertEqual(next(member["flags"] for member in snap["members"] if member["slug"] == "wash-edge"), [])
        reasons = {row["slug"]: row["reasons"] for row in snap["exclusions"]}
        self.assertEqual(reasons["courtyard"], ["rwa_exclude"])
        self.assertEqual(reasons["redeem-pass"], ["rwa_exclude"])
        self.assertEqual(reasons["pudgy-rods"], ["lookalike"])
        self.assertEqual(reasons["approved"], ["unverified"])
        self.assertEqual(reasons["thin"], ["low_sales"])
        self.assertEqual(reasons["few-buyers"], ["low_unique_buyers"])
        self.assertEqual(reasons["concentrated"], ["owner_ratio"])
        self.assertEqual(reasons["washed"], ["wash"])
        self.assertEqual(reasons["disabled"], ["delisted"])
        self.assertEqual(reasons["sol-watch"], ["chain_out"])
        self.assertEqual(reasons["widgets"], ["creator_attributed"])
        self.assertIn("stats_missing", reasons["no-stats"])
        self.assertIn("unverified", reasons["both"])
        self.assertIn("low_sales", reasons["both"])
        blob = json.dumps(snap)
        self.assertNotIn("marker", blob)
        self.assertNotIn(creator, blob)
        incumbent = freeze(
            [coll("old-verified", safelist_status="approved", volume=500), coll("replacement", volume=1)],
            daily([b1_member("old-verified", safe_name="Name old-verified")]),
        )
        self.assertNotIn("old-verified", [member["slug"] for member in incumbent["members"]])
        self.assertEqual(incumbent["exited"][0]["reasons"], ["unverified"])
        scored = run.execute_run(snap, {}, TUESDAY)
        self.assertNotIn("sol-watch", [row["slug"] for row in scored["rows"]])

    def test_snapshot_failure_carries_the_previous_list(self):
        previous = daily(
            [b1_member("kept", safe_name="Kept")],
            formers=[{"slug": "old", "former_until": "2026-12-20", "reasons": ["rank_beyond_hysteresis"]}],
        )
        sources = {
            "primary": {"ok": False, "key_health": "failed", "collections": [coll("guessed", 100)]},
            "fallback": {"ok": False, "collections": [coll("also-guessed", 90)]},
        }
        snap = freeze([], previous=previous, sources=sources)
        self.assertEqual(snap["status"], "SNAPSHOT_FAILED")
        self.assertEqual(snap["source"], "carried")
        self.assertTrue(snap["carried"])
        self.assertEqual(snap["members"], previous["members"])
        self.assertEqual(snap["entered"], [])
        self.assertEqual(snap["exited"], [])
        self.assertEqual(snap["formers"], previous["formers"])
        blob = json.dumps(snap)
        self.assertNotIn("guessed", blob)
        self.assertNotIn("also-guessed", blob)

    def test_fallback_is_disclosed_and_primary_wins(self):
        both = freeze([], sources={
            "primary": primary([coll("alpha", 10)]),
            "fallback": {"ok": True, "collections": [coll("beta", 99)]},
        })
        self.assertEqual(both["source"], "primary")
        self.assertIsNone(both["pool_disclosure"])
        self.assertEqual([member["slug"] for member in both["members"]], ["alpha"])
        fallen = freeze([], sources={
            "primary": {"ok": False, "key_health": "failed"},
            "fallback": {"ok": True, "collections": [coll("from-pool", 8)]},
        })
        self.assertEqual(fallen["source"], "fallback")
        self.assertEqual(fallen["pool_disclosure"], "market_cap_bounded")
        self.assertEqual([member["slug"] for member in fallen["members"]], ["from-pool"])
        self.assertEqual(fallen["status"], "ok")

    def test_sha256_and_interval_stats(self):
        bodies = [{"page": 1, "collections": ["alpha"]}]
        snap = freeze([coll("alpha")], sources={"primary": primary([coll("alpha")], bodies=bodies)})
        self.assertEqual(snap["response_sha256"], universe.response_sha256(bodies))
        again = freeze([coll("alpha")], sources={"primary": primary([coll("alpha")], bodies=bodies)})
        self.assertEqual(again["response_sha256"], snap["response_sha256"])
        interval = {
            "collection": "interval-set",
            "name": "Interval Set",
            "chain": "ethereum",
            "safelist_status": "verified",
            "total_supply": 1000,
            "top3_wallet_share": 0.2,
            "stats": {
                "total": {"num_owners": 400},
                "intervals": [{"interval": "seven_day", "volume": 9, "sales": 30, "unique_buyers": 12}],
            },
        }
        parsed = freeze([interval])
        member = parsed["members"][0]
        self.assertEqual(member["slug"], "interval-set")
        self.assertEqual(member["volume_7d"], 9)
        self.assertEqual(member["sales_7d"], 30)

    def test_week_gate_is_monday_utc_and_does_not_refreeze(self):
        self.assertEqual(date(2026, 11, 30).weekday(), 0)
        self.assertEqual(date(2026, 11, 29).weekday(), 6)
        history = [{"frozen_at": "2026-11-23T00:00:00Z", "status": "ok"}]
        self.assertFalse(universe.should_freeze("2026-11-29T23:00:00Z", history))
        self.assertTrue(universe.should_freeze("2026-11-30T00:00:00Z", history))
        previous = {"members": [], "formers": []}
        sources = {"primary": primary([coll("alpha")])}
        first = universe.freeze_week(NOW, sources, previous, [])
        self.assertTrue(first["appended"])
        second = universe.freeze_week("2026-11-30T18:00:00Z", sources, first["snapshot"], [first["snapshot"]])
        self.assertFalse(second["appended"])
        self.assertEqual(second["status"], "NOT_DUE")
        nxt = universe.freeze_week("2026-12-07T00:00:00Z", sources, first["snapshot"], [first["snapshot"]])
        self.assertTrue(nxt["appended"])

    def test_client_helper_strips_private_fields_and_reports_auth(self):
        class Fake:
            key = "do-not-leak-this-token"

            def __init__(self, fail=None):
                self.fail = fail
                self.calls = []

            def request(self, path, params):
                self.calls.append((path, dict(params)))
                if self.fail == "auth":
                    raise opensea.AuthError()
                if str(path).endswith("/stats"):
                    return {"seven_day": {"volume": 12, "sales": 30}, "total": {"num_owners": 800}}
                chain = params.get("chain") or "ethereum"
                return {
                    "next": None,
                    "collections": [{
                        "collection": "clonex",
                        "name": "CloneX",
                        "safelist_status": "verified",
                        "is_disabled": False,
                        "total_supply": 1000,
                        "contracts": [{"chain": chain, "address": "0x" + "11" * 20}],
                        "twitter_username": "do-not-keep",
                        "owner": "0x" + "22" * 20,
                    }],
                }

        fake = Fake()
        got = universe.primary_from_client(fake)
        self.assertNotIn(fake.key, json.dumps(got))
        snap = freeze([], sources={"primary": got})
        blob = json.dumps(snap)
        self.assertNotIn("do-not-keep", blob)
        self.assertNotIn(fake.key, blob)
        self.assertNotIn("0x" + "11" * 20, blob)
        self.assertEqual(snap["members"][0]["safe_name"], "CloneX")
        self.assertEqual(snap["members"][0]["flags"], ["WASH_UNCHECKED"])
        self.assertTrue(any(params.get("order_by") == "seven_day_volume" for _path, params in fake.calls))
        self.assertEqual(P.ORDER_BY, "market_cap")
        failed = universe.primary_from_client(Fake(fail="auth"))
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["key_health"], "failed")
        self.assertNotIn(Fake.key, json.dumps(failed))


class RunTests(XBuzzCase):
    def test_zero_day_names_no_reads(self):
        self.assertNotEqual(date.fromisoformat(TUESDAY).weekday(), 0)
        snapshot = daily([named_unknown("known", 1), unnamed("blank", 2)])
        result = run.execute_run(snapshot, {}, TUESDAY, prior_rows=[])
        self.assertEqual(result["ledger"]["reads_issued"], 0)
        rows = self.rows_by(result)
        self.assertEqual(rows["known"]["status"], "UNKNOWN")
        self.assertEqual(rows["known"]["reason"], "non_monday")
        self.assertEqual(rows["known"]["reads_used"], 0)
        self.assertEqual(rows["blank"]["reason"], "name_missing")
        self.assertEqual(rows["blank"]["reads_used"], 0)
        self.assertTrue(all(row["reads_used"] == 0 for row in result["rows"]))

    def test_partial_day_counts_second_pages_and_skips_weekday_unknowns(self):
        members = [
            meas("m-full", 1),
            meas("m-short", 2),
            named_unknown("known", 3),
            unnamed("blank", 4),
        ]
        payloads = {
            "m-full": {"pages": [page([labelled()], full=True), page([labelled()], full=False)], "views_7d": 7},
            "m-short": {"pages": [page([labelled()], full=False)]},
        }
        result = run.execute_run(daily(members), payloads, TUESDAY)
        rows = self.rows_by(result)
        self.assertEqual(rows["m-full"]["reads_used"], 2)
        self.assertEqual(rows["m-full"]["second_page"], "read")
        self.assertEqual(rows["m-full"]["status"], "MEASURABLE")
        self.assertEqual(rows["m-full"]["views_7d"], 7)
        self.assertEqual(rows["m-full"]["views_note"], "not for inference")
        self.assertEqual(rows["m-short"]["reads_used"], 1)
        self.assertEqual(rows["m-short"]["second_page"], "not_full")
        self.assertEqual(rows["known"]["reads_used"], 0)
        self.assertEqual(rows["known"]["reason"], "non_monday")
        self.assertEqual(rows["blank"]["reason"], "name_missing")
        self.assertEqual(result["ledger"]["reads_issued"], 3)
        self.assertEqual(result["state"]["m-full"]["label_n"], 0)

    def test_new_entrant_without_a_prior_row_is_name_missing(self):
        snapshot = daily([unnamed("fresh", 1), named_unknown("named-new", 2)])
        stale = [b1_member("fresh", status="UNKNOWN", reason="non_monday_no_reads_for_unknown")]
        for prior in ([], stale):
            result = run.execute_run(snapshot, {}, TUESDAY, prior_rows=prior)
            rows = self.rows_by(result)
            self.assertEqual(rows["fresh"]["reason"], "name_missing", prior)
            self.assertNotEqual(rows["fresh"]["reason"], "non_monday")
            self.assertEqual(rows["named-new"]["reason"], "non_monday")
        monday = run.execute_run(
            snapshot,
            {"named-new": {"pages": [page([labelled(False)])]}},
            MONDAY,
            prior_rows=[],
        )
        rows = self.rows_by(monday)
        self.assertEqual(rows["fresh"]["reason"], "name_missing")
        self.assertEqual(rows["fresh"]["reads_used"], 0)
        self.assertEqual(rows["named-new"]["reads_used"], 1)
        self.assertNotEqual(rows["named-new"]["reason"], "non_monday")

    def test_monday_recheck_reads_named_unknown_only(self):
        self.assertEqual(date.fromisoformat(MONDAY).weekday(), 0)
        snapshot = daily([named_unknown("known", 1), unnamed("blank", 2)])
        result = run.execute_run(
            snapshot,
            {"known": {"pages": [page([labelled(False)])]}},
            MONDAY,
        )
        rows = self.rows_by(result)
        self.assertEqual(rows["known"]["reads_used"], 1)
        self.assertEqual(rows["known"]["reason"], "monday_recheck")
        self.assertEqual(rows["known"]["status"], "UNKNOWN")
        self.assertEqual(rows["blank"]["reads_used"], 0)
        self.assertEqual(rows["blank"]["reason"], "name_missing")

    def test_cap_and_skip_order(self):
        self.assertEqual(run.DAILY_READ_CAP, 40)
        members = [meas("m%02d" % index, index) for index in range(1, 42)]
        payloads = {
            member["slug"]: {"pages": [page([labelled()], full=False)]}
            for member in members
        }
        capped = run.execute_run(daily(members), payloads, TUESDAY)
        rows = self.rows_by(capped)
        self.assertEqual(rows["m01"]["status"], "MEASURABLE")
        self.assertEqual(rows["m40"]["reads_used"], 1)
        self.assertEqual(rows["m41"]["status"], "CAPPED")
        self.assertEqual(rows["m41"]["reason"], "cap")
        self.assertEqual(rows["m41"]["reads_used"], 0)
        self.assertEqual(capped["ledger"]["reads_issued"], 40)

        ordered = [
            meas("m-full", 1),
            meas("m-next", 2),
            named_unknown("later", 3),
        ]
        payloads = {
            "m-full": {"pages": [page([labelled()], full=True), page([labelled()], full=False)]},
            "m-next": {"pages": [page([labelled()], full=False)]},
            "later": {"pages": [page([labelled(False)])]},
        }
        tight = run.execute_run(daily(ordered), payloads, MONDAY, budget=2)
        rows = self.rows_by(tight)
        self.assertEqual(rows["m-full"]["reads_used"], 1)
        self.assertEqual(rows["m-full"]["status"], "MEASURABLE")
        self.assertEqual(rows["m-full"]["second_page"], "skipped_cap")
        self.assertEqual(rows["m-next"]["reads_used"], 1)
        self.assertEqual(rows["later"]["status"], "CAPPED")
        self.assertEqual(rows["later"]["reads_used"], 0)
        self.assertEqual(tight["ledger"]["reads_issued"], 2)
        tasks = run.build_tasks(
            run.resolve_members(ordered, {}, {})[0],
            True,
            {"m-full"},
        )
        self.assertEqual([task["kind"] for task in tasks], ["first", "first", "recheck", "second"])
        self.assertEqual([task["slug"] for task in tasks], ["m-full", "m-next", "later", "m-full"])

    def test_rate_limit_retries_once_then_continues(self):
        members = [meas("first", 1), meas("second", 2)]
        payloads = {
            "first": {"pages": [{"attempts": [{"status": 429}, {"status": 429}]}]},
            "second": {"pages": [{"attempts": [
                {"status": 429},
                {"status": 200, "posts": [labelled()], "full": False},
            ]}]},
        }
        result = run.execute_run(daily(members), payloads, TUESDAY)
        rows = self.rows_by(result)
        self.assertEqual(rows["first"]["status"], "RATE_LIMITED")
        self.assertEqual(rows["first"]["reason"], "rate_limited")
        self.assertEqual(rows["first"]["reads_used"], 2)
        self.assertIsNone(rows["first"]["on_topic_posts"])
        self.assertEqual(rows["second"]["status"], "MEASURABLE")
        self.assertEqual(rows["second"]["reads_used"], 2)
        self.assertEqual(rows["second"]["on_topic_posts"], 1)
        self.assertEqual(result["ledger"]["reads_issued"], 4)

    def test_query_terms_are_not_on_topic_evidence(self):
        posts = [
            {"text": "sample floor mint opensea", "author_key": "zz-author-term", "created_at": TUESDAY_AT},
            {"text": "sample floor mint", "on_topic": True, "evidence": "query_term_only", "author_key": "zz-author-only", "created_at": TUESDAY_AT},
            {"text": "sample", "on_topic": False, "evidence": "label", "created_at": TUESDAY_AT},
            {"on_topic": True, "evidence": "label", "author_key": "zz-author-real", "created_at": TUESDAY_AT},
        ]
        result = run.execute_run(
            daily([meas("sample", 1)]),
            {"sample": {"pages": [page(posts, full=False)]}},
            TUESDAY,
        )
        row = result["rows"][0]
        self.assertEqual(row["posts_labelled"], 4)
        self.assertEqual(row["on_topic_posts"], 1)
        self.assertNotEqual(row["on_topic_posts"], row["posts_labelled"])
        blob = json.dumps(result)
        self.assertNotIn("zz-author-term", blob)
        self.assertNotIn("floor mint", blob)
        self.assertNotIn("query_term_only", blob)

    def test_wilson_bar_and_monday_promotion(self):
        self.assertTrue(run.meets_measurable_bar(28, 40))
        self.assertFalse(run.meets_measurable_bar(14, 20))
        self.assertEqual(run.wilson_lower(0, 0), 0.0)
        perfect = [labelled(True, at=MONDAY_AT) for _ in range(20)]
        promoted = run.execute_run(
            daily([named_unknown("ready", 1)]),
            {"ready": {"pages": [page(perfect)]}},
            MONDAY,
        )
        self.assertEqual(promoted["rows"][0]["status"], "MEASURABLE")
        self.assertEqual(promoted["state"]["ready"]["label_n"], 20)
        self.assertEqual(promoted["state"]["ready"]["label_on_topic"], 20)
        mixed = [labelled(True, at=MONDAY_AT) for _ in range(14)] + [labelled(False, at=MONDAY_AT) for _ in range(6)]
        held = run.execute_run(
            daily([named_unknown("early", 1)]),
            {"early": {"pages": [page(mixed)]}},
            MONDAY,
        )
        self.assertEqual(held["rows"][0]["status"], "UNKNOWN")
        self.assertEqual(held["rows"][0]["on_topic_posts"], 14)
        self.assertEqual(held["state"]["early"]["measurement"], "UNKNOWN")

    def test_author_cap_window_and_shared_ledger(self):
        def stamped(key, count):
            return [{"on_topic": True, "evidence": "label", "author_key": key, "created_at": TUESDAY_AT} for _ in range(count)]

        posts = stamped("zz-author-ax", 6)
        posts += stamped("zz-author-cx", 5)
        posts += stamped("zz-author-bx", 1)
        posts.append({"on_topic": True, "evidence": "label", "author_key": "zz-author-bare"})
        posts.append({
            "on_topic": True, "evidence": "label", "author_key": "zz-author-out",
            "created_at": "2026-11-29T12:00:00Z",
        })
        posts.append({
            "on_topic": True, "evidence": "label", "author_key": "zz-author-in",
            "created_at": "2026-11-30T12:00:00Z",
        })
        result = run.execute_run(
            daily([meas("crowd", 1)]),
            {"crowd": {"pages": [page(posts)]}},
            TUESDAY,
        )
        row = result["rows"][0]
        # Untimed posts do not count. ax has 6 and is out. cx, bx, and the in-window author remain.
        self.assertEqual(row["posts_labelled"], 13)
        self.assertEqual(row["authors_independent"], 3)
        self.assertEqual(row["score_note"], "not for inference")
        blob = json.dumps(result)
        self.assertNotIn("zz-author-ax", blob)
        self.assertNotIn("zz-author-out", blob)
        skipped = run.execute_run(
            daily([meas("crowd", 1)]),
            {"crowd": {"pages": [page([labelled()])]}},
            TUESDAY,
            shared_reads=701,
        )
        self.assertEqual(skipped["rows"][0]["status"], "SKIPPED")
        self.assertEqual(skipped["rows"][0]["reason"], "shared_ledger_above_700")
        self.assertEqual(skipped["rows"][0]["reads_used"], 0)
        self.assertTrue(skipped["ledger"]["skipped_shared_budget"])
        self.assertEqual(skipped["ledger"]["reads_issued"], 0)
        allowed = run.execute_run(
            daily([meas("crowd", 1)]),
            {"crowd": {"pages": [page([labelled()])]}},
            TUESDAY,
            shared_reads=700,
        )
        self.assertEqual(allowed["rows"][0]["reads_used"], 1)
        self.assertFalse(allowed["ledger"]["skipped_shared_budget"])

    def test_pace_and_live_path_refused(self):
        slept = []

        def clock():
            return 0.0

        def sleep(seconds):
            slept.append(seconds)

        run.pace_x_read(lambda: "ok", sleep, clock, last_at=0.0)
        self.assertEqual(slept, [run.MIN_X_PACE_SECONDS])
        self.assertGreaterEqual(run.MIN_X_PACE_SECONDS, 3)
        with self.assertRaises(RuntimeError):
            run.execute_run({"members": [], "formers": []}, {}, TUESDAY, live=True)

    def test_former_window_is_logged_without_a_read(self):
        snapshot = daily([meas("kept", 1)], formers=[{
            "slug": "old-one",
            "reasons": ["rank_beyond_hysteresis"],
            "exited_on": "2026-12-01",
            "former_until": "2026-12-15",
        }])
        inside = run.execute_run(snapshot, {"kept": {"pages": [page([labelled()])]}}, "2026-12-15")
        rows = self.rows_by(inside)
        self.assertEqual(rows["old-one"]["status"], "FORMER")
        self.assertEqual(rows["old-one"]["reason"], "former_window")
        self.assertEqual(rows["old-one"]["reads_used"], 0)
        self.assertEqual(rows["old-one"]["membership"], "former")
        outside = run.execute_run(snapshot, {"kept": {"pages": [page([labelled()])]}}, "2026-12-16")
        self.assertNotIn("old-one", [row["slug"] for row in outside["rows"]])

    def test_prior_measurable_is_read_and_rows_carry_stamps(self):
        carry = meas("carry", 1)
        carry.pop("measurement")
        snapshot = daily([carry])
        prior = [b1_member("carry", status="MEASURABLE")]
        result = run.execute_run(
            snapshot,
            {"carry": {"pages": [page([labelled()])]}},
            TUESDAY,
            prior_rows=prior,
        )
        row = result["rows"][0]
        self.assertEqual(row["status"], "MEASURABLE")
        self.assertEqual(row["reads_used"], 1)
        self.assertNotEqual(row["reason"], "non_monday")
        self.assertEqual(row["script_version"], "nh05-xbuzz-v1")
        self.assertEqual(row["universe_version"], "B1")
        self.assertEqual(row["names_version"], "v4")
        self.assertEqual(row["query_version"], "v2")
        self.assertFalse(row["feeds_call"])
        self.assertTrue(row["descriptive_only"])
        self.assertEqual(row["item_9"], "NOT_ARMED")
        self.assertEqual(row["lead_lag"], "not_part_of_nh05")
        self.assertEqual(result["ledger"]["live_x"], False)
        self.assertEqual(result["ledger"]["pace_seconds"], 3)


class PrivacyTests(XBuzzCase):
    def test_clonex_title_and_private_post_fields_stay_out(self):
        hidden = "hidetitle"
        unsafe = "CloneX " + "by " + hidden
        snap = freeze([coll(
            "clonex",
            name=unsafe,
            onchain_name="CloneX",
            twitter_username="do-not-keep",
            owner="0x" + "33" * 20,
        )])
        blob = json.dumps(snap)
        self.assertIn("CloneX", blob)
        self.assertNotIn(hidden, blob)
        self.assertNotIn("do-not-keep", blob)
        self.assertNotIn("0x" + "33" * 20, blob)
        self.assertTrue(snap["members"][0]["title_redacted"])
        self.assertEqual(snap["members"][0]["safe_name"], "CloneX")
        snap["members"][0]["measurement"] = "MEASURABLE"
        posts = [{
            "post_id": "post-99",
            "author_id": "author-99",
            "author_key": "zz-author-hidden",
            "text": "secret post text",
            "on_topic": True,
            "evidence": "label",
        }]
        result = run.execute_run(
            snap,
            {"clonex": {"pages": [page(posts)]}},
            TUESDAY,
        )
        dumped = json.dumps(result)
        for forbidden in ("post-99", "author-99", "zz-author-hidden", "secret post text", hidden, "do-not-keep"):
            self.assertNotIn(forbidden, dumped)
        self.assertEqual(result["rows"][0]["safe_name"], "CloneX")
        self.assertFalse(result["rows"][0]["feeds_call"])

    def test_package_files_have_no_handles_or_founder_wording(self):
        root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "xbuzz"))
        handle = re.compile(r'"@[A-Za-z0-9_]{2,}"')
        for dirpath, dirs, files in os.walk(root):
            dirs[:] = [name for name in dirs if name != "__pycache__"]
            for name in files:
                if not (name.endswith(".py") or name.endswith(".json") or name == "VERSION"):
                    continue
                path = os.path.join(dirpath, name)
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
                self.assertNotIn("founder", text.lower(), path)
                self.assertIsNone(handle.search(text), path)
                if name.endswith(".json") or name == "VERSION":
                    self.assertNotIn("-from:", text, path)
                    self.assertNotIn("0x", text, path)
                    self.assertIsNone(re.search(r"(?<![0-9A-Za-z])[0-9a-fA-F]{64}(?![0-9a-fA-F])", text), path)


class CliTests(XBuzzCase):
    def test_cli_freeze_is_append_only_and_run_uses_the_payload(self):
        root = tempfile.mkdtemp()
        previous_path = os.path.join(root, "previous.json")
        primary_path = os.path.join(root, "primary.json")
        history_path = os.path.join(root, "history.jsonl")
        out_path = os.path.join(root, "universe.json")
        with open(previous_path, "w", encoding="utf-8") as fh:
            json.dump({"members": [], "formers": []}, fh)
        with open(primary_path, "w", encoding="utf-8") as fh:
            json.dump(primary([coll("alpha", 10)]), fh)
        code = main([
            "freeze", "--now", NOW, "--previous", previous_path, "--primary", primary_path,
            "--history", history_path, "--out", out_path,
        ])
        self.assertEqual(code, 0)
        with open(history_path, encoding="utf-8") as fh:
            self.assertEqual(len(fh.read().splitlines()), 1)
        code = main([
            "freeze", "--now", "2026-11-30T12:00:00Z", "--previous", out_path, "--primary", primary_path,
            "--history", history_path, "--out", out_path,
        ])
        self.assertEqual(code, 0)
        with open(history_path, encoding="utf-8") as fh:
            self.assertEqual(len(fh.read().splitlines()), 1)
        code = main([
            "freeze", "--now", "2026-12-07T00:00:00Z", "--previous", out_path, "--primary", primary_path,
            "--history", history_path, "--out", out_path,
        ])
        self.assertEqual(code, 0)
        with open(history_path, encoding="utf-8") as fh:
            self.assertEqual(len(fh.read().splitlines()), 2)
        payload_path = os.path.join(root, "payload.json")
        state_path = os.path.join(root, "state.json")
        rows_path = os.path.join(root, "rows.jsonl")
        ledger_path = os.path.join(root, "ledger.json")
        with open(payload_path, "w", encoding="utf-8") as fh:
            json.dump({"alpha": {"pages": [page([labelled()])]}}, fh)
        with open(state_path, "w", encoding="utf-8") as fh:
            json.dump({"alpha": {"measurement": "MEASURABLE", "label_on_topic": 20, "label_n": 20}}, fh)
        code = main([
            "run", "--date", TUESDAY, "--universe", out_path, "--payload", payload_path,
            "--state", state_path, "--out", rows_path, "--ledger", ledger_path,
        ])
        self.assertEqual(code, 0)
        with open(rows_path, encoding="utf-8") as fh:
            row = json.loads(fh.readline())
        self.assertEqual(row["slug"], "alpha")
        self.assertEqual(row["reads_used"], 1)
        self.assertEqual(row["script_version"], "nh05-xbuzz-v1")
        with open(ledger_path, encoding="utf-8") as fh:
            ledger = json.load(fh)
        self.assertEqual(ledger["reads_issued"], 1)
        self.assertEqual(ledger["cap"], 40)
        self.assertFalse(ledger["PREFETCH_OVER_CAP"])
        self.assertFalse(ledger["feeds_call"])
        self.assertFalse(os.path.exists(rows_path + ".tmp"))
        refused = main([
            "run", "--date", TUESDAY, "--universe", out_path, "--payload", payload_path,
            "--out", rows_path, "--ledger", ledger_path, "--budget", "100",
        ])
        self.assertEqual(refused, 2)


class ChallengerTests(XBuzzCase):
    def test_budget_above_the_cap_is_rejected_and_prefetch_is_counted(self):
        self.assertEqual(run.DAILY_READ_CAP, 40)
        with self.assertRaises(ValueError):
            run.execute_run(daily([meas("one", 1)]), {}, TUESDAY, budget=41)
        with self.assertRaises(ValueError):
            run.plan_reads([meas("one", 1)], TUESDAY, budget=100)
        pages = [{"posts": [labelled()], "status": 200, "full": False} for _ in range(41)]
        result = run.execute_run(
            daily([meas("one", 1)]),
            {"one": {"pages": pages}},
            TUESDAY,
        )
        self.assertEqual(result["ledger"]["cap"], 40)
        self.assertEqual(result["ledger"]["pages_prefetched"], 41)
        self.assertEqual(result["ledger"]["pages_scored"], 1)
        self.assertTrue(result["ledger"]["PREFETCH_OVER_CAP"])
        self.assertEqual(result["ledger"]["reads_issued"], 1)

    def test_non_2xx_is_error_and_only_429_and_5xx_retry(self):
        members = [meas("limit", 1), meas("crash", 2), meas("missing", 3), meas("blank", 4), meas("words", 5)]
        payloads = {
            "limit": {"pages": [{"attempts": [
                {"status": 429},
                {"status": 429},
                {"status": 200, "posts": [labelled()], "full": False},
            ]}]},
            "crash": {"pages": [{"attempts": [{"status": 500}, {"status": 500}]}]},
            "missing": {"pages": [{"attempts": [
                {"status": 404, "posts": [labelled()]},
                {"status": 200, "posts": [labelled()]},
            ]}]},
            "blank": {"pages": [page([])]},
            "words": {"pages": [{"status": "nope", "posts": [labelled()]}]},
        }
        result = run.execute_run(daily(members), payloads, TUESDAY)
        rows = self.rows_by(result)
        self.assertEqual(rows["limit"]["status"], "RATE_LIMITED")
        self.assertEqual(rows["limit"]["reads_used"], 2)
        self.assertIsNone(rows["limit"]["on_topic_posts"])
        self.assertNotEqual(rows["limit"]["status"], "MEASURABLE")
        self.assertEqual(rows["crash"]["status"], "ERROR")
        self.assertEqual(rows["crash"]["reads_used"], 2)
        self.assertIsNone(rows["crash"]["on_topic_posts"])
        self.assertFalse(rows["crash"]["gate_counts"])
        self.assertEqual(rows["missing"]["status"], "ERROR")
        self.assertEqual(rows["missing"]["reads_used"], 1)
        self.assertEqual(rows["blank"]["status"], "MEASURABLE")
        self.assertEqual(rows["blank"]["on_topic_posts"], 0)
        self.assertEqual(rows["blank"]["posts_labelled"], 0)
        self.assertEqual(rows["words"]["status"], "ERROR")
        recovered = run.execute_run(
            daily([meas("back", 1)]),
            {"back": {"pages": [{"attempts": [{"status": 503}, {"status": 200, "posts": [labelled()], "full": False}]}]}},
            TUESDAY,
        )
        self.assertEqual(recovered["rows"][0]["status"], "MEASURABLE")
        self.assertEqual(recovered["rows"][0]["reads_used"], 2)
        self.assertEqual(recovered["rows"][0]["on_topic_posts"], 1)
        gate = run.counts_for_gate(
            result["rows"],
            _snap([row["slug"] for row in result["rows"]]),
            window_start="2026-11-30",
        )
        self.assertEqual(gate["daily_rows"], 1)
        self.assertEqual(gate["measurable"], 1)
        self.assertFalse(gate["useful"])
        self.assertEqual(gate["verdict"], "THIN")
        self.assertNotIn("useful_pooled", gate)
        blocked = run.execute_run(
            daily([meas("denied", 1)]),
            {"denied": {"pages": [{"attempts": [
                {"status": 403, "posts": [labelled()]},
                {"status": 200, "posts": [labelled()]},
            ]}]}},
            TUESDAY,
        )
        self.assertEqual(run._http_class(403), "error")
        self.assertEqual(blocked["rows"][0]["status"], "ERROR")
        self.assertEqual(blocked["rows"][0]["reads_used"], 1)
        self.assertIsNone(blocked["rows"][0]["on_topic_posts"])

    def test_incumbent_query_stays_frozen_when_the_title_changes(self):
        frozen_query = '(alpha OR "Frozen Name") -is:retweet -is:reply'
        previous = daily([b1_member("alpha", safe_name="Frozen Name", query=frozen_query, onchain_name="Frozen Name")])
        snap = freeze([coll("alpha", name="Other Title", onchain_name="Other Title")], previous)
        member = snap["members"][0]
        self.assertEqual(member["query"], frozen_query)
        self.assertEqual(member["safe_name"], "Frozen Name")
        self.assertTrue(member["identity_changed"])
        self.assertNotIn("Other Title", json.dumps(member))

    def test_stamps_are_refused_and_an_a_list_is_not_carried(self):
        with self.assertRaises(ValueError):
            run.execute_run(
                {"members": [meas("one", 1)], "formers": [], "universe_version": "A", "names_version": "v1", "query_version": "v1"},
                {},
                TUESDAY,
            )
        carry = meas("carry", 1)
        carry.pop("measurement")
        with self.assertRaises(ValueError):
            run.execute_run(
                daily([carry]),
                {},
                TUESDAY,
                prior_rows=[{
                    "slug": "carry", "status": "MEASURABLE",
                    "universe_version": "A", "names_version": "v1", "query_version": "v1",
                }],
            )
        a_list = {
            "universe_version": "A", "names_version": "v1", "query_version": "v1",
            "members": [dict(slug="a-only", safe_name="A Only", universe_version="A", names_version="v1", query_version="v1")],
            "formers": [],
        }
        failed = freeze([], previous=a_list, sources={"primary": {"ok": False}, "fallback": {"ok": False}})
        self.assertEqual(failed["status"], "SNAPSHOT_FAILED")
        self.assertEqual(failed["universe_version"], "B1")
        self.assertEqual(failed["members"], [])
        self.assertEqual(failed["dropped_unstamped"], ["a-only"])
        self.assertNotIn("a-only", json.dumps(failed["members"]))

    def test_window_duplicates_bad_slug_and_freeze_instant(self):
        posts = [labelled(True, at=None), labelled()]
        counted = run.execute_run(daily([meas("timed", 1)]), {"timed": {"pages": [page(posts)]}}, TUESDAY)
        self.assertEqual(counted["rows"][0]["posts_labelled"], 1)
        self.assertEqual(counted["rows"][0]["on_topic_posts"], 1)
        dup = run.execute_run(daily([meas("dup", 1), meas("dup", 2)]), {"dup": {"pages": [page([labelled()])]}}, TUESDAY)
        self.assertEqual([row["slug"] for row in dup["rows"]], ["dup"])
        bad = run.execute_run(daily([{"slug": "Not Ok", "safe_name": "Nope", **ARM}]), {}, TUESDAY)
        self.assertEqual(bad["rows"][0]["reason"], "bad_slug")
        self.assertEqual(bad["rows"][0]["reads_used"], 0)
        self.assertEqual(bad["rows"][0]["slug"], "Not Ok")
        self.assertFalse(universe.should_freeze("2026-11-29T23:00:00Z", []))
        self.assertFalse(universe.should_freeze("2026-11-30T00:00:01Z", []))
        self.assertTrue(universe.should_freeze(NOW, []))
        with self.assertRaises(ValueError):
            freeze([coll("late")], now="2026-11-30T00:00:01Z")
        made = freeze([coll("alpha")])
        self.assertEqual(made["frozen_at"], NOW)

    def test_mutation_pins(self):
        self.assertFalse(run.meets_measurable_bar(27, 40))
        self.assertTrue(run.meets_measurable_bar(28, 40))
        self.assertEqual(run.PAGE_FULL, 20)
        self.assertEqual(run.LABEL_POOL_MAX, 40)
        nineteen = [{"posts": [labelled() for _ in range(19)], "status": 200}, {"posts": [labelled()], "status": 200}]
        twenty = [{"posts": [labelled() for _ in range(20)], "status": 200}, {"posts": [labelled()], "status": 200}]
        short = run.execute_run(daily([meas("short", 1)]), {"short": {"pages": nineteen}}, TUESDAY)
        full = run.execute_run(daily([meas("full", 1)]), {"full": {"pages": twenty}}, TUESDAY)
        self.assertEqual(short["rows"][0]["reads_used"], 1)
        self.assertEqual(short["rows"][0]["second_page"], "not_full")
        self.assertEqual(full["rows"][0]["reads_used"], 2)
        self.assertEqual(full["rows"][0]["second_page"], "read")
        pool = [labelled(True, at=MONDAY_AT) for _ in range(41)]
        pooled = run.execute_run(daily([named_unknown("pool", 1)]), {"pool": {"pages": [page(pool)]}}, MONDAY)
        self.assertEqual(pooled["state"]["pool"]["label_n"], 40)
        snap = freeze([coll("lil-bangers-", name="Lil Bangers")])
        self.assertIn("lil-bangers-", names.BY_SLUG)
        self.assertNotIn("lil_bangers", names.BY_SLUG)
        self.assertEqual(snap["members"][0]["slug"], "lil-bangers-")
        self.assertEqual(
            snap["members"][0]["query"],
            '(lil-bangers- OR "Lil Bangers" OR "Lil\' Bangers") -is:retweet -is:reply',
        )
        self.assertNotIn("lil_bangers", snap["members"][0]["query"])
        buyers = freeze([coll("nobuyers", unique_buyers_7d=None, top3_wallet_share=0.1)])
        self.assertEqual(buyers["members"][0]["flags"], ["WASH_UNCHECKED"])
        self.assertEqual(buyers["members"][0]["buyers_check"], "unchecked")
        self.assertIsNone(buyers["members"][0]["unique_buyers_7d"])

    def _gate_row(self, slug, posts, day, status="MEASURABLE", **extra):
        row = dict(ARM)
        row.update(slug=slug, status=status, on_topic_posts=posts, date=day)
        row.update(extra)
        return row

    def _days(self, count, start=date(2026, 12, 1)):
        return [(start + timedelta(days=offset)).isoformat() for offset in range(count)]

    def _gate(self, rows, slugs, start="2026-11-30", end=None):
        kwargs = {"window_start": start}
        if end is not None:
            kwargs["window_end"] = end
        return run.counts_for_gate(rows, _snap(slugs) if isinstance(slugs, list) and (not slugs or isinstance(slugs[0], str)) else slugs, **kwargs)

    def test_gate_dedupes_dates_stamps_window_and_both_readings(self):
        week = self._days(7)
        slugs = ["c%d" % index for index in range(8)]
        repeated = [self._gate_row(slug, 5, "2026-12-01") for slug in slugs for _ in range(7)]
        repeats = self._gate(repeated, slugs)
        self.assertEqual(repeats["rows_by_collection"]["c0"], 1)
        self.assertEqual(repeats["qualifying"], [])
        self.assertFalse(repeats["useful"])
        self.assertEqual(repeats["verdict"], "THIN")
        four = self._days(4)
        mixed = [self._gate_row("solo", 5, day) for day in four]
        mixed += [self._gate_row("solo", 5, four[0]) for _ in range(3)]
        self.assertEqual(self._gate(mixed, ["solo"])["rows_by_collection"]["solo"], 4)

        early = [self._gate_row("early", 9, "2026-11-%02d" % day) for day in range(10, 17)]
        self.assertEqual(self._gate(early, ["early"])["daily_rows"], 0)
        late = [self._gate_row("edge", 5, day) for day in self._days(6)]
        late.append(self._gate_row("edge", 5, "2026-12-22"))
        edge = self._gate(late, ["edge"])
        self.assertEqual(edge["rows_by_collection"]["edge"], 6)
        self.assertNotIn("edge", edge["qualifying"])
        outsider = [self._gate_row("outsider", 5, day) for day in week]
        self.assertEqual(self._gate(outsider, ["insider"])["daily_rows"], 0)

        option_a = []
        for day in week:
            row = self._gate_row("a-only", 9, day)
            row["universe_version"] = "A"
            row["names_version"] = "v1"
            row["query_version"] = "v1"
            option_a.append(row)
        self.assertEqual(self._gate(option_a, ["a-only"])["daily_rows"], 0)

        no_data = [self._gate_row("kept", 6, week[0])]
        for status in ("RATE_LIMITED", "CAPPED", "SKIPPED", "FORMER", "ERROR"):
            no_data.append(self._gate_row(status.lower(), 9, week[0], status=status))
        no_data.append(self._gate_row("kept", None, week[1]))
        thin = self._gate(no_data, ["kept", "rate_limited", "capped", "skipped", "former", "error"])
        self.assertEqual(thin["daily_rows"], 1)
        self.assertEqual(thin["measurable"], 1)
        self.assertNotIn("kept", thin["qualifying"])

        six = [self._gate_row("short", 5, day) for day in self._days(6)]
        self.assertNotIn("short", self._gate(six, ["short"])["qualifying"])

        ready = [self._gate_row("ready", 5, day) for day in week]
        lows = []
        for index, day in enumerate(week):
            lows.append(self._gate_row("low", [0, 0, 0, 4, 20, 20, 20][index], day))
        high = []
        for index in range(7):
            high.extend(self._gate_row("h%d" % index, 5, day) for day in week)
        pooled = self._gate(high + lows, ["h%d" % index for index in range(7)] + ["low"])
        self.assertEqual(pooled["qualifying_collections"], 8)
        self.assertFalse(pooled["useful"])
        self.assertEqual(pooled["verdict"], "THIN")
        self.assertLess(pooled["median_by_collection"]["low"], 5)

        dragged = []
        for index in range(10):
            dragged.extend(self._gate_row("z%d" % index, 0, day) for day in self._days(6))
        clean = [self._gate_row("q%d" % index, 5, day) for index in range(8) for day in week]
        slugs = ["q%d" % index for index in range(8)] + ["z%d" % index for index in range(10)]
        clean_gate = self._gate(clean + dragged, slugs)
        self.assertTrue(clean_gate["useful"])
        self.assertEqual(clean_gate["verdict"], "USEFUL")

        mean_trap = []
        for index in range(8):
            for offset, posts in enumerate([0, 0, 0, 4, 20, 20, 20]):
                mean_trap.append(self._gate_row("m%d" % index, posts, week[offset]))
        trap = self._gate(mean_trap, ["m%d" % index for index in range(8)])
        self.assertEqual(trap["median_by_collection"]["m0"], 4)
        self.assertFalse(trap["useful"])
        self.assertEqual(trap["verdict"], "THIN")
        self.assertGreater(sum(trap["on_topic_posts"]) / len(trap["on_topic_posts"]), 5)

        split = []
        for index in range(4):
            split.extend(self._gate_row("high%d" % index, 10, day) for day in week)
            split.extend(self._gate_row("low%d" % index, 1, day) for day in week)
        split_slugs = ["high%d" % index for index in range(4)] + ["low%d" % index for index in range(4)]
        halves = self._gate(split, split_slugs)
        self.assertEqual(halves["qualifying_collections"], 8)
        self.assertFalse(halves["useful"])
        self.assertEqual(halves["verdict"], "THIN")
        self.assertNotIn("useful_pooled", halves)
        self.assertNotIn("useful_per_collection", halves)

        eight = [self._gate_row("c%d" % index, 5, day) for index in range(8) for day in week]
        eight_gate = self._gate(eight, ["c%d" % index for index in range(8)])
        self.assertTrue(eight_gate["useful"])
        self.assertEqual(eight_gate["verdict"], "USEFUL")
        seven = [self._gate_row("s%d" % index, 5, day) for index in range(7) for day in week]
        self.assertFalse(self._gate(seven, ["s%d" % index for index in range(7)])["useful"])
        extra = eight + [self._gate_row("tail", 1, day) for day in week]
        extra_gate = self._gate(extra, ["c%d" % index for index in range(8)] + ["tail"])
        self.assertEqual(extra_gate["qualifying_collections"], 9)
        self.assertTrue(extra_gate["useful"])
        self.assertEqual(extra_gate["verdict"], "USEFUL")
        zeros = eight + [self._gate_row("z%d" % index, 0, day) for index in range(4) for day in week]
        zero_slugs = ["c%d" % index for index in range(8)] + ["z%d" % index for index in range(4)]
        self.assertTrue(self._gate(zeros, zero_slugs)["useful"])

        inclusive = [self._gate_row("edge21", 5, day) for day in self._days(6, date(2026, 12, 15))]
        inclusive.append(self._gate_row("edge21", 5, "2026-12-21"))
        self.assertIn("edge21", self._gate(inclusive, ["edge21"])["qualifying"])
        with self.assertRaises(ValueError):
            self._gate(inclusive, ["edge21"], end="2026-12-22")
        with self.assertRaises(ValueError):
            self._gate(week and [], ["kept"], start="2026-11-29")
        with self.assertRaises(ValueError):
            run.counts_for_gate([], _snap(["kept"]), window_start=None)
        with self.assertRaises(ValueError):
            run.counts_for_gate(
                [self._gate_row("kept", 5, "2026-12-01"), self._gate_row("kept", 1, "2026-12-01")],
                _snap(["kept"]),
                window_start="2026-11-30",
            )
        same = [self._gate_row("kept", 5, "2026-12-01"), self._gate_row("kept", 5, "2026-12-01")]
        self.assertEqual(self._gate(same, ["kept"])["daily_rows"], 1)
        self.assertEqual(self._gate(same, ["kept"])["on_topic_posts"], [5])
        with self.assertRaises(ValueError):
            self._gate([self._gate_row("kept", -1, "2026-12-01")], ["kept"])
        with self.assertRaises(ValueError):
            run.counts_for_gate([], {"members": [b1_member("kept")], "frozen_at": "2026-11-30T00:00:00Z"}, window_start="2026-11-30")
        option_a_universe = _snap(["kept"])
        option_a_universe["universe_version"] = "A"
        option_a_universe["names_version"] = "v1"
        option_a_universe["query_version"] = "v1"
        with self.assertRaises(ValueError):
            run.counts_for_gate([], option_a_universe, window_start="2026-11-30")
        early_freeze = _snap(["later"], frozen_at="2026-11-16T00:00:00Z")
        november = [self._gate_row("later", 9, "2026-11-20")]
        self.assertEqual(run.counts_for_gate(november, early_freeze, window_start="2026-11-30")["daily_rows"], 0)
        week_one = _snap(["only-early"], frozen_at="2026-11-30T00:00:00Z")
        week_two = _snap(["only-late"], frozen_at="2026-12-07T00:00:00Z")
        dated = [
            self._gate_row("only-early", 5, "2026-12-03"),
            self._gate_row("only-early", 5, "2026-12-08"),
            self._gate_row("only-late", 5, "2026-12-03"),
            self._gate_row("only-late", 5, "2026-12-08"),
        ]
        covered = run.counts_for_gate(dated, [week_one, week_two], window_start="2026-11-30")
        self.assertEqual(covered["rows_by_collection"], {"only-early": 1, "only-late": 1})
        with open(run.__file__, encoding="utf-8") as fh:
            self.assertNotIn("GATE_MEMBERSHIP", fh.read())

        even = [0, 1, 2, 4, 5, 9, 9, 9]
        even_rows = []
        even_days = self._days(8)
        for index in range(8):
            for offset, posts in enumerate(even):
                even_rows.append(self._gate_row("e%d" % index, posts, even_days[offset]))
            even_rows.append(self._gate_row("e%d" % index, None, "2026-12-20"))
        even_gate = self._gate(even_rows, ["e%d" % index for index in range(8)])
        self.assertEqual(even_gate["rows_by_collection"]["e0"], 8)
        self.assertEqual(even_gate["median_by_collection"]["e0"], 4.5)
        self.assertFalse(even_gate["useful"])
        self.assertEqual(even_gate["verdict"], "THIN")

        first_days = self._days(7, date(2026, 11, 30))
        second_days = self._days(7, date(2026, 12, 7))
        week_one = _snap(["c%02d" % index for index in range(30)], frozen_at="2026-11-30T00:00:00Z")
        week_two = _snap(["c%02d" % index for index in range(1, 30)] + ["c30"], frozen_at="2026-12-07T00:00:00Z")
        rotated = []
        for index in range(30):
            rotated.extend(self._gate_row("c%02d" % index, 5, day) for day in first_days)
        rotated.extend(self._gate_row("c30", 5, day) for day in second_days)
        rotated_gate = run.counts_for_gate(rotated, [week_one, week_two], window_start="2026-11-30")
        self.assertEqual(rotated_gate["qualifying_collections"], 31)
        self.assertEqual(rotated_gate["verdict"], "USEFUL")

        boundary_days = self._days(7, date(2026, 11, 30))
        boundary = self._gate([self._gate_row("monday", 5, day) for day in boundary_days], ["monday"])
        self.assertIn("monday", boundary["qualifying"])

        late_snap = _snap(["only-late"], frozen_at="2026-12-07T00:00:00Z")
        early_snap = _snap(["only-early"], frozen_at="2026-11-30T00:00:00Z")
        unordered = run.counts_for_gate(
            [self._gate_row("only-early", 5, "2026-12-03")],
            [late_snap, early_snap],
            window_start="2026-11-30",
        )
        self.assertEqual(unordered["daily_rows"], 1)
        before = run.counts_for_gate(
            [self._gate_row("only-late", 5, "2026-12-01")],
            [late_snap],
            window_start="2026-11-30",
        )
        self.assertEqual(before["daily_rows"], 0)

        with self.assertRaisesRegex(ValueError, "universe stamps"):
            run.counts_for_gate([], ["kept"], window_start="2026-11-30")
        stamped = _snap(["kept"])
        stamped["members"][0]["universe_version"] = "A"
        stamped["members"][0]["names_version"] = "v1"
        stamped["members"][0]["query_version"] = "v1"
        with self.assertRaisesRegex(ValueError, "universe stamps"):
            run.counts_for_gate([], stamped, window_start="2026-11-30")
        with self.assertRaisesRegex(ValueError, "universe size"):
            run.counts_for_gate([], _snap(["n%02d" % index for index in range(31)]), window_start="2026-11-30")
        missing_freeze = _snap(["kept"])
        del missing_freeze["frozen_at"]
        with self.assertRaisesRegex(ValueError, "universe freeze"):
            run.counts_for_gate([], missing_freeze, window_start="2026-11-30")
        same_day = _snap(["other"], frozen_at="2026-11-30T18:00:00Z")
        with self.assertRaisesRegex(ValueError, "universe freeze"):
            run.counts_for_gate([], [_snap(["kept"]), same_day], window_start="2026-11-30")
        with self.assertRaisesRegex(ValueError, "count"):
            self._gate([self._gate_row("kept", True, "2026-12-01")], ["kept"])
        with self.assertRaisesRegex(ValueError, "count"):
            self._gate([self._gate_row("kept", 5.0, "2026-12-01")], ["kept"])
        with self.assertRaisesRegex(ValueError, "count"):
            self._gate([self._gate_row("kept", float("nan"), "2026-12-01")], ["kept"])
        with self.assertRaisesRegex(ValueError, "gate window"):
            self._gate([], ["kept"], start="2026-12-01")

    def test_missed_monday_is_logged_and_a_former_keeps_its_name(self):
        previous = daily([b1_member("kept", safe_name="Kept")])
        missed = universe.freeze_week("2026-11-30T18:00:00Z", {"primary": {"ok": False}}, previous, [])
        self.assertTrue(missed["appended"])
        self.assertEqual(missed["status"], "MISSED")
        self.assertEqual(missed["snapshot"]["reason"], "freeze_missed")
        self.assertEqual([member["slug"] for member in missed["snapshot"]["members"]], ["kept"])
        again = universe.freeze_week(
            "2026-11-30T19:00:00Z", {"primary": {"ok": False}}, missed["snapshot"], [missed["snapshot"]],
        )
        self.assertFalse(again["appended"])
        self.assertEqual(again["status"], "NOT_DUE")
        first = freeze([
            coll("alpha", name="Frozen Name", volume=80),
            coll("keeper", volume=40),
        ])
        frozen_query = next(member["query"] for member in first["members"] if member["slug"] == "alpha")
        second = freeze([coll("keeper", volume=90)], previous=first, now="2026-12-07T00:00:00Z")
        self.assertNotIn("alpha", [member["slug"] for member in second["members"]])
        former = next(row for row in second["formers"] if row["slug"] == "alpha")
        self.assertEqual(former["former_until"], "2026-12-21")
        self.assertEqual(former["query"], frozen_query)
        self.assertEqual(former["safe_name"], "Frozen Name")
        third = freeze(
            [coll("alpha", name="Other Title", onchain_name="Other Title", volume=100), coll("keeper", volume=40)],
            previous=second,
            now="2026-12-14T00:00:00Z",
        )
        member = next(row for row in third["members"] if row["slug"] == "alpha")
        self.assertEqual(member["query"], frozen_query)
        self.assertEqual(member["safe_name"], "Frozen Name")
        self.assertTrue(member["identity_changed"])
        self.assertNotIn("Other Title", json.dumps(member))
        self.assertNotIn("alpha", [row["slug"] for row in third["formers"]])


if __name__ == "__main__":
    unittest.main()
