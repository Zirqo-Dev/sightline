"""Coverage counts on synthetic series. No book ledger and no network."""

import json
import re
import subprocess
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from tools.collector_audit import audit_series, clean_day, commit_counts, lst_status, main
from tools.replay.load import ReplayRefused

ROOT = Path(__file__).resolve().parents[2]
MINT_A = "SYNTHMINT00000000000000000000000001"
MINT_B = "SYNTHMINT00000000000000000000000002"
T0 = 1_700_000_000


def _line(row: dict) -> str:
    return json.dumps(row)


class Coverage(unittest.TestCase):
    def _dir(self) -> Path:
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def test_refuses_books_and_lst_paths_before_open(self):
        root = self._dir()
        for name in ("positions.json", "paper.json", "trades.csv", "captures.jsonl", "fills.csv", "ledger.csv"):
            missing = root / "absent" / name
            with self.assertRaises(ReplayRefused) as caught:
                audit_series(missing)
            self.assertIn(name, str(caught.exception))
        nested = root / "lst-count-data"
        nested.mkdir()
        banned = nested / "manifest-x.jsonl"
        banned.write_text(_line({"onset": 12.5, "d_bps": 77.7, "mint": MINT_A}) + "\n", encoding="utf-8")
        with self.assertRaises(ReplayRefused) as caught:
            audit_series(banned)
        text = str(caught.exception)
        self.assertNotIn("12.5", text)
        self.assertNotIn("77.7", text)
        other = nested / "captures.jsonl"
        other.write_text(_line({"onset": 12.5, "d_bps": 77.7}) + "\n", encoding="utf-8")
        with self.assertRaises(ReplayRefused) as caught:
            lst_status(other)
        self.assertNotIn("12.5", str(caught.exception))
        self.assertNotIn("77.7", str(caught.exception))

    def test_locked_field_values_stay_out_of_the_error(self):
        root = self._dir()
        locked = root / "pool-snaps-locked.jsonl"
        locked.write_text(
            _line({"mint": MINT_A, "t_s": T0, "sol": 1, "token": 1, "onset": 12.5, "d_bps": 77.7}) + "\n",
            encoding="utf-8",
        )
        with self.assertRaises(ReplayRefused) as caught:
            audit_series(locked)
        text = str(caught.exception)
        self.assertNotIn("12.5", text)
        self.assertNotIn("77.7", text)
        status = root / "status.json"
        status.write_text(json.dumps({
            "captured": 1, "elapsed": 1, "window": 1, "onset": 12.5, "d_bps": 77.7,
        }), encoding="utf-8")
        with self.assertRaises(ReplayRefused) as caught:
            lst_status(status)
        text = str(caught.exception)
        self.assertNotIn("12.5", text)
        self.assertNotIn("77.7", text)

    def test_death_and_label_rows_are_not_a_tally(self):
        root = self._dir()
        (root / "manifest-synth.jsonl").write_text("\n".join([
            _line({"type": "scan", "t_s": T0}),
            _line({"type": "label", "mint": MINT_A, "dead": True, "price_drop": 0.8}),
            _line({"type": "obs", "mint": MINT_A, "t_s": T0, "sol": 5, "token": 5}),
            _line({"type": "candidate", "mint": MINT_A, "t_s": T0, "pool_lookup": "not_attempted"}),
        ]) + "\n", encoding="utf-8")
        (root / "death-synth.jsonl").write_text(
            _line({"type": "death", "mint": MINT_B, "sol": 888888, "token": 1}) + "\n",
            encoding="utf-8",
        )
        (root / "positions.json").write_text(
            json.dumps({"onset": 12.5, "cash": 4.25, "pnl": 98765.4321}),
            encoding="utf-8",
        )
        report = audit_series(root)
        self.assertEqual(report["candidate_rows"], 1)
        self.assertEqual(report["not_attempted_rows"], 1)
        self.assertEqual(report["scan_headers"], 1)
        self.assertEqual(report["skipped_rows"], 2)
        self.assertEqual(report["skipped_death_files"], 1)
        self.assertEqual(report["snap_rows"], 0)
        blob = json.dumps(report)
        self.assertNotIn("death_rate", blob)
        self.assertNotIn("label", blob)
        self.assertNotIn("888888", blob)
        self.assertNotIn("12.5", blob)
        self.assertNotIn("4.25", blob)
        self.assertNotIn("98765.4321", blob)

    def test_series_counts_span_and_shares(self):
        root = self._dir()
        (root / "manifest-synth.jsonl").write_text("\n".join([
            _line({"type": "scan", "t_s": T0, "candidates_seen": 3}),
            _line({"type": "candidate", "mint": MINT_A, "t_s": T0, "pool_lookup": "not_attempted"}),
            _line({"type": "candidate", "mint": MINT_B, "t_s": T0, "pool_lookup": "not_attempted"}),
            _line({
                "type": "candidate", "mint": "SYNTH-PRICED", "t_s": T0, "pool_lookup": "ok",
                "inputs": {"sol": 10, "token": 100},
            }),
            _line({"type": "skip", "mint": MINT_A, "reason": "budget"}),
        ]) + "\n", encoding="utf-8")
        (root / "pool-snaps-synth.jsonl").write_text("\n".join([
            _line({"mint": MINT_A, "t_s": T0, "sol": 10, "token": 100}),
            _line({"mint": MINT_A, "t_s": T0 + 7200, "sol": 11, "token": 90}),
            _line({"mint": MINT_B, "t_s": T0, "sol": 8, "token": 80}),
            _line({"mint": MINT_B, "t_s": T0 + 3600, "sol": None, "token": None}),
            _line({"type": "obs", "mint": MINT_B, "t_s": T0 + 10, "sol": 999, "token": 1}),
        ]) + "\n", encoding="utf-8")
        report = audit_series(root)
        self.assertEqual(report["candidate_rows"], 3)
        self.assertEqual(report["not_attempted_rows"], 2)
        self.assertAlmostEqual(report["not_attempted_share"], 2 / 3)
        self.assertEqual(report["candidate_rows_without_reserves"], 2)
        self.assertEqual(report["snap_rows"], 4)
        self.assertEqual(report["null_reserve_rows"], 1)
        self.assertAlmostEqual(report["null_reserve_share"], 0.25)
        self.assertEqual(report["priced_snap_rows"], 3)
        self.assertEqual(report["obs_span"]["mints"], 2)
        self.assertAlmostEqual(report["obs_span"]["median_h"], 1.5)
        self.assertAlmostEqual(report["obs_span"]["p90_h"], 1.9)
        self.assertEqual(report["priced_share"]["snap_rows"], 4)
        self.assertEqual(report["priced_share"]["priced_rows"], 3)
        self.assertAlmostEqual(report["priced_share"]["share"], 0.75)
        self.assertNotIn("slot_coverage", report)
        self.assertEqual(report["skipped_rows"], 2)
        self.assertNotIn("death_rate", report)

    def test_lst_elapsed_is_separate_from_the_full_window(self):
        root = self._dir()
        status = root / "lst-count-data" / "status.json"
        status.parent.mkdir()
        status.write_text(json.dumps({
            "captured": 207,
            "elapsed": 210,
            "window": 336,
            "symbols": ["SYNTHLST"],
            "t0": "2026-11-14T21:00:00Z",
            "window_end": "2026-11-28T21:00:00Z",
        }), encoding="utf-8")
        report = lst_status(status)
        self.assertEqual(report["status"], "ok")
        self.assertEqual(report["elapsed_coverage"], "207/210")
        self.assertEqual(report["window_coverage"], "207/336")
        self.assertAlmostEqual(report["elapsed_share"], 207 / 210)
        self.assertAlmostEqual(report["window_share"], 207 / 336)
        blob = json.dumps(report)
        self.assertNotIn("SYNTHLST", blob)
        self.assertNotIn("onset", blob)
        health = root / "status.json"
        health.write_text(json.dumps({
            "captured": 207,
            "slot": 210,
            "expected_slots": 336,
            "coverage": "0.616071428571",
            "symbols": ["SYNTHLST"],
        }), encoding="utf-8")
        shaped = lst_status(health)
        self.assertEqual(shaped["elapsed_coverage"], "207/210")
        self.assertEqual(shaped["window_coverage"], "207/336")
        self.assertNotIn("SYNTHLST", json.dumps(shaped))

    def test_missing_status_does_not_search_siblings(self):
        root = self._dir()
        nested = root / "lst-count-data"
        nested.mkdir()
        (nested / "captures.jsonl").write_text(_line({"onset": 12.5, "d_bps": 77.7}) + "\n", encoding="utf-8")
        (nested / "other.json").write_text(json.dumps({
            "captured": 9, "elapsed": 9, "window": 9,
        }), encoding="utf-8")
        report = lst_status(nested / "status.json")
        self.assertEqual(report, {"status": "MISSING"})
        self.assertNotIn("12.5", json.dumps(report))

    def test_sources_have_no_network_and_no_override(self):
        text = (ROOT / "tools" / "collector_audit.py").read_text(encoding="utf-8")
        banned = re.compile(r"(?m)^\s*(import|from)\s+(urllib|requests|socket|http\.client)\b|urlopen\(")
        self.assertIsNone(banned.search(text))
        self.assertNotIn("os.environ", text)
        self.assertNotIn("getenv", text)
        self.assertNotIn("--allow", text)
        self.assertNotIn("--clock", text)
        self.assertNotIn("--now", text)
        root = self._dir()
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit):
                main(["--series", str(root), "--allow-books"])
            code = main(["--lst-status", str(root / "status.json")])
        self.assertEqual(code, 0)

    def test_series_flag_accepts_a_string_path(self):
        root = self._dir()
        (root / "manifest-synth.jsonl").write_text(
            _line({"type": "candidate", "mint": MINT_A, "t_s": T0, "pool_lookup": "not_attempted"}) + "\n",
            encoding="utf-8",
        )
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--series", str(root)])
        self.assertEqual(code, 0, err.getvalue())
        body = json.loads(out.getvalue())
        self.assertEqual(body["series"]["candidate_rows"], 1)
        self.assertEqual(body["series"]["not_attempted_rows"], 1)
        self.assertEqual(body["series"]["priced_share"]["snap_rows"], 0)
        self.assertNotIn("slot_coverage", body["series"])
        direct = audit_series(str(root))
        self.assertEqual(direct["candidate_rows"], 1)


class GroupBCounts(unittest.TestCase):
    def _dir(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def test_mint_window_counts_and_hides_ids(self):
        root = self._dir()
        later = T0 + 3600
        (root / "manifest-synth.jsonl").write_text("\n".join([
            _line({"type": "scan", "t_s": T0, "scan_id": "s"}),
            _line({"type": "candidate", "mint": MINT_A, "t_s": T0, "pool_lookup": "not_attempted"}),
            _line({"type": "candidate", "mint": MINT_B, "t_s": T0, "pool_lookup": "ok", "inputs": {"sol": 1, "token": 1}}),
            _line({"type": "candidate", "mint": MINT_B, "t_s": later, "pool_lookup": "ok"}),
        ]) + "\n", encoding="utf-8")
        (root / "pool-snaps-synth.jsonl").write_text("\n".join([
            _line({"mint": MINT_B, "t_s": later, "sol": 4, "token": 8}),
            _line({"mint": MINT_A, "t_s": T0 + 48 * 3600, "sol": 9, "token": 9}),
        ]) + "\n", encoding="utf-8")
        (root / "long-follow-synth.jsonl").write_text(
            _line({
                "type": "b3", "mint": MINT_A, "t_s": T0 + 1800,
                "sol": None, "token": None, "error": "no_liquidity",
                "fallback_price_native": 0.5, "fallback_src": "dexscreener",
            }) + "\n",
            encoding="utf-8",
        )
        (root / "universe-snaps-synth.jsonl").write_text(
            _line({"type": "b2", "mint": MINT_A, "fetched_at_s": T0 + 10, "fallback_price_usd": 1.25}) + "\n",
            encoding="utf-8",
        )
        (root / "ext-run-synth.jsonl").write_text("\n".join([
            _line({
                "type": "ext_run", "b2_read": 1, "b3_read": 2, "b3_shape_fail": 1,
                "b4_fallback_present": 3, "b4_fallback_absent": 1, "stopped": "size",
                "flag_parse": "rejected", "no_v2_header": True,
            }),
            _line({"type": "ext_run", "b4_fallback_present": 1, "b3_shape_fail": 0}),
        ]) + "\n", encoding="utf-8")
        (root / "ext-follow-state.json").write_text(
            json.dumps({"mint": MINT_A, "secret_marker": "DO-NOT-COUNT"}),
            encoding="utf-8",
        )
        report = audit_series(root)
        self.assertEqual(report["universe_rows"], 1)
        self.assertEqual(report["long_follow_rows"], 1)
        window = report["mint_24h"]
        self.assertEqual(window["mints"], 2)
        self.assertEqual(window["no_reserve_24h"], 1)
        self.assertEqual(window["with_fallback_24h"], 1)
        self.assertEqual(window["no_price_24h"], 0)
        self.assertEqual(window["never_looked_up_24h"], 1)
        self.assertEqual(window["never_looked_up_60m"], 1)
        ext = report["ext_passes"]
        self.assertEqual(ext["rows"], 2)
        self.assertEqual(ext["b2_read"], 1)
        self.assertEqual(ext["b3_read"], 2)
        self.assertEqual(ext["b3_shape_fail"], 1)
        self.assertEqual(ext["b4_fallback_present"], 4)
        self.assertEqual(ext["b4_fallback_absent"], 1)
        self.assertEqual(ext["stopped"], 1)
        self.assertEqual(ext["flag_rejected"], 1)
        self.assertEqual(ext["no_v2_header"], 1)
        blob = json.dumps(report)
        self.assertNotIn(MINT_A, blob)
        self.assertNotIn(MINT_B, blob)
        self.assertNotIn("DO-NOT-COUNT", blob)
        self.assertNotIn("fallback_src", blob)


class CleanDay(unittest.TestCase):
    def _dir(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def _stamp(self, day, hour=12):
        from datetime import datetime, timezone
        moment = datetime.strptime(day + f"{hour:02d}", "%Y%m%d%H").replace(tzinfo=timezone.utc)
        return int(moment.timestamp())

    def _prior(self, day):
        from datetime import datetime, timedelta
        start = datetime.strptime(day, "%Y%m%d")
        return [(start - timedelta(days=i)).strftime("%Y%m%d") for i in range(1, 8)]

    def _calls(self, extra, n):
        values = list(extra) if extra else [0]
        if len(values) >= n:
            return values[:n]
        if len(values) == 1:
            return values * n
        return values + [values[-1]] * (n - len(values))

    def _write_series(self, root, day, *, follow_stop=None, skipped=1, extra=(4,), hook=0, rejected=0, stopped=None, header=True, n_headers=None, n_ext=None, ext_ids=None, no_v2_header=False):
        n = n_headers if n_headers is not None else (len(tuple(extra)) if header else 0)
        calls = self._calls(extra, n) if n else []
        ids = [f"run{day}{i:02d}" for i in range(n)]
        rows = []
        for i in range(n):
            rows.append({
                "type": "scan",
                "t_s": self._stamp(day),
                "scan_id": ids[i],
                "follow_stop": follow_stop,
                "follow_skipped_budget": skipped,
                "extra_calls": calls[i],
            })
        if rows:
            (root / f"manifest-{day}.jsonl").write_text(
                "\n".join(_line(row) for row in rows) + "\n",
                encoding="utf-8",
            )
        ext_n = n if n_ext is None else n_ext
        if ext_ids is None:
            chosen = list(ids[:ext_n])
            if ext_n > n:
                chosen.extend(f"run{day}x{i:02d}" for i in range(ext_n - n))
        else:
            chosen = list(ext_ids)
            ext_n = len(chosen)
        lines = []
        for i in range(ext_n):
            lines.append({
                "type": "ext_run",
                "t_s": self._stamp(day),
                "scan_id": chosen[i],
                "b2_read": 2,
                "b3_read": 8,
                "cap_left": 0,
                "v2_bytes": 100,
                "flag_parse": "rejected" if rejected else None,
                "no_v2_header": True if no_v2_header else False,
                "stopped": stopped,
                "outcome": "hook_error" if hook else None,
                "error_class": "RuntimeError" if hook else None,
            })
        if lines:
            (root / f"ext-run-{day}.jsonl").write_text(
                "\n".join(_line(row) for row in lines) + "\n",
                encoding="utf-8",
            )

    def _commits(self, day, v2=9, scan=10):
        out = {one: {"v2": v2, "scan": scan} for one in self._prior(day)}
        out[day] = {"v2": v2, "scan": scan}
        return out

    def test_day_totals_hide_ids(self):
        root = self._dir()
        day = "20261210"
        digest = __import__("hashlib").sha256(b"spd-144-f2-fixture").hexdigest()
        (root / f"ext-run-{day}.jsonl").write_text("\n".join([
            _line({
                "type": "ext_run", "t_s": self._stamp(day, 1),
                "b2_read": 2, "b3_read": 4, "cap_left": 1,
                "stopped": "size", "v2_bytes": 50,
                "note": digest, "mint": MINT_A,
            }),
            _line({
                "type": "ext_run", "t_s": self._stamp(day, 2),
                "b2_read": 1, "b3_read": 1, "cap_left": 3,
                "stopped": "size_unknown", "v2_bytes": 80,
                "flag_parse": "rejected", "outcome": "hook_error",
                "no_v2_header": True,
            }),
            _line({
                "type": "ext_run", "t_s": self._stamp(day, 3),
                "b2_read": 0, "b3_read": 0, "cap_left": 0,
                "stopped": "/tmp/not-copied", "v2_bytes": 70,
            }),
        ]) + "\n", encoding="utf-8")
        report = audit_series(root)
        day_row = report["ext_days"][day]
        self.assertEqual(day_row["scans"], 3)
        self.assertEqual(day_row["mints"], {"b2": 3, "b3": 5})
        self.assertEqual(day_row["skipped_lines"], 0)
        self.assertEqual(day_row["cap_left"], 4)
        self.assertEqual(day_row["stops"], {"size": 1, "size_unknown": 1, "other": 1})
        self.assertEqual(day_row["flag_rejected"], 1)
        self.assertEqual(day_row["hook_errors"], 1)
        self.assertEqual(day_row["no_v2_header"], 1)
        self.assertEqual(day_row["v2_bytes"], 80)
        self.assertEqual(report["ext_passes"]["hook_errors"], 1)
        blob = json.dumps(report)
        self.assertNotIn(MINT_A, blob)
        self.assertNotIn(digest, blob)
        self.assertNotIn("/tmp/not-copied", blob)
        self.assertIsNone(re.search(r"[0-9a-fA-F]{64}", blob))

    def test_verdict_pass_fail_and_unknown(self):
        day = "20261210"
        root = self._dir()
        self._write_series(root, day, follow_stop="cap", skipped=2, extra=(4,))
        for one in self._prior(day):
            self._write_series(root, one, follow_stop=None, skipped=1, extra=(4,))
        passed = clean_day(root, day, commits=self._commits(day))
        self.assertEqual(passed["verdict"], "PASS")
        self.assertEqual(passed["items"]["follow_stop"]["status"], "PASS")
        self.assertEqual(passed["items"]["follow_stop"]["limit"], 1)
        self.assertEqual(passed["items"]["follow_skipped_budget"]["status"], "PASS")
        self.assertEqual(passed["items"]["extra_calls_max"]["status"], "PASS")
        self.assertNotIn("extra_calls_median", passed["items"])
        self.assertEqual(passed["items"]["ext_match"]["status"], "PASS")
        self.assertEqual(passed["items"]["commit_ratio"]["status"], "PASS")
        blob = json.dumps(passed)
        self.assertNotIn(MINT_A, blob)
        self.assertIsNone(re.search(r"[0-9a-fA-F]{64}", blob))

        hooked = self._dir()
        self._write_series(hooked, day, hook=1, extra=(4,))
        for one in self._prior(day):
            self._write_series(hooked, one, extra=(4,))
        self.assertEqual(clean_day(hooked, day, commits=self._commits(day))["verdict"], "FAIL")
        self.assertEqual(clean_day(hooked, day, commits=self._commits(day))["items"]["hook_errors"]["status"], "FAIL")

        stopped = self._dir()
        self._write_series(stopped, day, stopped="size", extra=(4,))
        for one in self._prior(day):
            self._write_series(stopped, one, extra=(4,))
        self.assertEqual(clean_day(stopped, day, commits=self._commits(day))["items"]["stopped"]["status"], "FAIL")

        low = dict(self._commits(day))
        low[day] = {"v2": 1, "scan": 10}
        self.assertEqual(clean_day(root, day, commits=low)["items"]["commit_ratio"]["status"], "FAIL")
        self.assertEqual(clean_day(root, day, commits=low)["verdict"], "FAIL")

        unknown = clean_day(root, day, commits=None)
        self.assertEqual(unknown["items"]["commit_ratio"]["status"], "UNKNOWN")
        self.assertEqual(unknown["verdict"], "UNKNOWN")
        self.assertNotEqual(unknown["verdict"], "PASS")

        bare = self._dir()
        self._write_series(bare, day, extra=(4,))
        no_prior = clean_day(bare, day, commits=self._commits(day))
        self.assertEqual(no_prior["items"]["follow_stop"]["status"], "UNKNOWN")
        self.assertEqual(no_prior["items"]["extra_calls_max"]["status"], "UNKNOWN")
        self.assertNotIn("extra_calls_median", no_prior["items"])
        self.assertEqual(no_prior["verdict"], "UNKNOWN")

        empty = self._dir()
        (empty / "manifest-empty.jsonl").write_text(_line({"type": "scan", "t_s": self._stamp(day)}) + "\n", encoding="utf-8")
        missing_ext = clean_day(empty, day, commits=self._commits(day))
        self.assertEqual(missing_ext["items"]["hook_errors"]["status"], "UNKNOWN")
        self.assertNotEqual(missing_ext["verdict"], "PASS")

    def test_fewer_ext_rows_than_headers_is_not_pass(self):
        day = "20261210"
        root = self._dir()
        self._write_series(root, day, skipped=0, n_headers=3, n_ext=1)
        for one in self._prior(day):
            self._write_series(root, one, skipped=0)
        short = clean_day(root, day, commits=self._commits(day))
        self.assertEqual(short["items"]["ext_match"]["status"], "FAIL")
        self.assertEqual(short["items"]["ext_match"]["headers"], 3)
        self.assertEqual(short["items"]["ext_match"]["ext_rows"], 1)
        self.assertNotEqual(short["verdict"], "PASS")
        blob = json.dumps(short)
        self.assertNotIn("run2026121000", blob)

        wrong = self._dir()
        self._write_series(
            wrong, day, skipped=0, n_headers=3,
            ext_ids=["otherA01", "otherA02", "otherA03"],
        )
        for one in self._prior(day):
            self._write_series(wrong, one, skipped=0)
        mismatched = clean_day(wrong, day, commits=self._commits(day))
        self.assertEqual(mismatched["items"]["ext_match"]["matched"], 0)
        self.assertEqual(mismatched["items"]["ext_match"]["status"], "FAIL")
        self.assertNotEqual(mismatched["verdict"], "PASS")

        covered = self._dir()
        self._write_series(covered, day, skipped=0, n_headers=3, n_ext=3)
        for one in self._prior(day):
            self._write_series(covered, one, skipped=0)
        self.assertEqual(clean_day(covered, day, commits=self._commits(day))["verdict"], "PASS")

    def test_quiet_day_passes_and_a_higher_max_fails(self):
        day = "20261210"
        quiet = self._dir()
        self._write_series(quiet, day, skipped=0, extra=(0,))
        for one in self._prior(day):
            self._write_series(quiet, one, skipped=0, extra=(8,))
        passed = clean_day(quiet, day, commits=self._commits(day))
        self.assertEqual(passed["items"]["extra_calls_max"]["status"], "PASS")
        self.assertNotIn("extra_calls_median", passed["items"])
        self.assertEqual(passed["verdict"], "PASS")

        edge = self._dir()
        self._write_series(edge, day, skipped=0, extra=(5,))
        for one in self._prior(day):
            self._write_series(edge, one, skipped=0, extra=(4,))
        self.assertEqual(clean_day(edge, day, commits=self._commits(day))["items"]["extra_calls_max"]["status"], "PASS")

        over = self._dir()
        self._write_series(over, day, skipped=0, extra=(6,))
        for one in self._prior(day):
            self._write_series(over, one, skipped=0, extra=(4,))
        failed = clean_day(over, day, commits=self._commits(day))
        self.assertEqual(failed["items"]["extra_calls_max"]["status"], "FAIL")
        self.assertEqual(failed["items"]["extra_calls_max"]["limit"], 5)
        self.assertEqual(failed["verdict"], "FAIL")

    def test_verdict_mutants_fail_closed(self):
        day = "20261210"
        commits = self._commits(day, v2=9, scan=10)
        low_day = self._prior(day)[0]
        commits[low_day] = {"v2": 8, "scan": 10}
        floor = dict(commits)
        floor[day] = {"v2": 8, "scan": 10}
        root = self._dir()
        self._write_series(root, day, skipped=0)
        for one in self._prior(day):
            self._write_series(root, one, skipped=0)
        at_floor = clean_day(root, day, commits=floor)
        self.assertEqual(at_floor["items"]["commit_ratio"]["status"], "PASS")
        self.assertEqual(at_floor["verdict"], "PASS")
        below = dict(floor)
        below[day] = {"v2": 7, "scan": 10}
        under = clean_day(root, day, commits=below)
        self.assertEqual(under["items"]["commit_ratio"]["status"], "FAIL")
        self.assertEqual(under["verdict"], "FAIL")

        missing = dict(self._commits(day))
        del missing[self._prior(day)[3]]
        gap = clean_day(root, day, commits=missing)
        self.assertEqual(gap["items"]["commit_ratio"]["status"], "UNKNOWN")
        self.assertNotEqual(gap["verdict"], "PASS")

        sized = self._dir()
        self._write_series(sized, day, skipped=0, stopped="size_unknown")
        for one in self._prior(day):
            self._write_series(sized, one, skipped=0)
        size_row = clean_day(sized, day, commits=self._commits(day))
        self.assertEqual(size_row["items"]["stopped"]["status"], "FAIL")
        self.assertEqual(size_row["verdict"], "FAIL")

        flagged = self._dir()
        self._write_series(flagged, day, skipped=0, rejected=1)
        for one in self._prior(day):
            self._write_series(flagged, one, skipped=0)
        flag_row = clean_day(flagged, day, commits=self._commits(day))
        self.assertEqual(flag_row["items"]["flag_rejected"]["status"], "FAIL")
        self.assertEqual(flag_row["verdict"], "FAIL")

        bare = self._dir()
        self._write_series(bare, day, skipped=0, no_v2_header=True)
        for one in self._prior(day):
            self._write_series(bare, one, skipped=0)
        header_row = clean_day(bare, day, commits=self._commits(day))
        self.assertEqual(header_row["items"]["no_v2_header"]["status"], "FAIL")
        self.assertEqual(header_row["verdict"], "FAIL")

    def test_malformed_ext_line_is_unknown_and_does_not_abort(self):
        day = "20261210"
        root = self._dir()
        self._write_series(root, day, skipped=0)
        for one in self._prior(day):
            self._write_series(root, one, skipped=0)
        path = root / f"ext-run-{day}.jsonl"
        path.write_text(path.read_text(encoding="utf-8") + "{not json\n", encoding="utf-8")
        report = clean_day(root, day, commits=self._commits(day))
        self.assertEqual(report["items"]["ext_parse"]["status"], "UNKNOWN")
        self.assertEqual(report["verdict"], "UNKNOWN")
        self.assertNotEqual(report["verdict"], "PASS")
        counted = audit_series(root)
        self.assertGreaterEqual(counted["ext_passes"]["rows"], 1)
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--series", str(root)])
        self.assertEqual(code, 0, err.getvalue())

    def test_clean_day_cli_reads_a_synthetic_repo(self):
        root = self._dir()
        series = root / "solana-desk" / "v2"
        series.mkdir(parents=True)
        day = "20261210"
        self._write_series(series, day, skipped=0)
        days = [day, *self._prior(day)]
        for one in self._prior(day):
            self._write_series(series, one, skipped=0)
        git = ["git", "-c", "user.name=desk", "-c", "user.email=desk@example.com"]
        subprocess.check_call(["git", "init", "-q"], cwd=root)
        for one in days:
            iso = f"{one[:4]}-{one[4:6]}-{one[6:8]}T12:00Z"
            subprocess.check_call(git + ["commit", "-q", "--allow-empty", "-m", f"desk scan {iso}"], cwd=root)
            subprocess.check_call(git + ["commit", "-q", "--allow-empty", "-m", f"desk scan v2 log {iso}"], cwd=root)
        subprocess.check_call(git + ["commit", "-q", "--allow-empty", "-m", "notes only"], cwd=root)
        counts = commit_counts(root)
        self.assertEqual(counts[day], {"v2": 1, "scan": 1})
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["clean-day", "--date", "2026-12-10", "--data-root", str(root)])
        self.assertEqual(code, 0, err.getvalue())
        body = json.loads(out.getvalue())
        self.assertEqual(body["verdict"], "PASS")
        self.assertEqual(body["items"]["commit_ratio"]["status"], "PASS")
        self.assertEqual(body["items"]["commit_ratio"]["value"], 1)
        self.assertNotIn("desk scan", out.getvalue())

        plain = self._dir()
        self._write_series(plain, day, skipped=0)
        for one in self._prior(day):
            self._write_series(plain, one, skipped=0)
        self.assertIsNone(commit_counts(plain))
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["clean-day", "--date", "2026-12-10", "--data-root", str(plain)])
        self.assertEqual(code, 0, err.getvalue())
        unknown = json.loads(out.getvalue())
        self.assertEqual(unknown["items"]["commit_ratio"]["status"], "UNKNOWN")
        self.assertNotEqual(unknown["verdict"], "PASS")

    def test_refuses_a_book_before_open(self):
        root = self._dir()
        with self.assertRaises(ReplayRefused):
            clean_day(root / "positions.json", "20261210")


if __name__ == "__main__":
    unittest.main()
