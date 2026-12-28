# Overfitting diagnostics

Sightline-owned checks for Challenger reviews. Python 3.12 standard library only.

These modules reimplement published methods. They do not install or import
`backtest-guard`, `ml4t/diagnostic`, numpy, or scipy. Inputs must be synthetic
or otherwise approved research series. Do not point this package at live or
embargoed desk data, and do not open LST files.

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

## Manual comparison with ml4t/diagnostic

`ml4t_compare_manual.py` is **manual only**. CI does not import it or run it.
A developer who has installed `ml4t/diagnostic` locally can run:

```bash
python3 tools/overfit/ml4t_compare_manual.py
```

The script compares DSR and PBO on the synthetic fixture under
`tools/tests/fixtures/overfit/`. It does not read desk data.

## Tests

```bash
python3 -m unittest discover -s tools/tests -t . -v
```
