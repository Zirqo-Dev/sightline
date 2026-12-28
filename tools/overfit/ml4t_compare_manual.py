"""MANUAL ONLY. Not imported by tools.overfit and not run in CI.

Compare Sightline DSR and PBO outputs against ml4t/diagnostic on a synthetic
fixture, if a developer has installed that library locally.

This script:
* uses only the synthetic fixture under tools/tests/fixtures/overfit/
* does not read live or embargoed desk data
* does not open LST files
* is not a CI dependency

Usage (local, optional), from the repository root:

    python3 -m tools.overfit.ml4t_compare_manual

Direct file invocation also works:

    python3 tools/overfit/ml4t_compare_manual.py

If ml4t/diagnostic is not installed, the script prints a skip message and
exits 0. A skip is not an SPD-153 completion. CI installs only jsonschema.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "tools" / "tests" / "fixtures" / "overfit" / "ml4t_compare_synth.json"


def _ensure_repo_root_on_path() -> None:
    root = str(ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)


def _load_fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _sightline_outputs(payload: dict) -> dict:
    from tools.overfit.stats import dsr_from_trials, probability_of_backtest_overfitting

    trials = payload["trial_returns"]
    # trial_returns is stored as N series; CSCV wants T x N rows.
    matrix = list(map(list, zip(*trials)))
    dsr = dsr_from_trials(trials)
    pbo = probability_of_backtest_overfitting(matrix, n_splits=int(payload["n_splits"]))
    return {"dsr": dsr["dsr"], "pbo": pbo.pbo, "n_trials": dsr["n_trials"]}


def _import_ml4t():
    errors = []
    for module_name in (
        "ml4t.diagnostic.evaluation.stats",
        "ml4t.diagnostic.evaluation.stats.dsr",
    ):
        try:
            module = __import__(module_name, fromlist=["*"])
            return module, None
        except Exception as exc:  # noqa: BLE001 - manual helper reports any import failure
            errors.append(f"{module_name}: {exc}")
    return None, "; ".join(errors)


def _ml4t_dsr(module, trials):
    fn = getattr(module, "deflated_sharpe_ratio", None)
    if fn is None:
        stats_mod = getattr(module, "stats", None)
        fn = getattr(stats_mod, "deflated_sharpe_ratio", None) if stats_mod else None
    if fn is None:
        raise AttributeError("ml4t diagnostic has no deflated_sharpe_ratio")
    # Columns are trials. ml4t typically expects a 2-d array of shape (T, N).
    try:
        import numpy as np  # local optional install only
    except ImportError as exc:
        raise RuntimeError("ml4t comparison needs the local numpy install that ships with that library") from exc
    matrix = np.column_stack([np.asarray(series, dtype=float) for series in trials])
    result = fn(matrix)
    if hasattr(result, "probability"):
        return float(result.probability)
    if isinstance(result, dict) and "probability" in result:
        return float(result["probability"])
    return float(result)


def _ml4t_pbo(module, trials, n_splits: int):
    fn = getattr(module, "compute_pbo", None)
    if fn is None:
        raise AttributeError("ml4t diagnostic has no compute_pbo")
    try:
        import numpy as np
    except ImportError as exc:
        raise RuntimeError("ml4t comparison needs the local numpy install that ships with that library") from exc
    matrix = np.column_stack([np.asarray(series, dtype=float) for series in trials])
    result = fn(matrix, n_splits=n_splits) if "n_splits" in fn.__code__.co_varnames else fn(matrix)
    if hasattr(result, "pbo"):
        return float(result.pbo)
    if isinstance(result, dict) and "pbo" in result:
        return float(result["pbo"])
    return float(result)


def main() -> int:
    _ensure_repo_root_on_path()
    print("MANUAL ONLY: ml4t/diagnostic comparison. Not a CI job.")
    print("SPD-153 ml4t/diagnostic comparison is not complete until that library is installed and compared.")
    payload = _load_fixture()
    ours = _sightline_outputs(payload)
    print(f"Sightline DSR: {ours['dsr']:.6f}")
    print(f"Sightline PBO: {ours['pbo']:.6f}")
    module, err = _import_ml4t()
    if module is None:
        print("ml4t/diagnostic is not installed in this environment; skip comparison.")
        print(err)
        return 0
    trials = payload["trial_returns"]
    try:
        their_dsr = _ml4t_dsr(module, trials)
        print(f"ml4t DSR: {their_dsr:.6f}")
        print(f"DSR abs diff: {abs(their_dsr - ours['dsr']):.6f}")
    except Exception as exc:  # noqa: BLE001
        print(f"ml4t DSR comparison failed: {exc}")
    try:
        their_pbo = _ml4t_pbo(module, trials, int(payload["n_splits"]))
        print(f"ml4t PBO: {their_pbo:.6f}")
        print(f"PBO abs diff: {abs(their_pbo - ours['pbo']):.6f}")
    except Exception as exc:  # noqa: BLE001
        print(f"ml4t PBO comparison failed: {exc}")
    print(
        "Note: ml4t may adjust the trial count for correlation. "
        "A difference is a review item, not an automatic failure of either implementation."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
