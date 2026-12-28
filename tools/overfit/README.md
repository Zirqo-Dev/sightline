# Overfitting diagnostics

Sightline-owned checks for Challenger reviews. Python 3.12 standard library only.

These modules reimplement published methods. They do not install or import
`backtest-guard`, `ml4t/diagnostic`, numpy, or scipy. Inputs must be synthetic
or otherwise approved research series. Do not point this package at live or
embargoed desk data, and do not open LST files.

SPD-150 methods are implemented here. DSR and PSR/MinTRL are checked against
published worked examples. PBO/CSCV and purged K-fold are checked against
synthetic and hand-derived fixtures, not published numerical examples. The
`ml4t/diagnostic` comparison has not been run. SPD-153 is not complete.

## What is here

| Function | Role |
|---|---|
| `probabilistic_sharpe_ratio` | PSR: probability the true Sharpe exceeds a benchmark |
| `deflated_sharpe_ratio` | DSR: PSR against the expected maximum Sharpe after N trials |
| `probability_of_backtest_overfitting` | PBO via combinatorially symmetric cross-validation |
| `PurgedKFold` | K-fold splitter that purges overlapping labels and applies an embargo |
| `check_lookahead_correlation` and related helpers | Basic lookahead and train/test leak checks |

Published worked examples used as reference checks:

* DSR paper numerical example: SR0 ≈ 0.1132, DSR ≈ 0.9004 at N=100
* PSR paper MinTRL example: 59.895 observations at 95% confidence

PBO/CSCV and purged K-fold tests use synthetic matrices and hand-derived
fold splits. Those fixtures follow the published algorithms; they are not
published numerical examples.

## Conventions

* `psr_from_returns` computes the Sharpe ratio with sample standard deviation (`ddof=1`). Skewness and kurtosis use population moments (divide by n).
* `dsr_from_trials` uses the raw trial count: one trial per supplied return series. It does not estimate an effective trial count from cross-trial correlation.
* `probability_of_backtest_overfitting` drops trailing rows when T is not divisible by the CSCV block count S, keeping the leading `T - (T % S)` rows.

Bad inputs fail closed. Non-finite scalars, bools, numeric strings, a constant return series, `SR <= benchmark` in MinTRL, and Pearson kurtosis below `1 + skew**2` (with a 1e-9 float slack) raise `ValueError`.

## Manual comparison with ml4t/diagnostic

`ml4t_compare_manual.py` is **manual only**. CI does not import it as a library
dependency. A developer who has installed `ml4t/diagnostic` locally can run,
from the repository root:

```bash
python3 -m tools.overfit.ml4t_compare_manual
```

The script compares DSR and PBO on the synthetic fixture under
`tools/tests/fixtures/overfit/`. It does not read desk data. If
`ml4t/diagnostic` is not installed, the command prints a skip message and
exits 0. That skip is not an SPD-153 completion.

## Tests

```bash
python3 -m unittest discover -s tools/tests -t . -v
```
