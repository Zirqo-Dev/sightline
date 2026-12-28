"""Overfitting diagnostics on synthetic fixtures and published worked examples.

DSR and PSR/MinTRL checks use published worked examples. PBO/CSCV and purged
K-fold checks use synthetic and hand-derived fixtures.

No live or embargoed desk data. No LST files.
"""

import ast
import json
import math
import subprocess
import sys
import unittest
from pathlib import Path

from tools.overfit import (
    PurgedKFold,
    check_feature_label_timing,
    check_future_shift,
    check_lookahead_correlation,
    check_train_test_duplicates,
    deflated_sharpe_ratio,
    dsr_from_trials,
    expected_max_sharpe,
    min_track_record_length,
    probabilistic_sharpe_ratio,
    probability_of_backtest_overfitting,
    psr_from_returns,
    purged_kfold_splits,
    sharpe_ratio,
    standardized_moments,
)
import tools.overfit as overfit_pkg

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures" / "overfit"
MANUAL_SCRIPT = ROOT / "tools" / "overfit" / "ml4t_compare_manual.py"


def _load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class PublishedReferences(unittest.TestCase):
    def test_dsr_paper_numerical_example(self):
        fx = _load("dsr_paper.json")
        sr = fx["annualized_sharpe"] / math.sqrt(fx["periods_per_year"])
        sr0 = expected_max_sharpe(fx["n_trials"], fx["variance_sr"])
        dsr = deflated_sharpe_ratio(
            sr,
            fx["n_obs"],
            fx["skew"],
            fx["kurtosis"],
            fx["n_trials"],
            fx["variance_sr"],
        )
        tol = fx["tolerance"]
        self.assertAlmostEqual(sr0, fx["expected_sr0"], delta=tol)
        self.assertAlmostEqual(dsr, fx["expected_dsr"], delta=tol)
        self.assertLess(dsr, 0.95)

        dsr_46 = deflated_sharpe_ratio(
            sr,
            fx["n_obs"],
            fx["skew"],
            fx["kurtosis"],
            fx["n_trials_pass"],
            fx["variance_sr"],
        )
        self.assertAlmostEqual(dsr_46, fx["expected_dsr_n46"], delta=tol)
        self.assertGreater(dsr_46, 0.95)

        dsr_normal = deflated_sharpe_ratio(
            sr,
            fx["n_obs"],
            0.0,
            3.0,
            fx["n_trials_normal"],
            fx["variance_sr"],
        )
        self.assertAlmostEqual(dsr_normal, fx["expected_dsr_normal_n88"], delta=tol)

    def test_psr_paper_min_trl_example(self):
        fx = _load("psr_paper.json")
        min_trl = min_track_record_length(
            fx["sr"],
            fx["sr_benchmark"],
            fx["skew"],
            fx["kurtosis"],
            fx["confidence"],
        )
        self.assertAlmostEqual(min_trl, fx["expected_min_trl"], delta=fx["tolerance_trl"])
        psr = probabilistic_sharpe_ratio(
            fx["sr"],
            fx["sr_benchmark"],
            min_trl,
            fx["skew"],
            fx["kurtosis"],
        )
        self.assertAlmostEqual(psr, fx["expected_psr_at_min_trl"], delta=fx["tolerance_psr"])

    def test_pbo_cscv_algorithm_on_synthetic_matrices(self):
        fx = _load("pbo_cscv.json")
        tiny = probability_of_backtest_overfitting(fx["tiny_matrix"], n_splits=fx["n_splits"])
        self.assertEqual(tiny.n_combinations, fx["expected_tiny_combinations"])
        self.assertEqual(tiny.n_overfit, fx["expected_tiny_overfit"])
        self.assertAlmostEqual(tiny.pbo, fx["expected_tiny_pbo"], delta=fx["tolerance"])

        edge = probability_of_backtest_overfitting(fx["edge_matrix"], n_splits=fx["n_splits"])
        self.assertAlmostEqual(edge.pbo, fx["expected_edge_pbo"], delta=fx["tolerance"])
        self.assertTrue(all(logit > 0.0 for logit in edge.logits))

        rows = [[0.01 if t % 2 == 0 else -0.005, 0.002 if t % 3 == 0 else -0.001] for t in range(32)]
        wide = probability_of_backtest_overfitting(rows, n_splits=16)
        self.assertEqual(wide.n_combinations, fx["combination_count_s16"])

        # Trailing rows that do not fill a block are dropped.
        padded = fx["tiny_matrix"] + [[0.5, -0.5]]
        dropped = probability_of_backtest_overfitting(padded, n_splits=fx["n_splits"])
        self.assertEqual(dropped.n_obs, len(fx["tiny_matrix"]))
        self.assertAlmostEqual(dropped.pbo, fx["expected_tiny_pbo"], delta=fx["tolerance"])

    def test_purged_kfold_worked_example(self):
        fx = _load("purged_kfold.json")
        for embargo, key in ((0, "embargo_0"), (1, "embargo_1")):
            folds = purged_kfold_splits(
                fx["n_samples"],
                fx["n_splits"],
                label_end=fx["label_end"],
                embargo=embargo,
            )
            self.assertEqual(len(folds), fx["n_splits"])
            for got, expected in zip(folds, fx[key]):
                self.assertEqual(got[0], expected["train"])
                self.assertEqual(got[1], expected["test"])
                self.assertTrue(set(got[0]).isdisjoint(got[1]))

        point = PurgedKFold(n_splits=fx["n_splits"], embargo=0).split(fx["n_samples"])
        for got, expected in zip(point, fx["point_label_embargo_0"]):
            self.assertEqual(got[0], expected["train"])
            self.assertEqual(got[1], expected["test"])


class SyntheticDiagnostics(unittest.TestCase):
    def test_sharpe_and_moments_on_synthetic_returns(self):
        fx = _load("returns_synth.json")
        self.assertAlmostEqual(sharpe_ratio(fx["returns"]), fx["expected_sharpe"], delta=fx["tolerance"])
        _mu, _sigma, skew, kurt = standardized_moments(fx["returns"])
        self.assertAlmostEqual(skew, fx["expected_skew"], delta=fx["tolerance"])
        self.assertAlmostEqual(kurt, fx["expected_kurtosis"], delta=fx["tolerance"])

    def test_psr_and_dsr_from_synthetic_trials(self):
        fx = _load("returns_synth.json")
        psr = psr_from_returns(fx["returns"], sr_benchmark=0.0)
        self.assertGreater(psr, 0.5)
        self.assertLessEqual(psr, 1.0)
        result = dsr_from_trials(fx["trial_returns"])
        self.assertEqual(int(result["selected"]), 0)
        self.assertEqual(int(result["n_trials"]), 3)
        self.assertLess(result["dsr"], result["psr"])
        self.assertGreaterEqual(result["dsr"], 0.0)
        self.assertLessEqual(result["dsr"], 1.0)

    def test_lookahead_checks_on_synthetic_series(self):
        fx = _load("lookahead.json")
        clean = check_lookahead_correlation(
            fx["causal_feature"], fx["returns"], threshold=fx["threshold"]
        )
        leak = check_lookahead_correlation(
            fx["leaky_feature"], fx["returns"], threshold=fx["threshold"]
        )
        self.assertFalse(clean.flagged)
        self.assertTrue(leak.flagged)

        future = check_future_shift(fx["future_feature"], fx["returns"], max_lead=2)
        causal_shift = check_future_shift(fx["causal_feature"], fx["returns"], max_lead=2)
        self.assertTrue(future.flagged)
        self.assertEqual(future.details["lead"], 1)
        self.assertFalse(causal_shift.flagged)

        ok = check_feature_label_timing(fx["feature_times_ok"], fx["label_starts_ok"])
        bad = check_feature_label_timing(fx["feature_times_leak"], fx["label_starts_leak"])
        self.assertFalse(ok.flagged)
        self.assertTrue(bad.flagged)

        clean_split = check_train_test_duplicates(fx["train_rows"], fx["test_rows_clean"])
        leak_split = check_train_test_duplicates(fx["train_rows"], fx["test_rows_leak"])
        self.assertFalse(clean_split.flagged)
        self.assertTrue(leak_split.flagged)

    def test_purged_kfold_never_trains_on_overlapping_labels(self):
        fx = _load("purged_kfold.json")
        folds = purged_kfold_splits(
            fx["n_samples"], fx["n_splits"], label_end=fx["label_end"], embargo=1
        )
        label_end = fx["label_end"]
        for train, test in folds:
            test_start = test[0]
            test_label_end = max(label_end[i] for i in test)
            for i in train:
                overlaps = i <= test_label_end and test_start <= label_end[i]
                self.assertFalse(overlaps)
                if i > test_label_end:
                    self.assertGreater(i, test_label_end + 1)

    def test_invalid_inputs_raise(self):
        with self.assertRaises(ValueError):
            sharpe_ratio([0.1])
        with self.assertRaises(ValueError):
            expected_max_sharpe(1, 0.01)
        with self.assertRaises(ValueError):
            probability_of_backtest_overfitting([[0.1, 0.2]], n_splits=3)
        with self.assertRaises(ValueError):
            PurgedKFold(n_splits=1)

    def test_nonfinite_scalars_raise(self):
        nan = float("nan")
        inf = float("inf")
        with self.assertRaises(ValueError):
            probabilistic_sharpe_ratio(nan, 0.0, 10, 0.0, 3.0)
        with self.assertRaises(ValueError):
            probabilistic_sharpe_ratio(0.1, inf, 10, 0.0, 3.0)
        with self.assertRaises(ValueError):
            probabilistic_sharpe_ratio(0.1, 0.0, nan, 0.0, 3.0)
        with self.assertRaises(ValueError):
            min_track_record_length(0.2, 0.1, nan, 3.0)
        with self.assertRaises(ValueError):
            min_track_record_length(0.2, 0.1, 0.0, inf)
        with self.assertRaises(ValueError):
            deflated_sharpe_ratio(0.1, 10, 0.0, 3.0, 10, nan)
        with self.assertRaises(ValueError):
            deflated_sharpe_ratio(inf, 10, 0.0, 3.0, 10, 0.01)
        with self.assertRaises(ValueError):
            probability_of_backtest_overfitting(
                [[0.1, 0.0], [0.2, nan], [0.0, 0.1], [0.1, -0.1]],
                n_splits=2,
            )
        with self.assertRaises(ValueError):
            probability_of_backtest_overfitting(
                [[0.1, 0.0], [0.2, 0.1], [0.0, 0.1], [0.1, -0.1]],
                n_splits=inf,
            )
        with self.assertRaises(ValueError):
            PurgedKFold(n_splits=2, embargo_fraction=nan)
        with self.assertRaises(ValueError):
            PurgedKFold(n_splits=2, embargo=inf)
        with self.assertRaises(ValueError):
            PurgedKFold(n_splits=2, label_end=[0, 1, nan, 3]).split(4)
        with self.assertRaises(ValueError):
            purged_kfold_splits(nan, 2)

    def test_constant_nonzero_series_raises_for_psr_and_dsr(self):
        constant = [0.01, 0.01, 0.01, 0.01, 0.01, 0.01]
        with self.assertRaises(ValueError):
            sharpe_ratio(constant)
        with self.assertRaises(ValueError):
            psr_from_returns(constant)
        with self.assertRaises(ValueError):
            dsr_from_trials([constant, [0.0, 0.01, -0.01, 0.02, -0.02, 0.005]])

    def test_min_trl_requires_sr_above_benchmark(self):
        with self.assertRaises(ValueError):
            min_track_record_length(0.1, 0.1, 0.0, 3.0)
        with self.assertRaises(ValueError):
            min_track_record_length(0.1, 0.2, 0.0, 3.0)

    def test_rejects_kurtosis_below_pearson_bound(self):
        # Excess kurtosis 0 is not Pearson kurtosis. Pearson Normal kurtosis is 3.
        with self.assertRaises(ValueError):
            probabilistic_sharpe_ratio(0.1, 0.0, 20, 0.0, 0.0)
        with self.assertRaises(ValueError):
            min_track_record_length(0.2, 0.0, 0.5, 1.0)
        with self.assertRaises(ValueError):
            deflated_sharpe_ratio(0.1, 20, -1.0, 1.5, 10, 0.01)

    def test_psr_from_returns_accepts_two_point_series(self):
        series_list = (
            [0.01, -0.005],
            [0.02, -0.01],
            [1.0, -1.0],
            [0.003, 0.001],
            [-0.02, 0.04],
            [0.015, -0.007],
        )
        for series in series_list:
            _mu, _sigma, skew, kurt = standardized_moments(series)
            self.assertAlmostEqual(skew, 0.0, delta=1e-12)
            self.assertGreaterEqual(kurt, 1.0 - 1e-9)
            psr = psr_from_returns(series)
            self.assertTrue(math.isfinite(psr))
            self.assertGreaterEqual(psr, 0.0)
            self.assertLessEqual(psr, 1.0)
        # Caller-supplied moments a few ulps under the bound are accepted.
        psr = probabilistic_sharpe_ratio(0.1, 0.0, 2, 0.0, 0.9999999999999999)
        self.assertTrue(math.isfinite(psr))

    def test_constant_zero_series_raises(self):
        zeros = [0.0, 0.0, 0.0, 0.0]
        with self.assertRaises(ValueError):
            sharpe_ratio(zeros)
        with self.assertRaises(ValueError):
            standardized_moments(zeros)
        with self.assertRaises(ValueError):
            psr_from_returns(zeros)
        with self.assertRaises(ValueError):
            dsr_from_trials([zeros, [0.0, 0.01, -0.01, 0.02]])

    def test_rejects_bool_and_numeric_string_scalars(self):
        with self.assertRaises(ValueError):
            probabilistic_sharpe_ratio(True, 0.0, 10, 0.0, 3.0)
        with self.assertRaises(ValueError):
            probabilistic_sharpe_ratio("0.1", 0.0, 10, 0.0, 3.0)
        with self.assertRaises(ValueError):
            probabilistic_sharpe_ratio(0.1, 0.0, "10", 0.0, 3.0)
        with self.assertRaises(ValueError):
            min_track_record_length(0.2, False, 0.0, 3.0)
        with self.assertRaises(ValueError):
            expected_max_sharpe(10, "0.01")
        with self.assertRaises(ValueError):
            PurgedKFold(n_splits=True)

    def test_rejects_sharpe_square_overflow(self):
        with self.assertRaises(ValueError):
            probabilistic_sharpe_ratio(1e155, 0.0, 10, 0.0, 3.0)
        with self.assertRaises(ValueError):
            probabilistic_sharpe_ratio(1e200, 0.0, 10, 0.0, 3.0)
        with self.assertRaises(ValueError):
            min_track_record_length(1e200, 0.0, 0.0, 3.0)


class PackageBoundaries(unittest.TestCase):
    def test_package_does_not_import_manual_compare_or_third_party(self):
        self.assertFalse(hasattr(overfit_pkg, "ml4t_compare_manual"))
        banned = {"numpy", "scipy", "ml4t", "backtest_guard", "ml4t_compare_manual"}
        for rel in ("tools/overfit/__init__.py", "tools/overfit/stats.py"):
            tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
            imported = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    imported.update(alias.name.split(".")[0] for alias in node.names)
                elif isinstance(node, ast.ImportFrom) and node.module:
                    imported.add(node.module.split(".")[0])
                    imported.update(alias.name for alias in node.names)
            self.assertTrue(banned.isdisjoint(imported), msg=f"{rel} imports {imported & banned}")

    def test_manual_script_is_documented_and_not_a_test_import(self):
        text = MANUAL_SCRIPT.read_text(encoding="utf-8")
        readme = (ROOT / "tools" / "overfit" / "README.md").read_text(encoding="utf-8")
        self.assertIn("MANUAL ONLY", text)
        self.assertIn("python3 -m tools.overfit.ml4t_compare_manual", text)
        self.assertIn("python3 -m tools.overfit.ml4t_compare_manual", readme)
        self.assertIn("SPD-153 is not complete", readme)
        self.assertTrue(MANUAL_SCRIPT.is_file())
        self.assertNotIn("ml4t_compare_manual", globals())

    def test_documented_cli_invocation_exits_zero(self):
        proc = subprocess.run(
            [sys.executable, "-m", "tools.overfit.ml4t_compare_manual"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("MANUAL ONLY", proc.stdout)
        direct = subprocess.run(
            [sys.executable, str(MANUAL_SCRIPT)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(direct.returncode, 0, msg=direct.stderr)
