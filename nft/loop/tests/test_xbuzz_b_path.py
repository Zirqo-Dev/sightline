"""NH-05 option B glue. Offline: no live HTTP."""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from datetime import date, timedelta
from io import StringIO

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import opensea
import xbuzz_freeze_job as job
from xbuzz import run, stamps
from xbuzz.cli import FAILS_CLOSED_READING, MISSED_LIST_READING, main
from xbuzz.public import PublicError, assert_public

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
ARM = {
    "universe_version": "B1",
    "names_version": "v4",
    "query_version": "v2",
}
MONDAY = "2026-12-14"
LATE = "2026-12-14T00:45:00Z"
WEEK2 = "2026-12-21T00:05:00Z"


def _clean(text):
    problems = []
    if ("foun" + "der") in text.lower():
        problems.append("word")
    if ("-" + "from:") in text:
        problems.append("from")
    if ("@" + "handle") in text:
        problems.append("at")
    if re.search(("0" + "x") + r"[0-9a-fA-F]{8,}", text):
        problems.append("hex")
    return problems


def _member(slug, measurement="UNKNOWN", rank=1, query=None):
    row = dict(ARM)
    row.update(
        slug=slug,
        chain="ethereum",
        rank=rank,
        safe_name="Name " + slug,
        query=query if query is not None else (slug + " nft"),
        measurement=measurement,
    )
    return row


def _snapshot(members, frozen_at=MONDAY + "T00:00:00Z", status="ok"):
    doc = dict(ARM)
    doc.update(members=members, formers=[], frozen_at=frozen_at, status=status)
    return doc


def _write(path, doc):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh)


def _jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, sort_keys=True) + "\n")


def _read_jsonl(path):
    rows = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            if line.strip():
                rows.append(json.loads(line))
    return rows


def _bytes(path):
    with open(path, "rb") as fh:
        return fh.read()


def _stamp(path):
    return os.stat(path).st_mtime_ns, _bytes(path)


class Listing:
    """Enough eligible rows for a real top-30 selection. No network."""

    def __init__(self, fail=None, eligible=35, extra_bad=2):
        self.fail = fail
        self.calls = []
        self.rows = []
        for index in range(1, eligible + 1):
            self.rows.append(self._row("b%02d" % index, 5000 - index, True))
        for index in range(eligible + 1, eligible + 1 + extra_bad):
            self.rows.append(self._row("x%02d" % index, 10, False))

    @staticmethod
    def _row(slug, volume, verified):
        return {
            "slug": slug,
            "collection": slug,
            "chain": "ethereum",
            "name": "Set " + slug,
            "safelist_status": "verified" if verified else "not_requested",
            "is_disabled": False,
            "total_supply": 1000,
            "num_owners": 500,
            "volume_7d": volume,
            "sales_7d": 40,
            "unique_buyers_7d": 20,
            "top3_wallet_share": 0.1,
            "redeemable": False,
        }

    def request(self, path, params):
        self.calls.append((path, dict(params)))
        if self.fail == "auth":
            raise opensea.AuthError()
        if params.get("limit") == 1 or params.get("chain") == "base":
            return {"collections": [], "next": None}
        return {"collections": self.rows, "next": None}


def _posts(day, count):
    stamp = (date.fromisoformat(day) - timedelta(days=1)).isoformat() + "T12:00:00Z"
    return [
        {"on_topic": True, "evidence": "label", "created_at": stamp, "author_key": "p1"}
        for _ in range(count)
    ]


class PathCase(unittest.TestCase):
    def setUp(self):
        self._urlopen = urllib.request.urlopen

        def blocked(*_args, **_kwargs):
            raise AssertionError("live call")

        urllib.request.urlopen = blocked
        self._env = {
            key: os.environ.get(key)
            for key in ("XBUZZ_B_FREEZE_ENABLED", "OPENSEA_API_KEY", "GITHUB_STEP_SUMMARY")
        }
        for key in self._env:
            os.environ.pop(key, None)

    def tearDown(self):
        urllib.request.urlopen = self._urlopen
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def _freeze(self, data, when, client=None, enabled=True, **extra):
        if client is None:
            client = Listing()
        result = job.run_freeze(
            data, when, None, enabled, client=client, code_sha="code-sha", **extra
        )
        return result, client

    def _public(self, data):
        return os.path.join(data, "nft-pilot", "xbuzz-b")

    def _run_day(self, day, universe, public, payload_root, state, counts, prior=None):
        payload = {
            slug: {"pages": [{"posts": _posts(day, count), "full": False, "status": 200}]}
            for slug, count in counts.items()
            if count
        }
        payload_path = os.path.join(payload_root, "payload_%s.json" % day)
        with open(payload_path, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        rows_dir = os.path.join(public, "rows")
        ledger_dir = os.path.join(public, "ledger")
        os.makedirs(rows_dir, exist_ok=True)
        os.makedirs(ledger_dir, exist_ok=True)
        rows_path = os.path.join(rows_dir, "rows_%s.jsonl" % day)
        ledger_path = os.path.join(ledger_dir, "ledger_%s.json" % day)
        state_next = os.path.join(public, "state.next.json")
        argv = [
            "run", "--date", day, "--universe", universe, "--payload", payload_path,
            "--out", rows_path, "--ledger", ledger_path, "--state-out", state_next,
            "--budget", "40", "--refuse-existing",
        ]
        if os.path.exists(state):
            argv.extend(["--state", state])
        if prior:
            argv.extend(["--prior", prior])
        code = main(argv)
        self.assertEqual(code, 0, day)
        os.replace(state_next, state)
        return rows_path

    def _slugs(self, universe, count=8):
        doc = json.load(open(universe, encoding="utf-8"))
        ordered = sorted(doc["members"], key=lambda item: item["rank"])
        return [item["slug"] for item in ordered[:count]], doc

    def _gate(self, history, rows_dir, out):
        os.makedirs(os.path.dirname(out), exist_ok=True)
        err = StringIO()
        old = sys.stderr
        sys.stderr = err
        try:
            code = main([
                "gate", "--history", history, "--rows-dir", rows_dir,
                "--end", "2026-12-21", "--out", out,
            ])
        finally:
            sys.stderr = old
        return code, err.getvalue()


class EndToEndTests(PathCase):
    def _arm(self, when="2026-12-14T00:07:00Z"):
        data = tempfile.mkdtemp()
        client = Listing()
        result, client = self._freeze(data, when, client=client)
        public = self._public(data)
        history = os.path.join(public, "history.jsonl")
        universe = os.path.join(public, "universe.json")
        self.assertEqual(result["decision"], "FREEZE")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["members"], 30)
        self.assertGreaterEqual(len(client.rows), 35)
        self.assertFalse(any(str(path).endswith("/stats") for path, _params in client.calls))
        self.assertGreater(len(client.calls), 0)
        line = _read_jsonl(history)[0]
        self.assertEqual(line["frozen_at"], "2026-12-14T00:00:00Z")
        self.assertEqual(line["status"], "ok")
        receipt = _read_jsonl(os.path.join(public, "freeze-receipts.jsonl"))[0]
        self.assertEqual(receipt["lateness_s"], 420)
        self.assertEqual(receipt["nominal"], "2026-12-14T00:00:00Z")
        self.assertEqual(receipt["job_started_at"], when)
        self.assertEqual(receipt["decision"], "FREEZE")
        assert_public(line)
        assert_public(receipt)
        return data, public, history, universe, client

    def _measure(self, public, universe, days, counts_for):
        payload_root = tempfile.mkdtemp()
        state = os.path.join(public, "state.json")
        slugs, _doc = self._slugs(universe)
        prior = None
        written = []
        for day in days:
            path = self._run_day(
                day, universe, public, payload_root, state, counts_for(day, slugs), prior
            )
            prior = path
            written.append(path)
        with open(state, encoding="utf-8") as fh:
            saved = json.load(fh)
        for slug in slugs:
            self.assertEqual(saved[slug]["measurement"], "MEASURABLE", slug)
        self.assertFalse(os.path.exists(os.path.join(public, "payload.json")))
        for dirpath, _dirs, files in os.walk(public):
            for name in files:
                self.assertFalse(name.startswith("payload"), name)
                with open(os.path.join(dirpath, name), encoding="utf-8") as fh:
                    self.assertNotIn("author_key", fh.read())
        return slugs, written, payload_root

    def test_t1_useful_from_a_stamped_week(self):
        data, public, history, universe, _client = self._arm()
        days = [(date(2026, 12, 14) + timedelta(days=offset)).isoformat() for offset in range(8)]

        def counts_for(_day, slugs):
            return {slug: 5 for slug in slugs}

        slugs, _written, payload_root = self._measure(public, universe, days, counts_for)
        self.assertTrue(any(name.startswith("payload_") for name in os.listdir(payload_root)))
        out = os.path.join(data, "gate", "gate.json")
        before = _stamp(history)
        code, _err = self._gate(history, os.path.join(public, "rows"), out)
        self.assertEqual(_stamp(history), before)
        self.assertEqual(code, 0)
        doc = json.load(open(out, encoding="utf-8"))
        self.assertEqual(doc["verdict"], "USEFUL")
        self.assertGreaterEqual(doc["qualifying_collections"], 8)
        self.assertFalse(doc["fails_closed"])
        self.assertEqual(doc["reading"], "measured: USEFUL")
        self.assertEqual(doc["inputs"]["history_lines"], 1)
        self.assertEqual(doc["inputs"]["first_row_date"], MONDAY)
        self.assertEqual(doc["inputs"]["last_row_date"], "2026-12-21")
        assert_public(doc)
        first = _read_jsonl(os.path.join(public, "rows", "rows_%s.jsonl" % MONDAY))
        row = next(item for item in first if item["slug"] == slugs[0])
        self.assertEqual(row["status"], "MEASURABLE")
        self.assertEqual(row["on_topic_posts"], 5)
        self.assertEqual(row["universe_version"], "B1")
        self.assertEqual(row["names_version"], "v4")
        self.assertEqual(row["query_version"], "v2")

    def test_seven_dates_are_useful(self):
        data, public, history, universe, _client = self._arm()
        days = [(date(2026, 12, 14) + timedelta(days=offset)).isoformat() for offset in range(7)]

        def counts_for(_day, slugs):
            return {slug: 5 for slug in slugs}

        self._measure(public, universe, days, counts_for)
        out = os.path.join(data, "gate", "gate.json")
        code, err = self._gate(history, os.path.join(public, "rows"), out)
        self.assertEqual(code, 0, err)
        doc = json.load(open(out, encoding="utf-8"))
        self.assertEqual(doc["verdict"], "USEFUL")
        self.assertGreaterEqual(doc["qualifying_collections"], 8)
        self.assertFalse(doc["fails_closed"])
        self.assertEqual(doc["inputs"]["first_row_date"], MONDAY)
        self.assertEqual(doc["inputs"]["last_row_date"], "2026-12-20")
        self.assertTrue(doc["rows_by_collection"])
        self.assertTrue(all(count == 7 for count in doc["rows_by_collection"].values()))

    def test_t2_thin_when_one_median_misses(self):
        data, public, history, universe, _client = self._arm()
        days = [(date(2026, 12, 14) + timedelta(days=offset)).isoformat() for offset in range(8)]

        def counts_for(day, slugs):
            low = slugs[-1]
            if day == MONDAY:
                return {slug: 5 for slug in slugs}
            return {slug: (4 if slug == low else 5) for slug in slugs}

        slugs, _written, _payload = self._measure(public, universe, days, counts_for)
        out = os.path.join(data, "gate", "gate.json")
        code, _err = self._gate(history, os.path.join(public, "rows"), out)
        self.assertEqual(code, 0)
        doc = json.load(open(out, encoding="utf-8"))
        self.assertEqual(doc["verdict"], "THIN")
        self.assertFalse(doc["fails_closed"])
        self.assertEqual(doc["reading"], "measured: THIN")
        self.assertLess(doc["median_by_collection"][slugs[-1]], 5)
        self.assertNotIn(slugs[-1], doc["clearing"])
        self.assertLess(len(doc["clearing"]), 8)

    def test_t2_thin_when_only_five_dates_exist(self):
        data, public, history, universe, _client = self._arm()
        side = os.path.join(tempfile.mkdtemp(), "side")
        os.makedirs(side)
        slugs, _doc = self._slugs(universe)
        payload_root = tempfile.mkdtemp()
        state = os.path.join(side, "state.json")
        self._run_day(MONDAY, universe, side, payload_root, state, {slug: 5 for slug in slugs})
        later = [(date(2026, 12, 17) + timedelta(days=offset)).isoformat() for offset in range(5)]
        prior = None
        gate_state = os.path.join(public, "state.json")
        os.replace(state, gate_state)
        for day in later:
            prior = self._run_day(
                day, universe, public, payload_root, gate_state,
                {slug: 5 for slug in slugs}, prior,
            )
        names = sorted(os.listdir(os.path.join(public, "rows")))
        self.assertEqual(names, ["rows_%s.jsonl" % day for day in later])
        out = os.path.join(data, "gate", "gate.json")
        code, _err = self._gate(history, os.path.join(public, "rows"), out)
        self.assertEqual(code, 0)
        doc = json.load(open(out, encoding="utf-8"))
        self.assertEqual(doc["verdict"], "THIN")
        self.assertFalse(doc["fails_closed"])
        self.assertIn("measured", doc["reading"])
        self.assertEqual(doc["inputs"]["first_row_date"], "2026-12-17")
        self.assertEqual(doc["inputs"]["last_row_date"], "2026-12-21")


class GateInputTests(PathCase):
    def _dirs(self):
        root = tempfile.mkdtemp()
        hist = os.path.join(root, "hist")
        rows = os.path.join(root, "rows")
        out = os.path.join(root, "gate", "gate.json")
        os.makedirs(hist)
        os.makedirs(rows)
        return root, os.path.join(hist, "history.jsonl"), rows, out

    def test_t3_missing_or_unstamped_fails_closed(self):
        _root, history, rows, out = self._dirs()
        code, _err = self._gate(history, rows, out)
        self.assertEqual(code, 3)
        self.assertFalse(os.path.exists(history))
        doc = json.load(open(out, encoding="utf-8"))
        self.assertEqual(doc["verdict"], FAILS_CLOSED_READING)
        self.assertIn("THIN, fails closed: B1/v4/v2 rows and stamped weekly B1 list not found (UNKNOWN).", doc["verdict"])
        self.assertTrue(doc["fails_closed"])
        self.assertTrue(doc["reading"].endswith("Not a measured shortfall."))

        open(history, "w", encoding="utf-8").close()
        before = _bytes(history)
        code, _err = self._gate(history, rows, out)
        self.assertEqual(code, 3)
        self.assertEqual(_bytes(history), before)
        self.assertTrue(json.load(open(out, encoding="utf-8"))["fails_closed"])

        option_a = {
            "universe_version": "A",
            "names_version": "v1",
            "query_version": "v1",
            "members": [{"slug": "b01", "universe_version": "A", "names_version": "v1", "query_version": "v1"}],
            "frozen_at": MONDAY + "T00:00:00Z",
        }
        _jsonl(history, [option_a])
        code, _err = self._gate(history, rows, out)
        self.assertEqual(code, 3)
        self.assertTrue(json.load(open(out, encoding="utf-8"))["fails_closed"])

        bare = dict(ARM)
        bare.update(members=["b01", "b02"], frozen_at=MONDAY + "T00:00:00Z", status="ok")
        _jsonl(history, [bare])
        code, _err = self._gate(history, rows, out)
        self.assertEqual(code, 3)

        _jsonl(history, [["b01", "b02"]])
        code, _err = self._gate(history, rows, out)
        self.assertEqual(code, 3)
        self.assertEqual(json.load(open(out, encoding="utf-8"))["verdict"], FAILS_CLOSED_READING)

    def _row(self, slug, posts, day=MONDAY):
        row = dict(ARM)
        row.update(slug=slug, status="MEASURABLE", on_topic_posts=posts, date=day)
        return row

    def test_t10_malformed_inputs_have_no_verdict(self):
        _root, history, rows, out = self._dirs()
        row_path = os.path.join(rows, "rows_2026-12-14.jsonl")
        _jsonl(history, [_snapshot([_member("b01")])])
        _jsonl(row_path, [self._row("b01", 5)])
        hist_before = _stamp(history)

        floated = self._row("b01", 5)
        floated["on_topic_posts"] = 5.0
        _jsonl(row_path, [floated])
        code, err = self._gate(history, rows, out)
        self.assertEqual(code, 2)
        self.assertIn("ValueError", err)
        self.assertIn("count", err)
        self.assertNotIn("verdict", err)
        self.assertFalse(os.path.exists(out))
        self.assertEqual(_stamp(history), hist_before)

        _jsonl(row_path, [self._row("b01", 5), self._row("b01", 6)])
        code, err = self._gate(history, rows, out)
        self.assertEqual(code, 2)
        self.assertIn("duplicate count", err)
        self.assertFalse(os.path.exists(out))

        same = self._row("b01", 5)
        _jsonl(row_path, [same, dict(same)])
        code, err = self._gate(history, rows, out)
        self.assertEqual(code, 0, err)
        doc = json.load(open(out, encoding="utf-8"))
        self.assertEqual(doc["daily_rows"], 1)
        self.assertEqual(doc["verdict"], "THIN")
        self.assertFalse(doc["fails_closed"])
        os.remove(out)
        rows_before = _stamp(row_path)

        first = _snapshot([_member("b01")], frozen_at=MONDAY + "T00:00:00Z")
        second = _snapshot([_member("b01")], frozen_at=MONDAY + "T00:10:00Z")
        _jsonl(history, [first, second])
        code, err = self._gate(history, rows, out)
        self.assertEqual(code, 2)
        self.assertIn("universe freeze", err)
        self.assertFalse(os.path.exists(out))

        wide = _snapshot([_member("c%02d" % index, rank=index) for index in range(1, 32)])
        _jsonl(history, [wide])
        code, err = self._gate(history, rows, out)
        self.assertEqual(code, 2)
        self.assertIn("universe size", err)
        self.assertFalse(os.path.exists(out))
        self.assertEqual(_stamp(row_path), rows_before)

        inside = os.path.join(rows, "gate.json")
        code, err = self._gate(history, rows, inside)
        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(inside))
        self.assertEqual(_stamp(row_path), rows_before)

    def test_second_freeze_drops_only_that_day(self):
        _root, history, rows, out = self._dirs()
        week1 = _snapshot(
            [_member("keep", rank=1), _member("exit", rank=2), _member("short", rank=3)],
            frozen_at="2026-12-14T00:00:00Z",
        )
        week2 = _snapshot([_member("keep", rank=1)], frozen_at="2026-12-21T00:00:00Z")
        _jsonl(history, [week1, week2])
        written = []
        for offset in range(8):
            day = (date(2026, 12, 14) + timedelta(days=offset)).isoformat()
            written.append(self._row("exit", 5, day))
            written.append(self._row("keep", 5, day))
            if offset >= 1:
                written.append(self._row("short", 5, day))
        _jsonl(os.path.join(rows, "rows_week.jsonl"), written)
        code, err = self._gate(history, rows, out)
        self.assertEqual(code, 0, err)
        doc = json.load(open(out, encoding="utf-8"))
        self.assertEqual(doc["rows_by_collection"]["exit"], 7)
        self.assertEqual(doc["rows_by_collection"]["keep"], 8)
        self.assertEqual(doc["rows_by_collection"]["short"], 6)
        self.assertIn("exit", doc["qualifying"])
        self.assertNotIn("short", doc["qualifying"])
        self.assertFalse(doc["fails_closed"])
        self.assertEqual(doc["reading"], "measured: THIN")

    def test_unstamped_rows_are_ignored_by_the_cli(self):
        _root, history, rows, out = self._dirs()
        _jsonl(history, [_snapshot([_member("b01")])])
        stamped = self._row("b01", 5)
        plain = {"slug": "b01", "status": "MEASURABLE", "on_topic_posts": 9, "date": MONDAY}
        option_a = dict(plain)
        option_a.update(universe_version="A", names_version="v1", query_version="v1")
        _jsonl(os.path.join(rows, "rows_2026-12-14.jsonl"), [stamped, plain, option_a])
        code, err = self._gate(history, rows, out)
        self.assertEqual(code, 0, err)
        doc = json.load(open(out, encoding="utf-8"))
        self.assertEqual(doc["daily_rows"], 1)
        self.assertEqual(doc["verdict"], "THIN")
        self.assertFalse(doc["fails_closed"])
        self.assertEqual(doc["reading"], "measured: THIN")

    def test_empty_failed_week_is_not_a_measured_shortfall(self):
        _root, history, rows, out = self._dirs()
        failed = _snapshot([], frozen_at="2026-12-14T00:00:00Z", status="SNAPSHOT_FAILED")
        _jsonl(history, [failed])
        _jsonl(os.path.join(rows, "rows_2026-12-14.jsonl"), [self._row("b01", 5)])
        code, err = self._gate(history, rows, out)
        self.assertEqual(code, 3, err)
        doc = json.load(open(out, encoding="utf-8"))
        self.assertEqual(doc["reading"], MISSED_LIST_READING)
        self.assertTrue(doc["fails_closed"])

        carried = _snapshot([_member("b01")], frozen_at="2026-12-14T00:00:00Z", status="MISSED")
        _jsonl(history, [carried])
        code, err = self._gate(history, rows, out)
        self.assertEqual(code, 0, err)
        doc = json.load(open(out, encoding="utf-8"))
        self.assertEqual(doc["daily_rows"], 1)
        self.assertEqual(doc["reading"], "measured: THIN")
        self.assertFalse(doc["fails_closed"])


class FreezeJobTests(PathCase):
    def test_t4_late_start_is_missed_without_a_fetch(self):
        data = tempfile.mkdtemp()
        client = Listing()
        result, client = self._freeze(data, LATE, client=client)
        public = self._public(data)
        history = os.path.join(public, "history.jsonl")
        self.assertEqual(result["status"], "MISSED")
        self.assertEqual(client.calls, [])
        lines = _read_jsonl(history)
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["status"], "MISSED")
        self.assertEqual(lines[0]["members"], [])
        self.assertEqual(lines[0]["frozen_at"], LATE)
        universe = json.load(open(os.path.join(public, "universe.json"), encoding="utf-8"))
        self.assertEqual(universe["members"], [])
        before = _bytes(history)
        calls = len(client.calls)
        again, _client = self._freeze(data, "2026-12-14T00:50:00Z", client=client)
        self.assertEqual(again["decision"], "NOT_DUE")
        self.assertEqual(_bytes(history), before)
        self.assertEqual(len(client.calls), calls)
        rows = os.path.join(data, "rows")
        os.makedirs(rows)
        row = dict(ARM)
        row.update(slug="b01", status="MEASURABLE", on_topic_posts=5, date=MONDAY)
        _jsonl(os.path.join(rows, "rows_2026-12-14.jsonl"), [row])
        out = os.path.join(data, "gate", "gate.json")
        before_gate = _bytes(history)
        code, err = self._gate(history, rows, out)
        self.assertEqual(code, 3, err)
        self.assertEqual(_bytes(history), before_gate)
        doc = json.load(open(out, encoding="utf-8"))
        self.assertEqual(doc["verdict"], MISSED_LIST_READING)
        self.assertEqual(
            doc["reading"],
            "THIN, fails closed: weekly B1 freeze MISSED/failed, list not found (UNKNOWN). Not a measured shortfall.",
        )
        self.assertTrue(doc["fails_closed"])
        self.assertNotIn("universe stamps", err)
        self.assertNotIn("measured:", doc["reading"])

    def test_t5_one_record_per_week_and_a_failed_primary_is_final(self):
        data = tempfile.mkdtemp()
        client = Listing()
        first, client = self._freeze(data, "2026-12-14T00:07:00Z", client=client)
        self.assertEqual(first["status"], "ok")
        public = self._public(data)
        history = os.path.join(public, "history.jsonl")
        before = _bytes(history)
        calls = len(client.calls)
        second, client = self._freeze(data, "2026-12-14T00:09:00Z", client=client)
        self.assertEqual(second["decision"], "NOT_DUE")
        self.assertEqual(_bytes(history), before)
        self.assertEqual(len(client.calls), calls)
        tuesday = _bytes(history)
        receipts = _bytes(os.path.join(public, "freeze-receipts.jsonl"))
        skipped, _same = self._freeze(data, "2026-12-15T00:00:00Z", client=client)
        self.assertEqual(skipped["decision"], "NOT_MONDAY")
        self.assertEqual(_bytes(history), tuesday)
        self.assertEqual(_bytes(os.path.join(public, "freeze-receipts.jsonl")), receipts)
        self.assertFalse(skipped["wrote"])

        data = tempfile.mkdtemp()
        good = Listing()
        self._freeze(data, "2026-12-14T00:07:00Z", client=good)
        carried = [item["slug"] for item in _read_jsonl(os.path.join(self._public(data), "history.jsonl"))[0]["members"]]
        failed = Listing(fail="auth")
        result, failed = self._freeze(data, WEEK2, client=failed)
        self.assertEqual(result["status"], "SNAPSHOT_FAILED")
        self.assertEqual(result["wrote"], True)
        lines = _read_jsonl(os.path.join(self._public(data), "history.jsonl"))
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[1]["status"], "SNAPSHOT_FAILED")
        self.assertEqual([item["slug"] for item in lines[1]["members"]], carried)
        self.assertEqual(len(failed.calls), 1)
        locked = _bytes(os.path.join(self._public(data), "history.jsonl"))
        retry = Listing(fail="auth")
        again, retry = self._freeze(data, "2026-12-21T00:10:00Z", client=retry)
        self.assertEqual(again["decision"], "NOT_DUE")
        self.assertEqual(retry.calls, [])
        self.assertEqual(_bytes(os.path.join(self._public(data), "history.jsonl")), locked)

    def test_t5_main_records_snapshot_failed_as_success(self):
        data = tempfile.mkdtemp()
        os.environ["XBUZZ_B_FREEZE_ENABLED"] = "true"
        os.environ["OPENSEA_API_KEY"] = "not-written"
        summary = os.path.join(data, "summary.txt")
        os.environ["GITHUB_STEP_SUMMARY"] = summary
        original = job.fetch_primary

        def failed(api_key, client=None, chains=None):
            self.assertEqual(api_key, "not-written")
            return {
                "ok": False, "key_health": "failed", "error": "auth",
                "collections": [], "bodies": [], "calls": 1,
            }

        job.fetch_primary = failed
        try:
            code = job.main([
                "--data-dir", data, "--dry-run",
                "--simulate-nominal", "2026-12-14T00:05:00Z", "--code-sha", "code-sha",
            ])
        finally:
            job.fetch_primary = original
        self.assertEqual(code, 0)
        text = open(summary, encoding="utf-8").read()
        self.assertIn("status=SNAPSHOT_FAILED", text)
        self.assertIn("decision=FREEZE", text)
        self.assertNotIn("not-written", text)
        self.assertFalse(os.path.exists(os.path.join(data, "nft-pilot")))

    def test_t6_flag_off_writes_nothing(self):
        data = os.path.join(tempfile.mkdtemp(), "missing")
        client = Listing()
        result, client = self._freeze(data, "2026-12-14T00:07:00Z", client=client, enabled=False)
        self.assertEqual(result["decision"], "DISABLED")
        self.assertEqual(client.calls, [])
        self.assertFalse(os.path.exists(data))
        os.environ["XBUZZ_B_FREEZE_ENABLED"] = "TRUE"
        present = tempfile.mkdtemp()
        code = job.main(["--data-dir", present, "--code-sha", "code-sha"])
        self.assertEqual(code, 0)
        self.assertFalse(os.path.exists(os.path.join(present, "nft-pilot")))

    def test_t6_workflow_is_dispatch_only(self):
        path = os.path.join(REPO, ".github", "workflows", "xbuzz-freeze.yml")
        text = open(path, encoding="utf-8").read()
        self.assertNotIn("schedule:", text)
        self.assertNotIn("pull_request:", text)
        self.assertNotIn("cron:", text)
        lines = text.splitlines()
        start = lines.index("on:")
        keys = []
        for line in lines[start + 1:]:
            if not line.strip():
                continue
            if not line.startswith(" "):
                break
            if line.startswith("  ") and not line.startswith("   ") and line.rstrip().endswith(":"):
                keys.append(line.strip()[:-1])
        self.assertEqual(keys, ["workflow_dispatch"])
        self.assertIn("simulate_nominal:", text)
        live, dry = text.split("- name: Dry run", 1)
        self.assertNotIn("--simulate-nominal", live)
        self.assertIn("--simulate-nominal", dry)
        self.assertIn("SIMULATE_NOMINAL", dry)
        self.assertIn("XBUZZ_B_FREEZE_ENABLED", text)
        self.assertIn("vars.XBUZZ_B_FREEZE_ENABLED", text)
        self.assertIn("publish_nft_data.sh", text)
        self.assertIn("timeout-minutes: 15", text)
        self.assertIn("cancel-in-progress: false", text)
        self.assertNotIn("upload-artifact", text)

    def test_t7_grace_edges(self):
        cases = (
            ("2026-12-14T00:00:00Z", "FREEZE", 0),
            ("2026-12-14T00:20:00Z", "FREEZE", job.GRACE_SECONDS),
            ("2026-12-14T00:20:01Z", "LATE", job.GRACE_SECONDS + 1),
            ("2026-12-14T23:59:00Z", "LATE", 23 * 3600 + 59 * 60),
            ("2026-12-13T23:59:00Z", "NOT_MONDAY", None),
            ("2026-12-15T00:00:00Z", "NOT_MONDAY", None),
        )
        self.assertEqual(job.GRACE_SECONDS, 1200)
        for stamp, decision, lateness in cases:
            got = job.classify_start(stamp)
            self.assertEqual(got["decision"], decision, stamp)
            if lateness is not None:
                self.assertEqual(got["lateness_s"], lateness, stamp)
            if decision == "FREEZE":
                self.assertEqual(job.universe.iso(got["nominal"]), "2026-12-14T00:00:00Z")

    def test_dry_run_needs_no_network_and_does_not_write(self):
        data = tempfile.mkdtemp()
        with open(os.path.join(data, "marker"), "w", encoding="utf-8") as fh:
            fh.write("keep")
        client = Listing()
        result, client = self._freeze(
            data, "2026-12-09T15:00:00Z", client=client, dry_run=True,
            simulate_nominal="2026-12-14T00:07:00Z",
        )
        self.assertEqual(result["decision"], "FREEZE")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["members"], 30)
        self.assertGreater(result["calls"], 0)
        self.assertFalse(result["wrote"])
        self.assertEqual(result["lateness_s"], 420)
        self.assertEqual(result["exclusion_reasons"].get("unverified"), 2)
        self.assertEqual(os.listdir(data), ["marker"])
        self.assertGreater(len(client.calls), 0)
        with self.assertRaises(ValueError):
            job.run_freeze(
                data, "2026-12-09T15:00:00Z", None, True,
                dry_run=False, simulate_nominal="2026-12-14T00:00:00Z", client=Listing(),
            )
        self.assertEqual(os.listdir(data), ["marker"])


class CommandTests(PathCase):
    def _universe(self, root):
        members = [
            _member("known", "MEASURABLE", 1),
            _member("fresh", "UNKNOWN", 2),
            _member("quiet", "UNKNOWN", 3, query=None),
        ]
        members[2]["safe_name"] = None
        path = os.path.join(root, "universe.json")
        _write(path, _snapshot(members))
        return path

    def test_t8_refuse_existing_writes_nothing(self):
        root = tempfile.mkdtemp()
        universe = self._universe(root)
        payload = os.path.join(root, "payload.json")
        _write(payload, {"known": {"pages": [{"posts": _posts("2026-12-15", 1), "status": 200, "full": False}]}})
        rows = os.path.join(root, "rows.jsonl")
        ledger = os.path.join(root, "ledger.json")
        state_out = os.path.join(root, "state.next.json")
        base = [
            "run", "--date", "2026-12-15", "--universe", universe, "--payload", payload,
            "--out", rows, "--ledger", ledger, "--state-out", state_out, "--refuse-existing",
        ]
        for path in (rows, ledger, state_out):
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("keep\n")
            before = _bytes(path)
            err = StringIO()
            old = sys.stderr
            sys.stderr = err
            try:
                code = main(base)
            finally:
                sys.stderr = old
            self.assertEqual(code, 2)
            self.assertIn("ValueError", err.getvalue())
            self.assertEqual(_bytes(path), before)
            os.remove(path)
        code = main([
            "run", "--date", "2026-12-15", "--universe", universe, "--payload", payload,
            "--out", rows, "--ledger", ledger, "--state-out", state_out,
        ])
        self.assertEqual(code, 0)
        self.assertIn("known", open(rows, encoding="utf-8").read())

    def test_shared_reads_passed_are_logged(self):
        root = tempfile.mkdtemp()
        universe = self._universe(root)
        payload = os.path.join(root, "payload.json")
        _write(payload, {"known": {"pages": [{"posts": _posts("2026-12-15", 1), "status": 200, "full": False}]}})
        rows = os.path.join(root, "rows.jsonl")
        ledger = os.path.join(root, "ledger.json")
        code = main([
            "run", "--date", "2026-12-15", "--universe", universe, "--payload", payload,
            "--out", rows, "--ledger", ledger, "--shared-reads", "12",
        ])
        self.assertEqual(code, 0)
        with open(ledger, encoding="utf-8") as fh:
            logged = json.load(fh)
        self.assertEqual(logged["shared_reads_today"], 12)
        self.assertEqual(logged["shared_skip_above"], 700)
        self.assertFalse(logged["skipped_shared_budget"])
        self.assertEqual(stamps.SHARED_LEDGER_SKIP_ABOVE, 700)

    def test_t9_plan_is_public_and_budget_is_capped(self):
        root = tempfile.mkdtemp()
        universe = self._universe(root)
        monday = os.path.join(root, "monday.json")
        code = main(["plan", "--date", MONDAY, "--universe", universe, "--out", monday])
        self.assertEqual(code, 0)
        doc = json.load(open(monday, encoding="utf-8"))
        assert_public(doc)
        self.assertEqual(_clean(json.dumps(doc)), [])
        kinds = {item["slug"]: item["kind"] for item in doc["tasks"]}
        self.assertEqual(kinds["known"], "first")
        self.assertEqual(kinds["fresh"], "recheck")
        self.assertNotIn("quiet", kinds)
        self.assertLess(
            [item["slug"] for item in doc["tasks"]].index("known"),
            [item["slug"] for item in doc["tasks"]].index("fresh"),
        )
        self.assertTrue(doc["monday"])
        self.assertEqual(doc["budget"], 40)
        self.assertEqual(doc["window_start"], "2026-12-13T00:00:00Z")
        self.assertEqual(doc["window_end"], "2026-12-14T00:00:00Z")
        self.assertEqual(doc["tasks"][0]["query"], "known nft")
        self.assertEqual(doc["universe_frozen_at"], MONDAY + "T00:00:00Z")
        tuesday = os.path.join(root, "tuesday.json")
        code = main(["plan", "--date", "2026-12-15", "--universe", universe, "--out", tuesday])
        self.assertEqual(code, 0)
        later = json.load(open(tuesday, encoding="utf-8"))
        self.assertEqual([item["slug"] for item in later["tasks"]], ["known"])
        self.assertEqual(later["tasks"][0]["kind"], "first")
        self.assertFalse(later["monday"])
        refused = os.path.join(root, "refused.json")
        err = StringIO()
        old = sys.stderr
        sys.stderr = err
        try:
            code = main(["plan", "--date", MONDAY, "--universe", universe, "--budget", "41", "--out", refused])
        finally:
            sys.stderr = old
        self.assertEqual(code, 2)
        self.assertIn("ValueError", err.getvalue())
        self.assertFalse(os.path.exists(refused))


class PinTests(PathCase):
    def test_t11_new_files_and_written_rows_stay_public(self):
        roots = [
            os.path.join(REPO, "nft", "loop", "xbuzz", "cli.py"),
            os.path.join(REPO, "nft", "loop", "xbuzz", "B_PATH.md"),
            os.path.join(REPO, "nft", "loop", "xbuzz_freeze_job.py"),
            os.path.join(REPO, ".github", "workflows", "xbuzz-freeze.yml"),
            os.path.join(REPO, "nft", "loop", "tests", "test_xbuzz_b_path.py"),
        ]
        for path in roots:
            text = open(path, encoding="utf-8").read()
            self.assertEqual(_clean(text), [], path)
        data, public, history, _universe, _client = EndToEndTests._arm(self)
        for dirpath, _dirs, files in os.walk(public):
            for name in files:
                path = os.path.join(dirpath, name)
                if name.endswith(".json"):
                    assert_public(json.load(open(path, encoding="utf-8")))
                elif name.endswith(".jsonl"):
                    for row in _read_jsonl(path):
                        assert_public(row)
        guard = os.path.join(REPO, "scripts", "privacy-guard.sh")
        env = os.environ.copy()
        env["PRIVACY_IDENTITY_HASHES"] = hashlib.sha256(b"not-a-person").hexdigest()
        env.pop("SIGHTLINE_PRIVATE_TOKEN", None)
        env.pop("PRIVACY_GUARD_PATTERNS", None)
        env.pop("PRIVACY_IDENTITY_KEY", None)
        rels = [
            "nft/loop/xbuzz/cli.py",
            "nft/loop/xbuzz/B_PATH.md",
            "nft/loop/xbuzz_freeze_job.py",
            ".github/workflows/xbuzz-freeze.yml",
            "nft/loop/tests/test_xbuzz_b_path.py",
            "scripts/privacy-hex-allow.txt",
        ]
        checked = subprocess.run(
            ["bash", guard, *rels], cwd=REPO, text=True, capture_output=True, env=env,
        )
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertIn("privacy-guard: OK", checked.stdout)
        digest = hashlib.sha256(b"xbuzz-list-body").hexdigest()
        sample = os.path.join(tempfile.mkdtemp(), "nft-pilot", "xbuzz-b", "history.jsonl")
        _jsonl(sample, [{"response_sha256": digest, "status": "ok"}])
        hex_py = os.path.join(REPO, "scripts", "privacy_hex.py")
        allowed = subprocess.run(
            [sys.executable, hex_py, sample], text=True, capture_output=True,
        )
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        leaked = os.path.join(os.path.dirname(sample), "universe.json")
        _write(leaked, {"note": digest})
        blocked = subprocess.run(
            [sys.executable, hex_py, leaked], text=True, capture_output=True,
        )
        self.assertNotEqual(blocked.returncode, 0)

    def test_t12_frozen_pins_and_empty_diff(self):
        self.assertEqual(run.GATE_MIN_ROWS, 7)
        self.assertEqual(run.GATE_MIN_COLLECTIONS, 8)
        self.assertEqual(run.GATE_MEDIAN_ON_TOPIC, 5)
        self.assertEqual(run.GATE_MAX_COLLECTIONS, 30)
        self.assertEqual(run.GATE_END, date(2026, 12, 21))
        self.assertEqual(run.FIRST_B1_FREEZE, date(2026, 11, 30))
        self.assertEqual(stamps.SIZE, 30)
        self.assertEqual(stamps.KEEP_RANK, 40)
        self.assertEqual(stamps.FORMER_DAYS, 14)
        self.assertEqual(stamps.MIN_SALES_7D, 25)
        self.assertEqual(stamps.MIN_UNIQUE_BUYERS_7D, 10)
        self.assertEqual(stamps.MIN_OWNER_RATIO, 0.05)
        self.assertEqual(stamps.MAX_WASH_SHARE, 0.50)
        self.assertEqual(stamps.PAGE_FULL, 20)
        self.assertEqual(stamps.AUTHOR_POST_CAP, 5)
        self.assertEqual(stamps.LABEL_POOL_MAX, 40)
        self.assertEqual(stamps.ON_TOPIC_MIN, 0.70)
        self.assertEqual(stamps.WILSON_MIN, 0.50)
        self.assertEqual(stamps.WILSON_Z, 1.959963984540054)
        self.assertEqual(stamps.DAILY_READ_CAP, 40)
        self.assertEqual(stamps.MIN_X_PACE_SECONDS, 3)
        self.assertEqual(stamps.SHARED_LEDGER_SKIP_ABOVE, 700)
        self.assertEqual(stamps.UNIVERSE_VERSION, "B1")
        self.assertEqual(stamps.NAMES_VERSION, "v4")
        self.assertEqual(stamps.QUERY_VERSION, "v2")
        self.assertEqual(stamps.ITEM_9, "NOT_ARMED")
        self.assertFalse(stamps.FEEDS_CALL)
        self.assertTrue(stamps.DESCRIPTIVE_ONLY)
        self.assertEqual(stamps.LEAD_LAG, "not_part_of_nh05")
        self.assertEqual(stamps.SCORE_NOTE, "not for inference")
        self.assertEqual(stamps.VERSION, "nh05-xbuzz-v1")
        pinned = [
            "nft/loop/xbuzz/run.py",
            "nft/loop/xbuzz/universe.py",
            "nft/loop/xbuzz/stamps.py",
            "nft/loop/xbuzz/names.py",
            "nft/loop/xbuzz/VERSION",
            "nft/loop/xbuzz/rwa_exclude.json",
        ]
        # A pull-request checkout is shallow and has no local main, so git diff
        # exits 128 until that ref exists. Fetch it, then diff those files only.
        have_main = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", "main"],
            cwd=REPO, capture_output=True,
        )
        if have_main.returncode != 0:
            fetched = subprocess.run(
                ["git", "fetch", "--depth", "1", "origin", "main:refs/heads/main"],
                cwd=REPO, text=True, capture_output=True,
            )
            self.assertEqual(fetched.returncode, 0, fetched.stderr)
        diff = subprocess.run(
            ["git", "diff", "main", "--", *pinned],
            cwd=REPO, text=True, capture_output=True,
        )
        self.assertEqual(diff.returncode, 0, diff.stderr)
        self.assertEqual(diff.stdout, "")
        # After merge, diff against main is empty even if a later edit lands on main.
        # These digests still name the frozen bytes.
        pins = {
            "nft/loop/xbuzz/run.py": "c8c9c38dea59b5c3610df5d3ab5524fb3d9ee069d43395514d2c2af5c6f7c6ed",
            "nft/loop/xbuzz/universe.py": "3fa4eddad1b5038702ed6a30730c245a8cdd6dd9f8687c4b55f199641b9e564e",
            "nft/loop/xbuzz/stamps.py": "b13501f9de24ab27b7fb19ee6000f6a85a6fed315c5579ae5366ef317d886e72",
            "nft/loop/xbuzz/names.py": "09ad1e956eb7d52a17dc1033f317ec3746a67033b1281cd06140bba51c0a2db9",
            "nft/loop/xbuzz/public.py": "757ac168a58fa24cb99f8851df9baa690b672eccfcaae8b17967d93c96817360",
            "nft/loop/xbuzz/VERSION": "d14e10b5e51aabdd38cda11292dad2bb5f57219052681ed8637d21d386a2cd09",
            "nft/loop/xbuzz/rwa_exclude.json": "e61087541bdd95a2c9a831cd37e232845c6590ccfb2ef35ce712db850b5dc29a",
        }
        for rel, digest in pins.items():
            got = hashlib.sha256(open(os.path.join(REPO, rel), "rb").read()).hexdigest()
            self.assertEqual(got, digest, rel)


def _address():
    return "0" + "x" + ("ab" * 20)


class FreezeFailureTests(PathCase):
    def test_refusal_names_kind_and_field_not_the_value(self):
        marker = _address()
        try:
            assert_public({"slug": marker})
        except PublicError as exc:
            self.assertEqual(exc.kind, "hex40")
            self.assertEqual(exc.field, "slug")
            self.assertNotIn(marker, str(exc))
            self.assertIn("hex", str(exc))
        else:
            self.fail("expected refusal")
        digest = "ab" * 32
        assert_public({"response_sha256": digest})

    def test_address_slug_and_name_are_not_stored(self):
        data = tempfile.mkdtemp()
        client = Listing(eligible=35)
        marker = _address()
        client.rows.append({
            "slug": "0" + "x" + ("cd" * 20),
            "collection": "0" + "x" + ("cd" * 20),
            "chain": "ethereum",
            "name": "Set low",
            "safelist_status": "verified",
            "is_disabled": False,
            "total_supply": 1000,
            "num_owners": 500,
            "volume_7d": 1,
            "sales_7d": 40,
            "unique_buyers_7d": 20,
            "top3_wallet_share": 0.1,
            "redeemable": False,
        })
        client.rows.append({
            "slug": "x-" + "@" + "bb",
            "collection": "x-" + "@" + "bb",
            "chain": "ethereum",
            "name": "Set other",
            "safelist_status": "verified",
            "is_disabled": False,
            "total_supply": 1000,
            "num_owners": 500,
            "volume_7d": 1,
            "sales_7d": 40,
            "unique_buyers_7d": 20,
            "top3_wallet_share": 0.1,
            "redeemable": False,
        })
        client.rows.append({
            "slug": marker,
            "collection": marker,
            "chain": "ethereum",
            "name": "Set marker",
            "safelist_status": "verified",
            "is_disabled": False,
            "total_supply": 1000,
            "num_owners": 500,
            "volume_7d": 9000,
            "sales_7d": 40,
            "unique_buyers_7d": 20,
            "top3_wallet_share": 0.1,
            "redeemable": False,
        })
        client.rows.append({
            "slug": "kept-name",
            "collection": "kept-name",
            "chain": "ethereum",
            "name": "Set " + marker,
            "safelist_status": "verified",
            "is_disabled": False,
            "total_supply": 1000,
            "num_owners": 500,
            "volume_7d": 8000,
            "sales_7d": 40,
            "unique_buyers_7d": 20,
            "top3_wallet_share": 0.1,
            "redeemable": False,
            "owner": "drop-this-key",
        })
        result, _client = self._freeze(data, "2026-12-14T00:07:00Z", client=client)
        self.assertEqual(result["status"], "ok")
        self.assertGreaterEqual(result["dropped_rows"], 1)
        self.assertGreaterEqual(result["redacted_fields"], 1)
        self.assertEqual(result["dropped_by_kind"]["hex40"], 2)
        self.assertEqual(result["dropped_by_kind"]["handle"], 1)
        self.assertEqual(result["dropped_in_top30"], 1)
        public = self._public(data)
        receipt = _read_jsonl(os.path.join(public, "freeze-receipts.jsonl"))[0]
        assert_public(receipt)
        listed = {item["kind"]: item["count"] for item in receipt["dropped_by_kind"]}
        self.assertEqual(listed["hex40"], 2)
        self.assertEqual(listed["handle"], 1)
        self.assertEqual(receipt["dropped_in_top30"], 1)
        self.assertIn("dropped_hex40=", job.format_summary(result))
        self.assertIn("dropped_in_top30=", job.format_summary(result))
        blob = open(os.path.join(public, "history.jsonl"), encoding="utf-8").read()
        self.assertNotIn(marker, blob)
        self.assertNotIn("drop-this-key", blob)
        line = _read_jsonl(os.path.join(public, "history.jsonl"))[0]
        assert_public(line)
        slugs = [item["slug"] for item in line["members"]]
        self.assertIn("kept-name", slugs)
        self.assertNotIn(marker, slugs)
        kept = next(item for item in line["members"] if item["slug"] == "kept-name")
        self.assertIsNone(kept.get("safe_name"))
        self.assertIsNone(kept.get("query"))

    def test_residual_privacy_error_writes_a_failed_receipt(self):
        data = tempfile.mkdtemp()
        original = __import__("xbuzz.universe", fromlist=["build_snapshot"])
        real = original.build_snapshot
        seen = {"n": 0}

        def wrapped(*args, **kwargs):
            seen["n"] += 1
            if seen["n"] == 1:
                raise PublicError(
                    "public output refused (hex)",
                    kind="hex40",
                    field="exclusions.0.slug <bad>",
                )
            return real(*args, **kwargs)

        def fake_fetch(api_key, client=None, chains=None):
            return {"ok": True, "key_health": "ok", "collections": [], "bodies": [], "calls": 4}

        original.build_snapshot = wrapped
        saved_fetch = job.fetch_primary
        job.fetch_primary = fake_fetch
        try:
            os.environ["XBUZZ_B_FREEZE_ENABLED"] = "true"
            err = StringIO()
            out = StringIO()
            old_err, old_out = sys.stderr, sys.stdout
            sys.stderr, sys.stdout = err, out
            try:
                code = job.main([
                    "--data-dir", data, "--dry-run",
                    "--simulate-nominal", "2026-12-14T00:07:00Z",
                    "--code-sha", "code-sha",
                ])
            finally:
                sys.stderr, sys.stdout = old_err, old_out
            text = err.getvalue() + out.getvalue()
            self.assertEqual(code, 2)
            self.assertIn("PRIVACY_REFUSAL kind=hex40 field=exclusions.0.slugbad", text)
            self.assertIn("decision=FREEZE", text)
            self.assertIn("members=0", text)
            self.assertIn("calls=4", text)
            self.assertFalse(os.path.exists(os.path.join(data, "nft-pilot")))

            seen["n"] = 0
            result, _client = self._freeze(data, "2026-12-14T00:07:00Z", client=Listing())
            self.assertEqual(result["reason_class"], "PRIVACY_REFUSAL")
            self.assertEqual(result["status"], "SNAPSHOT_FAILED")
            self.assertTrue(result["wrote"])
            history = os.path.join(self._public(data), "history.jsonl")
            line = _read_jsonl(history)[0]
            self.assertEqual(line["status"], "SNAPSHOT_FAILED")
            self.assertEqual(line["members"], [])
            receipt = _read_jsonl(os.path.join(self._public(data), "freeze-receipts.jsonl"))[0]
            self.assertEqual(receipt["reason_class"], "PRIVACY_REFUSAL")
            self.assertEqual(receipt["reason_kind"], "hex40")
            self.assertEqual(receipt["reason_field"], "exclusions.0.slugbad")
            assert_public(receipt)
            gate_out = os.path.join(data, "gate", "gate.json")
            rows = os.path.join(data, "rows")
            os.makedirs(rows)
            gate_code, gate_err = self._gate(history, rows, gate_out)
            self.assertEqual(gate_code, 3, gate_err)
            doc = json.load(open(gate_out, encoding="utf-8"))
            self.assertEqual(doc["reading"], MISSED_LIST_READING)
            self.assertTrue(doc["fails_closed"])
        finally:
            original.build_snapshot = real
            job.fetch_primary = saved_fetch

    def test_live_recorded_failure_exits_zero_and_blocks_a_refetch(self):
        data = tempfile.mkdtemp()
        original = __import__("xbuzz.universe", fromlist=["build_snapshot"])
        real_build = original.build_snapshot
        real_fetch = job.fetch_primary
        real_clock = job.datetime
        seen = {"n": 0}

        def wrapped(*args, **kwargs):
            seen["n"] += 1
            if seen["n"] == 1:
                raise PublicError("public output refused (hex)", kind="hex40", field="slug")
            return real_build(*args, **kwargs)

        def fake_fetch(api_key, client=None, chains=None):
            return {"ok": True, "key_health": "ok", "collections": [], "bodies": [], "calls": 2}

        class Clock(real_clock):
            @classmethod
            def now(cls, tz=None):
                return real_clock(2026, 12, 14, 0, 7, tzinfo=tz or job.timezone.utc)

        original.build_snapshot = wrapped
        job.fetch_primary = fake_fetch
        job.datetime = Clock
        try:
            os.environ["XBUZZ_B_FREEZE_ENABLED"] = "true"
            err = StringIO()
            out = StringIO()
            old_err, old_out = sys.stderr, sys.stdout
            sys.stderr, sys.stdout = err, out
            try:
                code = job.main(["--data-dir", data, "--code-sha", "code-sha"])
            finally:
                sys.stderr, sys.stdout = old_err, old_out
            self.assertEqual(code, 0)
            self.assertIn("::warning::", out.getvalue())
            self.assertIn("PRIVACY_REFUSAL kind=hex40 field=slug", out.getvalue() + err.getvalue())
            self.assertIn("decision=FREEZE", out.getvalue())
            history = os.path.join(self._public(data), "history.jsonl")
            self.assertEqual(_read_jsonl(history)[0]["status"], "SNAPSHOT_FAILED")
            client = Listing()
            again, client = self._freeze(data, "2026-12-14T00:10:00Z", client=client)
            self.assertEqual(again["decision"], "NOT_DUE")
            self.assertEqual(client.calls, [])
        finally:
            original.build_snapshot = real_build
            job.fetch_primary = real_fetch
            job.datetime = real_clock

    def test_later_failure_carries_the_previous_list(self):
        data = tempfile.mkdtemp()
        self._freeze(data, "2026-12-14T00:07:00Z", client=Listing(eligible=35))
        carried = [item["slug"] for item in _read_jsonl(os.path.join(self._public(data), "history.jsonl"))[0]["members"]]
        original = __import__("xbuzz.universe", fromlist=["build_snapshot"])
        real = original.build_snapshot
        seen = {"n": 0}

        def wrapped(*args, **kwargs):
            seen["n"] += 1
            if seen["n"] == 1:
                raise PublicError("public output refused (hex)", kind="hex40", field="slug")
            return real(*args, **kwargs)

        original.build_snapshot = wrapped
        try:
            result, _client = self._freeze(data, "2026-12-21T00:05:00Z", client=Listing())
        finally:
            original.build_snapshot = real
        self.assertEqual(result["status"], "SNAPSHOT_FAILED")
        lines = _read_jsonl(os.path.join(self._public(data), "history.jsonl"))
        self.assertEqual([item["slug"] for item in lines[-1]["members"]], carried)
        self.assertGreater(len(carried), 0)

    def test_json_decode_records_stage_without_the_body(self):
        data = tempfile.mkdtemp()
        snippet = "not-a-value"

        class Bad(Listing):
            def request(self, path, params):
                raise json.JSONDecodeError("bad", snippet, 0)

        err = StringIO()
        out = StringIO()
        old_err, old_out = sys.stderr, sys.stdout
        sys.stderr, sys.stdout = err, out
        try:
            os.environ["XBUZZ_B_FREEZE_ENABLED"] = "true"
            # main() uses the wall clock, which is not the freeze Monday. Drive run_freeze.
            result, client = self._freeze(data, "2026-12-14T00:07:00Z", client=Bad())
        finally:
            sys.stderr, sys.stdout = old_err, old_out
        self.assertEqual(result["reason_class"], "JSON_DECODE")
        self.assertEqual(result["stage"], "fetch")
        self.assertIsNone(result.get("http_status"))
        self.assertEqual(result["status"], "SNAPSHOT_FAILED")
        self.assertTrue(result["wrote"])
        line = job.diagnosis_line(result)
        self.assertEqual(line, "xbuzz-freeze: JSON_DECODE stage=fetch")
        self.assertNotIn("http_status", line)
        self.assertNotIn(snippet, line)
        self.assertNotIn(snippet, job.format_summary(result))
        receipt = _read_jsonl(os.path.join(self._public(data), "freeze-receipts.jsonl"))[0]
        self.assertEqual(receipt["reason_class"], "JSON_DECODE")
        self.assertNotIn("http_status", receipt)
        self.assertNotIn(snippet, json.dumps(receipt))


if __name__ == "__main__":
    unittest.main()
