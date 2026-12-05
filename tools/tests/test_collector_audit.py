"""Coverage counts on synthetic series. No book ledger and no network."""

import json
import re
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

from tools.collector_audit import audit_series, lst_status, main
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


if __name__ == "__main__":
    unittest.main()
