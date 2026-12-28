"""Sightline-owned overfitting diagnostics. Python 3.12 standard library only.

These functions reimplement published methods for Challenger reviews. They do
not import numpy, scipy, or any third-party package, and they do not read desk
ledgers or LST files.

Formulas
--------
* Probabilistic Sharpe Ratio (PSR): Bailey and Lopez de Prado (2012),
  "The Sharpe Ratio Efficient Frontier", equation 11.
* Deflated Sharpe Ratio (DSR): Bailey and Lopez de Prado (2014),
  "The Deflated Sharpe Ratio", equations 1 and 2.
* Probability of Backtest Overfitting via CSCV (PBO): Bailey, Borwein,
  Lopez de Prado, and Zhu, "The Probability of Backtest Overfitting".
* Purged K-fold with embargo: Lopez de Prado, Advances in Financial
  Machine Learning, chapter 7.

Sharpe ratios used here are per observation (not annualized). Skewness is the
third standardized moment. Kurtosis is Pearson kurtosis (Normal = 3), not
excess kurtosis.

Conventions
-----------
* ``psr_from_returns`` computes the Sharpe ratio with sample standard
  deviation (``ddof=1``). Skewness and kurtosis use population moments
  (divide by n).
* ``dsr_from_trials`` uses the raw trial count: one trial per supplied
  return series. It does not estimate an effective trial count from
  cross-trial correlation.
* ``probability_of_backtest_overfitting`` drops trailing rows when T is
  not divisible by the CSCV block count S, keeping the leading
  ``T - (T % S)`` rows.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import combinations

EULER_MASCHERONI = 0.5772156649015329
_NORM = statistics.NormalDist()


def _as_floats(values: Sequence[float]) -> list[float]:
    out = [float(v) for v in values]
    if not out:
        raise ValueError("series is empty")
    if any(not math.isfinite(v) for v in out):
        raise ValueError("series contains a non-finite value")
    return out


def _finite_float(value: float, name: str) -> float:
    if isinstance(value, bool) or isinstance(value, str):
        raise ValueError(f"{name} must be a finite number")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a finite number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a finite number")
    return number


def _finite_int(value: int, name: str) -> int:
    number = _finite_float(value, name)
    if number != int(number):
        raise ValueError(f"{name} must be an integer")
    return int(number)


def _validate_pearson_moments(skew: float, kurtosis: float) -> tuple[float, float]:
    skew = _finite_float(skew, "skew")
    kurtosis = _finite_float(kurtosis, "kurtosis")
    # Two-point series have true Pearson kurtosis 1 and skew 0. Float rounding
    # can land a few ulps below that bound, so accept a 1e-9 slack.
    if kurtosis < 1.0 + skew * skew - 1e-9:
        raise ValueError("kurtosis must be Pearson kurtosis and satisfy kurtosis >= 1 + skew**2")
    return skew, kurtosis


def mean(values: Sequence[float]) -> float:
    xs = _as_floats(values)
    return sum(xs) / len(xs)


def sample_stdev(values: Sequence[float]) -> float:
    """Sample standard deviation with Bessel's correction (n - 1)."""
    xs = _as_floats(values)
    if len(xs) < 2:
        raise ValueError("sample standard deviation needs at least 2 observations")
    return statistics.stdev(xs)


def sharpe_ratio(returns: Sequence[float], *, ddof: int = 1) -> float:
    """Per-observation Sharpe ratio: mean / stdev. Risk-free rate is 0.

    Default ``ddof=1`` uses the sample standard deviation. A constant series
    has zero variance, so the Sharpe ratio is undefined and this raises
    ``ValueError``.
    """
    xs = _as_floats(returns)
    if len(xs) < 2:
        raise ValueError("Sharpe ratio needs at least 2 observations")
    mu = sum(xs) / len(xs)
    if ddof not in (0, 1):
        raise ValueError("ddof must be 0 or 1")
    denom = len(xs) - ddof
    var = sum((x - mu) ** 2 for x in xs) / denom
    if var == 0.0:
        raise ValueError("Sharpe ratio is undefined for a constant return series")
    return mu / math.sqrt(var)


def standardized_moments(returns: Sequence[float]) -> tuple[float, float, float, float]:
    """Return (mean, population stdev, skewness, Pearson kurtosis).

    Moments divide by n, matching the Pearson definitions used in the PSR/DSR
    papers (Normal skewness 0, Normal kurtosis 3).
    """
    xs = _as_floats(returns)
    n = len(xs)
    if n < 2:
        raise ValueError("moments need at least 2 observations")
    mu = sum(xs) / n
    centered = [x - mu for x in xs]
    m2 = sum(c * c for c in centered) / n
    if m2 == 0.0:
        raise ValueError("moments are undefined for a constant return series")
    m3 = sum(c ** 3 for c in centered) / n
    m4 = sum(c ** 4 for c in centered) / n
    sigma = math.sqrt(m2)
    skew = m3 / (sigma ** 3)
    kurt = m4 / (m2 ** 2)
    return mu, sigma, skew, kurt


def _square_finite(value: float, name: str) -> float:
    squared = value * value
    if not math.isfinite(squared):
        raise ValueError(f"{name} is too large for a finite square")
    return squared


def _psr_denominator(sr: float, skew: float, kurtosis: float) -> float:
    inner = 1.0 - skew * sr + ((kurtosis - 1.0) / 4.0) * _square_finite(sr, "sr")
    if not math.isfinite(inner) or inner <= 0.0:
        raise ValueError("PSR variance term is not positive")
    denom = math.sqrt(inner)
    if not math.isfinite(denom):
        raise ValueError("PSR variance term is not positive")
    return denom


def probabilistic_sharpe_ratio(
    sr: float,
    sr_benchmark: float,
    n_obs: float,
    skew: float,
    kurtosis: float,
) -> float:
    """PSR(SR*): probability that the true Sharpe exceeds ``sr_benchmark``.

    ``sr`` and ``sr_benchmark`` are per observation. ``n_obs`` may be fractional
    when checking a published MinTRL figure.
    """
    sr = _finite_float(sr, "sr")
    sr_benchmark = _finite_float(sr_benchmark, "sr_benchmark")
    n_obs = _finite_float(n_obs, "n_obs")
    skew, kurtosis = _validate_pearson_moments(skew, kurtosis)
    if n_obs <= 1:
        raise ValueError("PSR needs more than 1 observation")
    denom = _psr_denominator(sr, skew, kurtosis)
    z = (sr - sr_benchmark) * math.sqrt(n_obs - 1.0) / denom
    result = _NORM.cdf(z)
    if not math.isfinite(result):
        raise ValueError("PSR result is not finite")
    return result


def psr_from_returns(returns: Sequence[float], sr_benchmark: float = 0.0) -> float:
    """PSR of a return series against ``sr_benchmark`` (per observation).

    The Sharpe ratio uses sample standard deviation (``ddof=1``). Skewness
    and Pearson kurtosis use population moments (divide by n). A constant
    series raises ``ValueError``.
    """
    xs = _as_floats(returns)
    sr_benchmark = _finite_float(sr_benchmark, "sr_benchmark")
    sr = sharpe_ratio(xs, ddof=1)
    _mu, _sigma, skew, kurt = standardized_moments(xs)
    return probabilistic_sharpe_ratio(sr, sr_benchmark, len(xs), skew, kurt)


def min_track_record_length(
    sr: float,
    sr_benchmark: float,
    skew: float,
    kurtosis: float,
    confidence: float = 0.95,
) -> float:
    """Minimum observations needed for PSR(SR*) to reach ``confidence``.

    ``sr`` must be strictly greater than ``sr_benchmark``. A non-finite input,
    or Pearson kurtosis below ``1 + skew**2``, raises ``ValueError``.
    """
    sr = _finite_float(sr, "sr")
    sr_benchmark = _finite_float(sr_benchmark, "sr_benchmark")
    skew, kurtosis = _validate_pearson_moments(skew, kurtosis)
    confidence = _finite_float(confidence, "confidence")
    if not 0.0 < confidence < 1.0:
        raise ValueError("confidence must be in (0, 1)")
    if sr <= sr_benchmark:
        raise ValueError("MinTRL requires SR strictly above the benchmark")
    z = _NORM.inv_cdf(confidence)
    factor = 1.0 - skew * sr + ((kurtosis - 1.0) / 4.0) * _square_finite(sr, "sr")
    if not math.isfinite(factor) or factor <= 0.0:
        raise ValueError("MinTRL variance term is not positive")
    result = 1.0 + factor * (z / (sr - sr_benchmark)) ** 2
    if not math.isfinite(result):
        raise ValueError("MinTRL result is not finite")
    return result


def expected_max_sharpe(
    n_trials: int,
    variance_sr: float,
    mean_sr: float = 0.0,
) -> float:
    """Expected maximum Sharpe after ``n_trials`` independent trials (DSR eq. 1).

    Under the no-skill null, ``mean_sr`` is 0. ``variance_sr`` is the variance of
    the trials' per-observation Sharpe ratios.
    """
    n_trials = _finite_int(n_trials, "n_trials")
    variance_sr = _finite_float(variance_sr, "variance_sr")
    mean_sr = _finite_float(mean_sr, "mean_sr")
    if n_trials < 2:
        raise ValueError("expected maximum Sharpe needs at least 2 trials")
    if variance_sr < 0.0:
        raise ValueError("variance of Sharpe ratios cannot be negative")
    gamma = EULER_MASCHERONI
    max_z = (1.0 - gamma) * _NORM.inv_cdf(1.0 - 1.0 / n_trials) + gamma * _NORM.inv_cdf(
        1.0 - 1.0 / (n_trials * math.e)
    )
    result = mean_sr + math.sqrt(variance_sr) * max_z
    if not math.isfinite(result):
        raise ValueError("expected maximum Sharpe is not finite")
    return result


def deflated_sharpe_ratio(
    sr: float,
    n_obs: float,
    skew: float,
    kurtosis: float,
    n_trials: int,
    variance_sr: float,
    mean_sr: float = 0.0,
) -> float:
    """DSR: PSR evaluated at the expected maximum Sharpe under multiple testing."""
    sr = _finite_float(sr, "sr")
    n_obs = _finite_float(n_obs, "n_obs")
    sr0 = expected_max_sharpe(n_trials, variance_sr, mean_sr=mean_sr)
    return probabilistic_sharpe_ratio(sr, sr0, n_obs, skew, kurtosis)


def dsr_from_trials(
    trial_returns: Sequence[Sequence[float]],
    selected: int | None = None,
) -> dict[str, float]:
    """DSR of the selected trial (default: highest Sharpe) from aligned series.

    ``trial_returns`` is a sequence of per-trial return series of equal length.
    The variance of Sharpe ratios is the sample variance across trials.
    The trial count is the raw number of supplied series. This function does
    not replace N with an effective trial count based on correlation.
    Sharpe ratios use sample standard deviation (``ddof=1``).
    """
    if len(trial_returns) < 2:
        raise ValueError("DSR from trials needs at least 2 trials")
    series = [_as_floats(row) for row in trial_returns]
    length = len(series[0])
    if any(len(row) != length for row in series):
        raise ValueError("trial return series must have equal length")
    sharpes = [sharpe_ratio(row) for row in series]
    if selected is None:
        selected = max(range(len(sharpes)), key=lambda i: sharpes[i])
    if not 0 <= selected < len(series):
        raise ValueError("selected trial index is out of range")
    chosen = series[selected]
    sr = sharpes[selected]
    _mu, _sigma, skew, kurt = standardized_moments(chosen)
    variance_sr = statistics.variance(sharpes)
    n_trials = len(series)
    sr0 = expected_max_sharpe(n_trials, variance_sr)
    dsr = probabilistic_sharpe_ratio(sr, sr0, length, skew, kurt)
    return {
        "selected": float(selected),
        "sharpe": sr,
        "skew": skew,
        "kurtosis": kurt,
        "n_obs": float(length),
        "n_trials": float(n_trials),
        "variance_sr": variance_sr,
        "sr0": sr0,
        "dsr": dsr,
        "psr": probabilistic_sharpe_ratio(sr, 0.0, length, skew, kurt),
    }


def _column(matrix: Sequence[Sequence[float]], j: int) -> list[float]:
    return [float(row[j]) for row in matrix]


def _rank_ascending(values: Sequence[float]) -> list[float]:
    """Average ranks, 1 = lowest value, N = highest value."""
    n = len(values)
    order = sorted(range(n), key=lambda i: values[i])
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks


def _sharpe_or_zero(returns: Sequence[float]) -> float:
    if len(returns) < 2:
        raise ValueError("CSCV Sharpe needs at least 2 observations in a split")
    return sharpe_ratio(returns)


@dataclass(frozen=True)
class PBOResult:
    """CSCV estimate of the probability of backtest overfitting."""

    pbo: float
    n_combinations: int
    n_overfit: int
    logits: tuple[float, ...]
    n_splits: int
    n_strategies: int
    n_obs: int


def probability_of_backtest_overfitting(
    returns_matrix: Sequence[Sequence[float]],
    n_splits: int = 16,
) -> PBOResult:
    """PBO via combinatorially symmetric cross-validation.

    ``returns_matrix`` is T rows by N columns: each column is one trial's
    synchronous return series. ``n_splits`` is the even block count S.

    Rank 1 is the worst OOS Sharpe and rank N is the best. Relative rank is
    rank / (N + 1). PBO is the share of combinations whose logit is <= 0,
    matching phi = integral of f(lambda) from -inf to 0.

    If T is not divisible by S, the trailing ``T % S`` rows are dropped and
    CSCV runs on the leading ``T - (T % S)`` rows.
    """
    n_splits = _finite_int(n_splits, "n_splits")
    if n_splits < 2 or n_splits % 2 != 0:
        raise ValueError("n_splits must be an even integer >= 2")
    if not returns_matrix:
        raise ValueError("returns matrix is empty")
    n_strategies = len(returns_matrix[0])
    if n_strategies < 2:
        raise ValueError("PBO needs at least 2 strategies")
    matrix = []
    for row in returns_matrix:
        if len(row) != n_strategies:
            raise ValueError("returns matrix rows must have equal length")
        matrix.append(_as_floats(row))
    t_obs = len(matrix)
    usable = t_obs - (t_obs % n_splits)
    block = usable // n_splits if n_splits else 0
    if block < 2:
        raise ValueError("CSCV needs at least 2 observations in each split block")
    matrix = matrix[:usable]
    blocks = [matrix[s * block : (s + 1) * block] for s in range(n_splits)]
    half = n_splits // 2
    logits: list[float] = []
    n_overfit = 0
    for chosen in combinations(range(n_splits), half):
        chosen_set = set(chosen)
        is_rows = [row for s in chosen for row in blocks[s]]
        oos_rows = [row for s in range(n_splits) if s not in chosen_set for row in blocks[s]]
        is_perf = [_sharpe_or_zero(_column(is_rows, j)) for j in range(n_strategies)]
        oos_perf = [_sharpe_or_zero(_column(oos_rows, j)) for j in range(n_strategies)]
        best = max(range(n_strategies), key=lambda j: (is_perf[j], -j))
        oos_ranks = _rank_ascending(oos_perf)
        omega = oos_ranks[best] / (n_strategies + 1.0)
        if not 0.0 < omega < 1.0:
            raise ValueError("relative rank fell outside (0, 1)")
        logit = math.log(omega / (1.0 - omega))
        logits.append(logit)
        if logit <= 0.0:
            n_overfit += 1
    n_comb = len(logits)
    return PBOResult(
        pbo=n_overfit / n_comb,
        n_combinations=n_comb,
        n_overfit=n_overfit,
        logits=tuple(logits),
        n_splits=n_splits,
        n_strategies=n_strategies,
        n_obs=usable,
    )


def _fold_bounds(n_samples: int, n_splits: int) -> list[tuple[int, int]]:
    n_samples = _finite_int(n_samples, "n_samples")
    n_splits = _finite_int(n_splits, "n_splits")
    if n_splits < 2:
        raise ValueError("n_splits must be >= 2")
    if n_samples < n_splits:
        raise ValueError("n_samples must be >= n_splits")
    base, extra = divmod(n_samples, n_splits)
    bounds = []
    start = 0
    for i in range(n_splits):
        size = base + (1 if i < extra else 0)
        bounds.append((start, start + size))
        start += size
    return bounds


class PurgedKFold:
    """Purged K-fold splitter with embargo.

    Observation ``i`` is assumed to start at bar ``i``. ``label_end[i]`` is the
    last bar used by that observation's label (inclusive). Training rows whose
    label window overlaps the test window are purged. After the last test label
    ends, ``embargo`` further training rows are dropped.
    """

    def __init__(
        self,
        n_splits: int = 3,
        label_end: Sequence[int] | None = None,
        embargo: int | None = None,
        embargo_fraction: float = 0.0,
    ) -> None:
        n_splits = _finite_int(n_splits, "n_splits")
        embargo_fraction = _finite_float(embargo_fraction, "embargo_fraction")
        if n_splits < 2:
            raise ValueError("n_splits must be >= 2")
        if embargo_fraction < 0.0 or embargo_fraction >= 1.0:
            raise ValueError("embargo_fraction must be in [0, 1)")
        if embargo is not None:
            embargo = _finite_int(embargo, "embargo")
            if embargo < 0:
                raise ValueError("embargo cannot be negative")
        cleaned_ends = None
        if label_end is not None:
            cleaned_ends = [_finite_int(v, "label_end") for v in label_end]
        self.n_splits = n_splits
        self.label_end = cleaned_ends
        self.embargo = embargo
        self.embargo_fraction = embargo_fraction

    def get_n_splits(self) -> int:
        return self.n_splits

    def split(self, n_samples: int) -> list[tuple[list[int], list[int]]]:
        n_samples = _finite_int(n_samples, "n_samples")
        if self.label_end is None:
            label_end = list(range(n_samples))
        else:
            if len(self.label_end) != n_samples:
                raise ValueError("label_end length must equal n_samples")
            label_end = self.label_end
        for i, end in enumerate(label_end):
            if end < i:
                raise ValueError("label_end[i] cannot be before the observation bar")
            if end >= n_samples:
                raise ValueError("label_end[i] is past the last bar")
        embargo = self.embargo if self.embargo is not None else int(n_samples * self.embargo_fraction)
        folds = []
        for test_start, test_stop in _fold_bounds(n_samples, self.n_splits):
            test_idx = list(range(test_start, test_stop))
            test_label_start = test_start
            test_label_end = max(label_end[i] for i in test_idx)
            train_idx = []
            embargo_until = test_label_end + embargo
            for i in range(n_samples):
                if test_start <= i < test_stop:
                    continue
                label_start = i
                label_stop = label_end[i]
                overlaps = label_start <= test_label_end and test_label_start <= label_stop
                if overlaps:
                    continue
                if i > test_label_end and i <= embargo_until:
                    continue
                train_idx.append(i)
            folds.append((train_idx, test_idx))
        return folds


def purged_kfold_splits(
    n_samples: int,
    n_splits: int,
    label_end: Sequence[int] | None = None,
    embargo: int = 0,
) -> list[tuple[list[int], list[int]]]:
    """Convenience wrapper around :class:`PurgedKFold`."""
    splitter = PurgedKFold(n_splits=n_splits, label_end=label_end, embargo=embargo)
    return splitter.split(n_samples)


def pearson_corr(x: Sequence[float], y: Sequence[float]) -> float:
    xs = _as_floats(x)
    ys = _as_floats(y)
    if len(xs) != len(ys):
        raise ValueError("correlation inputs must have equal length")
    if len(xs) < 2:
        raise ValueError("correlation needs at least 2 observations")
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    num = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
    dx = math.sqrt(sum((a - mx) ** 2 for a in xs))
    dy = math.sqrt(sum((b - my) ** 2 for b in ys))
    if dx == 0.0 or dy == 0.0:
        return 0.0
    return num / (dx * dy)


@dataclass(frozen=True)
class LookaheadReport:
    """Result of a lookahead / leakage check. ``flagged`` is True on a hit."""

    flagged: bool
    reason: str
    details: dict[str, float | int | str]


def check_feature_label_timing(
    feature_times: Sequence[float],
    label_start_times: Sequence[float],
) -> LookaheadReport:
    """Flag any row whose feature timestamp is not strictly before the label start."""
    if len(feature_times) != len(label_start_times):
        raise ValueError("feature and label time series must have equal length")
    if not feature_times:
        raise ValueError("timing series is empty")
    leaks = [
        i
        for i, (ft, lt) in enumerate(zip(feature_times, label_start_times))
        if not (float(ft) < float(lt))
    ]
    if leaks:
        return LookaheadReport(
            flagged=True,
            reason="feature timestamp is not strictly before the label start",
            details={"n_leaks": len(leaks), "first_index": leaks[0]},
        )
    return LookaheadReport(
        flagged=False,
        reason="every feature timestamp is strictly before its label start",
        details={"n_leaks": 0},
    )


def check_lookahead_correlation(
    feature: Sequence[float],
    returns: Sequence[float],
    *,
    threshold: float = 0.95,
) -> LookaheadReport:
    """Flag a feature that is almost a copy of the contemporaneous return.

    A causal feature at bar t may correlate with the next return. A feature that
    already contains the same-bar return is lookahead.
    """
    if not 0.0 < threshold <= 1.0:
        raise ValueError("threshold must be in (0, 1]")
    xs = _as_floats(feature)
    ys = _as_floats(returns)
    if len(xs) != len(ys):
        raise ValueError("feature and returns must have equal length")
    contemporaneous = pearson_corr(xs, ys)
    predictive = pearson_corr(xs[:-1], ys[1:]) if len(xs) > 2 else 0.0
    flagged = abs(contemporaneous) >= threshold
    return LookaheadReport(
        flagged=flagged,
        reason=(
            "feature correlates with the contemporaneous return above the threshold"
            if flagged
            else "contemporaneous correlation is below the threshold"
        ),
        details={
            "contemporaneous_corr": contemporaneous,
            "next_return_corr": predictive,
            "threshold": threshold,
        },
    )


def check_future_shift(
    feature: Sequence[float],
    series: Sequence[float],
    *,
    max_lead: int = 5,
    atol: float = 1e-12,
) -> LookaheadReport:
    """Flag a feature that copies a future value of ``series``."""
    xs = _as_floats(feature)
    ys = _as_floats(series)
    if len(xs) != len(ys):
        raise ValueError("feature and series must have equal length")
    if max_lead < 0:
        raise ValueError("max_lead cannot be negative")
    n = len(xs)
    for lead in range(0, max_lead + 1):
        compared = n - lead
        if compared <= 0:
            break
        matched = all(abs(xs[i] - ys[i + lead]) <= atol for i in range(compared))
        if matched:
            kind = "contemporaneous" if lead == 0 else f"lead-{lead}"
            return LookaheadReport(
                flagged=True,
                reason=f"feature matches the {kind} value of the series",
                details={"lead": lead, "compared": compared},
            )
    return LookaheadReport(
        flagged=False,
        reason="feature does not copy a contemporaneous or future series value",
        details={"max_lead": max_lead},
    )


def check_train_test_duplicates(
    train_rows: Iterable[Sequence[float]],
    test_rows: Iterable[Sequence[float]],
    *,
    atol: float = 1e-12,
) -> LookaheadReport:
    """Flag near-duplicate rows shared by a train split and a test split."""
    train = [tuple(float(v) for v in row) for row in train_rows]
    test = [tuple(float(v) for v in row) for row in test_rows]
    if not train or not test:
        raise ValueError("train and test rows must be non-empty")
    width = len(train[0])
    if any(len(row) != width for row in train) or any(len(row) != width for row in test):
        raise ValueError("all rows must have the same width")

    def _close(a: tuple[float, ...], b: tuple[float, ...]) -> bool:
        return all(abs(x - y) <= atol for x, y in zip(a, b))

    hits = 0
    for test_row in test:
        if any(_close(test_row, train_row) for train_row in train):
            hits += 1
    if hits:
        return LookaheadReport(
            flagged=True,
            reason="duplicate rows appear in both the train split and the test split",
            details={"n_duplicate_test_rows": hits},
        )
    return LookaheadReport(
        flagged=False,
        reason="no duplicate rows across the train and test splits",
        details={"n_duplicate_test_rows": 0},
    )
