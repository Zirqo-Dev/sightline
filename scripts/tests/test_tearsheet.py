"""Tear-sheet stats on synthetic paper-book fixtures. No live books."""
import ast
import importlib.util
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PATH = os.path.join(REPO, "scripts", "analysis", "tearsheet.py")
FIX = os.path.join(REPO, "scripts", "fixtures", "tearsheet")
SPEC = importlib.util.spec_from_file_location("tearsheet", PATH)
tear = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tear)

STDLIB = {
    "__future__",
    "argparse",
    "collections",
    "csv",
    "json",
    "math",
    "os",
    "re",
    "statistics",
    "sys",
    "datetime",
}


def fixture(name):
    return os.path.join(FIX, name)


def load(name, book=None):
    return tear.build_tearsheet(tear.load_payload(fixture(name), book=book))


def periodic(equities):
    out = []
    for prev, cur in zip(equities, equities[1:]):
        out.append(cur / prev - 1.0)
    return out


def expected_sharpe(returns, periods_per_year):
    return (statistics.fmean(returns) / statistics.stdev(returns)) * math.sqrt(
        periods_per_year
    )


def expected_sortino(returns, periods_per_year):
    downside = math.sqrt(sum(r * r for r in returns if r < 0) / len(returns))
    return (statistics.fmean(returns) / downside) * math.sqrt(periods_per_year)


class LoadTests(unittest.TestCase):
    def test_iso_z_and_offset_match(self):
        zulu = tear.parse_time("2026-01-01T00:00:00Z")
        offset = tear.parse_time("2026-01-01T00:00:00+00:00")
        self.assertEqual(zulu, offset)
        self.assertEqual(zulu, datetime(2026, 1, 1, tzinfo=timezone.utc))

    def test_paper_book_skips_open_tickets(self):
        payload = tear.load_payload(fixture("paper_book.json"))
        ids = [t["id"] for t in payload["trades"]]
        self.assertEqual(ids, ["c1", "c2", "c3"])
        self.assertTrue(payload["reconstructed_equity"])
        self.assertEqual(payload["equity"][0]["equity"], 10.0)
        self.assertAlmostEqual(payload["equity"][-1]["equity"], 10.2)

    def test_jsonl_equity_aliases(self):
        points = tear.load_equity_file(fixture("equity.jsonl"))
        self.assertEqual([p["equity"] for p in points], [10.0, 10.2, 9.9, 10.5])
        self.assertEqual(points[0]["at"], "2026-08-01T00:00:00Z")


class EmptyAndShortTests(unittest.TestCase):
    def test_empty_history(self):
        result = load("empty.json")
        self.assertEqual(result["trades"]["count"], 0)
        self.assertIsNone(result["returns"]["total"])
        self.assertIsNone(result["returns"]["cagr"])
        self.assertFalse(result["returns"]["cagr_available"])
        self.assertIsNone(result["drawdown"]["max_drawdown"])
        self.assertIsNone(result["risk"]["sharpe"])
        self.assertIsNone(result["risk"]["sortino"])
        self.assertIsNone(result["trades"]["win_rate"])
        md = tear.render_markdown(result)
        self.assertIn("Closed trades: 0", md)
        self.assertIn("Total return: n/a", md)

    def test_single_point_is_short(self):
        result = load("single_point.json")
        self.assertEqual(result["equity"]["points"], 1)
        self.assertEqual(result["returns"]["total"], 0.0)
        self.assertIsNone(result["risk"]["sharpe"])
        self.assertFalse(result["returns"]["cagr_available"])

    def test_short_window_skips_cagr(self):
        result = load("short_history.json")
        self.assertAlmostEqual(result["returns"]["total"], 0.01)
        self.assertFalse(result["returns"]["cagr_available"])
        self.assertIsNone(result["returns"]["cagr"])
        self.assertIn("window shorter than 1 day", result["returns"]["cagr_reason"])
        self.assertEqual(result["trades"]["count"], 2)
        self.assertIsNotNone(result["risk"]["sharpe"])


class FlatAndStreakTests(unittest.TestCase):
    def test_flat_book(self):
        result = load("flat_book.json")
        self.assertEqual(result["returns"]["total"], 0.0)
        self.assertEqual(result["returns"]["cagr"], 0.0)
        self.assertEqual(result["drawdown"]["max_drawdown"], 0.0)
        self.assertEqual(result["drawdown"]["longest_drawdown_duration_seconds"], 0.0)
        self.assertIsNone(result["risk"]["sharpe"])
        self.assertIsNone(result["risk"]["sortino"])
        self.assertEqual(result["trades"]["win_rate"], 0.0)
        self.assertEqual(result["trades"]["breakeven"], 2)
        self.assertIsNone(result["trades"]["average_win"])
        self.assertIsNone(result["trades"]["average_loss"])

    def test_winning_streak(self):
        result = load("winning_streak.json")
        self.assertEqual(result["trades"]["count"], 4)
        self.assertEqual(result["trades"]["wins"], 4)
        self.assertEqual(result["trades"]["win_rate"], 1.0)
        self.assertEqual(result["trades"]["max_win_streak"], 4)
        self.assertEqual(result["trades"]["max_loss_streak"], 0)
        self.assertTrue(result["trades"]["profit_factor_unbounded"])
        self.assertIsNone(result["trades"]["profit_factor"])
        self.assertAlmostEqual(result["trades"]["average_win"], 0.65)
        self.assertIsNone(result["trades"]["average_loss"])
        self.assertAlmostEqual(result["returns"]["total"], 0.26)
        self.assertEqual(result["drawdown"]["max_drawdown"], 0.0)
        self.assertIsNone(result["risk"]["sortino"])
        self.assertGreater(result["risk"]["sharpe"], 0)

    def test_losing_streak(self):
        result = load("losing_streak.json")
        self.assertEqual(result["trades"]["losses"], 4)
        self.assertEqual(result["trades"]["win_rate"], 0.0)
        self.assertEqual(result["trades"]["max_loss_streak"], 4)
        self.assertEqual(result["trades"]["profit_factor"], 0.0)
        self.assertAlmostEqual(result["trades"]["average_loss"], -0.6)
        self.assertAlmostEqual(result["returns"]["total"], -0.24)
        self.assertLess(result["drawdown"]["max_drawdown"], 0)
        self.assertFalse(result["drawdown"]["max_drawdown_recovered"])
        self.assertLess(result["risk"]["sharpe"], 0)

    def test_breakeven_breaks_streaks(self):
        result = load("breakeven_then_loss.json")
        self.assertEqual(result["trades"]["max_win_streak"], 1)
        self.assertEqual(result["trades"]["max_loss_streak"], 2)
        self.assertEqual(result["trades"]["breakeven"], 1)
        self.assertAlmostEqual(result["trades"]["win_rate"], 0.25)


class DrawdownTests(unittest.TestCase):
    def test_recovery_reports_deeper_second_drawdown(self):
        result = load("drawdown_recovery.json")
        # Peak 12 -> 9 is -25%. Peak 13 -> 8 is 8/13 - 1.
        self.assertAlmostEqual(result["drawdown"]["max_drawdown"], 8.0 / 13.0 - 1.0)
        self.assertEqual(result["drawdown"]["max_drawdown_start"], "2026-04-06T00:00:00Z")
        self.assertEqual(result["drawdown"]["max_drawdown_trough"], "2026-04-07T00:00:00Z")
        self.assertEqual(result["drawdown"]["max_drawdown_recovery"], "2026-04-11T00:00:00Z")
        self.assertTrue(result["drawdown"]["max_drawdown_recovered"])
        self.assertEqual(result["drawdown"]["max_drawdown_duration_seconds"], 5 * 86400)
        # First episode: Apr 2 peak to Apr 5 recovery = 3 days.
        # Second episode: Apr 6 peak to Apr 11 recovery = 5 days.
        self.assertEqual(result["drawdown"]["longest_drawdown_duration_seconds"], 5 * 86400)
        self.assertEqual(len(result["drawdown"]["episodes"]), 2)
        self.assertEqual(result["drawdown"]["current_drawdown"], 0.0)

    def test_unrecovered_drawdown_runs_to_last_mark(self):
        result = load("drawdown_unrecovered.json")
        self.assertAlmostEqual(result["drawdown"]["max_drawdown"], 7.5 / 12.0 - 1.0)
        self.assertEqual(result["drawdown"]["max_drawdown_start"], "2026-05-03T00:00:00Z")
        self.assertEqual(result["drawdown"]["max_drawdown_trough"], "2026-05-08T00:00:00Z")
        self.assertIsNone(result["drawdown"]["max_drawdown_recovery"])
        self.assertFalse(result["drawdown"]["max_drawdown_recovered"])
        self.assertEqual(result["drawdown"]["max_drawdown_duration_seconds"], 5 * 86400)
        self.assertAlmostEqual(result["drawdown"]["current_drawdown"], 7.5 / 12.0 - 1.0)
        self.assertEqual(result["drawdown"]["current_drawdown_duration_seconds"], 5 * 86400)

    def test_wipeout_is_minus_one_hundred_percent(self):
        result = load("wipeout.json")
        self.assertEqual(result["returns"]["total"], -1.0)
        self.assertEqual(result["drawdown"]["max_drawdown"], -1.0)
        self.assertEqual(result["returns"]["cagr"], -1.0)
        self.assertEqual(result["equity"]["end"], 0.0)


class MixedMetricTests(unittest.TestCase):
    def test_mixed_book_matches_independent_formulas(self):
        result = load("mixed.json")
        equities = [100.0, 110.0, 88.0, 121.0]
        rets = periodic(equities)
        periods = 365.25 / 10.0
        self.assertAlmostEqual(result["returns"]["total"], 0.21)
        self.assertAlmostEqual(result["returns"]["cumulative"], 0.21)
        years = 30.0 / 365.25
        self.assertAlmostEqual(result["returns"]["cagr"], (1.21 ** (1.0 / years)) - 1.0)
        self.assertTrue(result["returns"]["cagr_available"])
        self.assertAlmostEqual(result["drawdown"]["max_drawdown"], 88.0 / 110.0 - 1.0)
        self.assertAlmostEqual(result["risk"]["periods_per_year"], periods)
        self.assertAlmostEqual(result["risk"]["sharpe"], expected_sharpe(rets, periods))
        self.assertAlmostEqual(result["risk"]["sortino"], expected_sortino(rets, periods))
        self.assertEqual(result["trades"]["count"], 5)
        self.assertAlmostEqual(result["trades"]["win_rate"], 0.6)
        self.assertAlmostEqual(result["trades"]["profit_factor"], 4.0)
        self.assertAlmostEqual(result["trades"]["average_win"], 4.0)
        self.assertAlmostEqual(result["trades"]["average_loss"], -1.5)
        self.assertEqual(result["trades"]["max_win_streak"], 1)
        self.assertEqual(result["trades"]["max_loss_streak"], 1)

    def test_all_wins_reconstructs_realized_equity(self):
        result = load("all_wins.json")
        self.assertTrue(result["equity"]["reconstructed"])
        self.assertAlmostEqual(result["equity"]["end"], 11.0)
        self.assertAlmostEqual(result["returns"]["total"], 0.1)
        self.assertTrue(result["trades"]["profit_factor_unbounded"])
        self.assertTrue(result["returns"]["cagr_available"])

    def test_paper_book_trade_stats(self):
        result = load("paper_book.json")
        self.assertEqual(result["book"], "synth-paper")
        self.assertEqual(result["trades"]["count"], 3)
        self.assertAlmostEqual(result["trades"]["win_rate"], 2.0 / 3.0)
        self.assertAlmostEqual(result["trades"]["profit_factor"], 0.35 / 0.15)
        self.assertAlmostEqual(result["equity"]["end"], 10.2)
        md = tear.render_markdown(result)
        self.assertIn("# Tear sheet: synth-paper", md)
        self.assertIn("## Drawdown", md)
        self.assertIn("## Risk", md)

    def test_book_filter_on_split_files(self):
        with self.assertRaises(ValueError):
            tear.merge_inputs(
                None,
                equity_path=fixture("equity.jsonl"),
                trades_path=fixture("trades.json"),
                book="F",
            )
        payload = tear.merge_inputs(
            None,
            equity_path=fixture("equity.jsonl"),
            trades_path=fixture("trades.json"),
            book="F",
            start_equity=10.0,
        )
        result = tear.build_tearsheet(payload)
        self.assertEqual(result["book"], "F")
        self.assertEqual(result["trades"]["count"], 2)
        self.assertEqual(result["trades"]["wins"], 2)
        self.assertTrue(result["equity"]["reconstructed"])
        self.assertAlmostEqual(result["equity"]["end"], 10.8)
        self.assertIn("Ignored the combined equity series", " ".join(result["notes"]))


class CliAndSafetyTests(unittest.TestCase):
    def test_cli_writes_json_and_markdown(self):
        with tempfile.TemporaryDirectory() as tmp:
            json_out = os.path.join(tmp, "out.json")
            md_out = os.path.join(tmp, "out.md")
            proc = subprocess.run(
                [
                    sys.executable,
                    PATH,
                    fixture("mixed.json"),
                    "--json",
                    json_out,
                    "--markdown",
                    md_out,
                    "--format",
                    "json",
                ],
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(json_out, encoding="utf-8") as handle:
                payload = json.load(handle)
            self.assertEqual(payload["schema"], "sightline.tearsheet.v1")
            self.assertTrue(payload["read_only"])
            self.assertAlmostEqual(payload["returns"]["total"], 0.21)
            with open(md_out, encoding="utf-8") as handle:
                markdown = handle.read()
            self.assertIn("Profit factor: 4.0000", markdown)
            stdout = json.loads(proc.stdout)
            self.assertEqual(stdout["trades"]["count"], 5)

    def test_cli_requires_an_input(self):
        proc = subprocess.run(
            [sys.executable, PATH],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(proc.returncode, 0)

    def test_inputs_are_not_modified(self):
        path = fixture("mixed.json")
        with open(path, encoding="utf-8") as handle:
            before = handle.read()
        mtime = os.path.getmtime(path)
        load("mixed.json")
        with open(path, encoding="utf-8") as handle:
            after = handle.read()
        self.assertEqual(before, after)
        self.assertEqual(os.path.getmtime(path), mtime)

    def test_script_is_stdlib_only(self):
        with open(PATH, encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        mods = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                mods.add(node.module.split(".")[0])
        self.assertTrue(mods <= STDLIB, mods - STDLIB)
        self.assertNotIn("quantstats", mods)
        self.assertNotIn("pandas", mods)
        self.assertNotIn("numpy", mods)

    def test_markdown_lists_core_metrics(self):
        md = tear.render_markdown(load("mixed.json"))
        for heading in (
            "# Tear sheet: synth-mixed",
            "## Returns",
            "## Drawdown",
            "## Risk",
            "## Trades",
            "Win rate:",
            "Sharpe (mark-spaced):",
            "Sortino (mark-spaced):",
            "CAGR:",
            "Calmar:",
            "Expectancy:",
            "Max drawdown:",
            "not time-spaced daily bars",
        ):
            self.assertIn(heading, md)


class ChallengerRevisionTests(unittest.TestCase):
    def test_writer_book_needs_start_equity_and_book(self):
        payload = tear.load_payload(fixture("writer_book.json"))
        self.assertIsNone(payload["start_equity"])
        self.assertEqual(payload["equity"], [])
        bare = tear.build_tearsheet(payload)
        self.assertIsNone(bare["returns"]["total"])
        self.assertEqual(bare["trades"]["count"], 5)

        with self.assertRaises(ValueError):
            tear.merge_inputs(fixture("writer_book.json"), start_equity=10.0)

        scoped = tear.merge_inputs(
            fixture("writer_book.json"), book="F", start_equity=10.0
        )
        result = tear.build_tearsheet(scoped)
        self.assertEqual(result["book"], "F")
        self.assertEqual(result["trades"]["count"], 3)
        self.assertTrue(result["equity"]["reconstructed"])
        self.assertAlmostEqual(result["equity"]["end"], 10.2)
        self.assertAlmostEqual(result["returns"]["total"], 0.02)
        self.assertEqual(result["risk"]["spacing"], "trade")
        self.assertEqual(result["risk"]["spacing_label"], "trade-spaced")
        self.assertIsNotNone(result["returns"]["cagr"])
        md = tear.render_markdown(result)
        self.assertIn("# Tear sheet: F", md)
        self.assertNotIn("F,R,S", md)
        self.assertIn("Sharpe (trade-spaced):", md)
        self.assertIn("Expectancy:", md)

    def test_trades_csv_builds_closed_lots_for_one_book(self):
        payload = tear.merge_inputs(
            fixture("trades.csv"), book="F", start_equity=10.0
        )
        result = tear.build_tearsheet(payload)
        self.assertEqual(result["book"], "F")
        self.assertEqual(result["trades"]["count"], 3)
        self.assertAlmostEqual(result["trades"]["net_pnl"], 0.20)
        self.assertAlmostEqual(result["equity"]["end"], 10.2)
        self.assertEqual(result["risk"]["spacing"], "trade")
        self.assertEqual(result["csv_skipped_refill"], 1)
        self.assertEqual(result["csv_open_partial_lots"], 1)
        self.assertEqual(result["source"], "trades.csv")
        md = tear.render_markdown(result)
        self.assertIn("Skipped 1 cash refill row\\(s\\) in trades.csv.", md)
        self.assertIn("partial sells and never reached a full close", md)

        with self.assertRaises(ValueError):
            tear.merge_inputs(fixture("trades.csv"), start_equity=10.0)

    def test_cli_book_f_labels_output_f(self):
        proc = subprocess.run(
            [
                sys.executable,
                PATH,
                fixture("writer_book.json"),
                "--book",
                "F",
                "--start-equity",
                "10",
                "--format",
                "json",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["book"], "F")
        self.assertEqual(payload["trades"]["count"], 3)

        pooled = subprocess.run(
            [
                sys.executable,
                PATH,
                fixture("writer_book.json"),
                "--pool",
                "--start-equity",
                "10",
                "--format",
                "json",
            ],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(pooled.returncode, 0, pooled.stderr)
        pooled_payload = json.loads(pooled.stdout)
        self.assertEqual(pooled_payload["book"], "pooled")
        self.assertEqual(pooled_payload["trades"]["count"], 5)
        self.assertEqual(pooled_payload["pooled_books"], ["F", "R", "S"])
        self.assertAlmostEqual(pooled_payload["per_book_start_equity"], 10.0)
        self.assertAlmostEqual(pooled_payload["pooled_start_equity"], 30.0)
        self.assertAlmostEqual(pooled_payload["equity"]["start"], 30.0)
        self.assertAlmostEqual(pooled_payload["equity"]["end"], 29.4)
        # F +0.20, R -0.40, S -0.40 = -0.60 on 30 SOL = -2.0%, not -6.0% on 10 SOL.
        self.assertAlmostEqual(pooled_payload["returns"]["total"], -0.02)
        self.assertEqual(pooled_payload["source"], "writer_book.json")

        missing = subprocess.run(
            [sys.executable, PATH, fixture("writer_book.json"), "--start-equity", "10"],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("multiple books", missing.stderr)

    def test_duplicate_timestamps_keep_the_peak(self):
        payload = tear.load_payload(fixture("duplicate_timestamps.json"))
        self.assertEqual(len(payload["equity"]), 4)
        self.assertEqual([p["equity"] for p in payload["equity"]], [10.0, 12.0, 9.0, 11.0])
        result = tear.build_tearsheet(payload)
        self.assertAlmostEqual(result["drawdown"]["max_drawdown"], 9.0 / 12.0 - 1.0)
        self.assertEqual(result["equity"]["points"], 4)

    def test_negative_equity_marks_returns_invalid(self):
        result = load("negative_equity.json")
        self.assertTrue(result["equity"]["invalid"])
        self.assertIsNone(result["returns"]["total"])
        self.assertIsNone(result["returns"]["cagr"])
        self.assertIsNone(result["drawdown"]["max_drawdown"])
        self.assertIsNone(result["risk"]["sharpe"])
        self.assertIsNone(result["risk"]["sortino"])
        self.assertIsNone(result["risk"]["calmar"])
        self.assertIn("negative", result["equity"]["invalid_reason"])
        md = tear.render_markdown(result)
        self.assertIn("Total return: n/a", md)

    def test_empty_trades_list_does_not_hide_closed(self):
        payload = tear.load_payload(fixture("empty_trades_with_closed.json"))
        self.assertEqual([t["id"] for t in payload["trades"]], ["c1", "c2"])
        result = tear.build_tearsheet(payload)
        self.assertEqual(result["trades"]["count"], 2)
        self.assertAlmostEqual(result["equity"]["end"], 10.3)
        self.assertAlmostEqual(result["trades"]["expectancy"], 0.15)

    def test_mismatched_start_equity_fails_closed(self):
        with self.assertRaises(ValueError):
            tear.merge_inputs(fixture("mismatched_start.json"))
        with self.assertRaises(ValueError):
            tear.merge_inputs(fixture("mixed.json"), start_equity=12.0)

    def test_markdown_escapes_book_and_unit(self):
        md = tear.render_markdown(load("markdown_escape.json"))
        self.assertIn("# Tear sheet: F\\*\\[x\\]", md)
        self.assertNotIn("# Tear sheet: F*[x]", md)
        self.assertIn("SO\\_L", md)
        self.assertEqual(tear.escape_md("a_b"), "a\\_b")


class RoundTwoRevisionTests(unittest.TestCase):
    def test_open_only_trades_falls_through_to_closed(self):
        payload = tear.load_payload(fixture("open_trades_with_closed.json"))
        self.assertEqual([t["id"] for t in payload["trades"]], ["c1", "c2"])
        result = tear.build_tearsheet(payload)
        self.assertEqual(result["trades"]["count"], 2)
        self.assertAlmostEqual(result["equity"]["end"], 10.3)

    def test_book_drops_unlabeled_stale_and_cancelled(self):
        payload = tear.merge_inputs(
            fixture("unlabeled_and_stale.json"), book="F", start_equity=10.0
        )
        result = tear.build_tearsheet(payload)
        self.assertEqual(result["trades"]["count"], 1)
        self.assertAlmostEqual(result["trades"]["net_pnl"], 0.2)
        self.assertEqual(result["book"], "F")

    def test_unrecognized_books_wrapper_fails_closed(self):
        with self.assertRaises(ValueError):
            tear.load_payload(fixture("books_wrapper.json"))
        proc = subprocess.run(
            [sys.executable, PATH, fixture("books_wrapper.json")],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("unrecognized books wrapper", proc.stderr)

    def test_source_is_basename_only(self):
        result = load("mixed.json")
        self.assertEqual(result["source"], "mixed.json")
        self.assertNotIn(os.sep, result["source"])


if __name__ == "__main__":
    unittest.main()
