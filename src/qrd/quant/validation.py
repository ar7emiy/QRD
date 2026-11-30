"""Copied from the author's private research code.

Strategy validation statistics. Pure functions, no I/O.

Inputs are per-period *excess* returns (strategy return minus the cash rate). Sharpe
ratios are per period unless a name says ``annual``. References:
- PSR, MinTRL: Bailey & López de Prado (2012), "The Sharpe Ratio Efficient Frontier".
- DSR: Bailey & López de Prado (2014), "The Deflated Sharpe Ratio".
- PBO/CSCV: Bailey, Borwein, López de Prado & Zhu (2017).
- Purged/embargoed folds: López de Prado (2018), ch. 7.
- Stationary bootstrap: Politis & Romano (1994). HAC errors: Newey & West (1987).
- CUSUM: Page (1954).
"""
from __future__ import annotations

from itertools import combinations
import math
from statistics import NormalDist

import numpy as np
import pandas as pd

NORMAL = NormalDist()
EULER_GAMMA = 0.5772156649015329


def _clean(returns) -> np.ndarray:
    r = np.asarray(returns, dtype=float).ravel()
    r = r[np.isfinite(r)]
    if len(r) < 3:
        raise ValueError("At least three finite returns are required")
    return r


def moments(returns) -> dict:
    """Sample Sharpe plus population skew and (non-excess) kurtosis; normal kurtosis = 3."""
    r = _clean(returns)
    mu, sd = r.mean(), r.std(ddof=1)
    if sd == 0:
        raise ValueError("Zero-variance return series")
    c = r - mu
    m2 = (c**2).mean()
    return {"n": len(r), "mean": mu, "sd": sd, "sharpe": mu / sd,
            "skew": (c**3).mean() / m2**1.5, "kurtosis": (c**4).mean() / m2**2}


def _sr_scale(m: dict) -> float:
    return math.sqrt(max(1 - m["skew"] * m["sharpe"] + (m["kurtosis"] - 1) / 4 * m["sharpe"]**2, 1e-12))


def probabilistic_sharpe(returns, benchmark_sr: float = 0.0) -> float:
    """P(true per-period SR > benchmark), adjusted for sample length, skew and kurtosis."""
    m = moments(returns)
    return NORMAL.cdf((m["sharpe"] - benchmark_sr) * math.sqrt(m["n"] - 1) / _sr_scale(m))


def expected_max_sharpe(trial_sharpes) -> float:
    """Expected maximum per-period SR among N unskilled trials with the observed dispersion."""
    srs = np.asarray(trial_sharpes, dtype=float)
    n = len(srs)
    if n < 2:
        return 0.0
    spread = srs.std(ddof=1)
    return spread * ((1 - EULER_GAMMA) * NORMAL.inv_cdf(1 - 1 / n)
                     + EULER_GAMMA * NORMAL.inv_cdf(1 - 1 / (n * math.e)))


def deflated_sharpe(returns, trial_sharpes) -> float:
    """PSR against the best SR expected by luck given every trial run (selected one included)."""
    return probabilistic_sharpe(returns, expected_max_sharpe(trial_sharpes))


def min_track_record(returns, benchmark_sr: float = 0.0, confidence: float = 0.95) -> float:
    """Periods of this return process needed to reject SR <= benchmark at ``confidence``."""
    m = moments(returns)
    if m["sharpe"] <= benchmark_sr:
        return math.inf
    z = NORMAL.inv_cdf(confidence)
    return 1 + _sr_scale(m)**2 * (z / (m["sharpe"] - benchmark_sr))**2


def pbo_cscv(trials, blocks: int = 16) -> dict:
    """Probability of backtest overfitting by combinatorially symmetric cross-validation.

    ``trials`` is a T×N matrix of per-period returns, one column per configuration tried.
    For each half/half block split, the in-sample best configuration's out-of-sample
    relative rank ω gives logit λ = ln(ω/(1-ω)); PBO is the share of splits with λ <= 0.
    """
    m = np.asarray(trials, dtype=float)
    if m.ndim != 2 or m.shape[1] < 2 or blocks % 2 or blocks < 4:
        raise ValueError("Need a T×N matrix with N >= 2 and an even block count >= 4")
    t, n = m.shape
    usable = (t // blocks) * blocks
    if usable < blocks * 2:
        raise ValueError("Too few periods for the requested block count")
    parts = m[t - usable:].reshape(blocks, usable // blocks, n)
    sums, squares = parts.sum(axis=1), (parts**2).sum(axis=1)
    rows = usable // blocks
    total_s, total_q = sums.sum(axis=0), squares.sum(axis=0)

    def sharpe(s, q, k):
        mean = s / k
        var = (q - k * mean**2) / (k - 1)
        return mean / np.sqrt(np.maximum(var, 1e-18))

    logits = []
    for chosen in combinations(range(blocks), blocks // 2):
        idx = list(chosen)
        k = rows * len(idx)
        s_in, q_in = sums[idx].sum(axis=0), squares[idx].sum(axis=0)
        perf_in = sharpe(s_in, q_in, k)
        perf_out = sharpe(total_s - s_in, total_q - q_in, rows * blocks - k)
        best = int(np.argmax(perf_in))
        rank = 1 + np.sum(perf_out < perf_out[best]) + 0.5 * (np.sum(perf_out == perf_out[best]) - 1)
        omega = rank / (n + 1)
        logits.append(math.log(omega / (1 - omega)))
    logits = np.array(logits)
    return {"pbo": float(np.mean(logits <= 0)), "splits": len(logits),
            "median_logit": float(np.median(logits))}


def purged_kfold(n: int, folds: int, purge: int = 0, embargo: int = 0):
    """Chronological folds; training drops ``purge`` periods before and ``embargo`` after each test fold."""
    if folds < 2 or n < folds:
        raise ValueError("Need at least two folds and one observation per fold")
    bounds = np.linspace(0, n, folds + 1, dtype=int)
    for start, end in zip(bounds[:-1], bounds[1:]):
        test = np.arange(start, end)
        keep = np.ones(n, dtype=bool)
        keep[max(0, start - purge):min(n, end + embargo)] = False
        yield np.flatnonzero(keep), test


# --- risk and path diagnostics ---------------------------------------------

def drawdown_series(returns) -> np.ndarray:
    equity = np.cumprod(1 + _clean(returns))
    return 1 - equity / np.maximum.accumulate(equity)


def max_drawdown(returns) -> float:
    return float(drawdown_series(returns).max())


def cdar(returns, alpha: float = 0.95) -> float:
    """Conditional drawdown at risk: mean of the worst (1-alpha) share of drawdowns."""
    dd = np.sort(drawdown_series(returns))
    tail = dd[int(math.floor(alpha * len(dd))):]
    return float(tail.mean())


def diagnostics(returns, periods_per_year: int = 252) -> dict:
    r = _clean(returns)
    m = moments(r)
    downside = np.sqrt(np.mean(np.minimum(r, 0)**2))
    years = len(r) / periods_per_year
    cagr = float(np.prod(1 + r) ** (1 / years) - 1)
    mdd = max_drawdown(r)
    dd = drawdown_series(r)
    losses = -r[r < 0].sum()
    return {"sharpe_annual": m["sharpe"] * math.sqrt(periods_per_year),
            "sortino_annual": (m["mean"] / downside * math.sqrt(periods_per_year)) if downside else math.inf,
            "cagr": cagr, "vol_annual": m["sd"] * math.sqrt(periods_per_year),
            "max_drawdown": mdd, "calmar": cagr / mdd if mdd else math.inf,
            "cdar_95": cdar(r), "ulcer": float(np.sqrt(np.mean(dd**2))),
            "omega": float(r[r > 0].sum() / losses) if losses else math.inf,
            "skew": m["skew"], "kurtosis": m["kurtosis"], "periods": m["n"]}


def stationary_bootstrap_drawdowns(returns, horizon: int, paths: int = 2000, mean_block: int = 20,
                                   target_vol: float | None = None, periods_per_year: int = 252,
                                   seed: int = 0) -> np.ndarray:
    """Maximum drawdowns of resampled paths, preserving short-range dependence."""
    r = _clean(returns)
    if target_vol is not None:
        r = r * target_vol / (r.std(ddof=1) * math.sqrt(periods_per_year))
    rng = np.random.default_rng(seed)
    n = len(r)
    idx = rng.integers(0, n, paths)
    equity, peak, worst = np.ones(paths), np.ones(paths), np.zeros(paths)
    for _ in range(horizon):
        equity *= 1 + r[idx]
        peak = np.maximum(peak, equity)
        worst = np.maximum(worst, 1 - equity / peak)
        restart = rng.random(paths) < 1 / mean_block
        idx = np.where(restart, rng.integers(0, n, paths), (idx + 1) % n)
    return worst


def drawdown_limit(returns, horizon: int, quantile: float = 0.99, **kwargs) -> float:
    """Suspension threshold: the ``quantile`` of bootstrapped max drawdown over ``horizon``."""
    return float(np.quantile(stationary_bootstrap_drawdowns(returns, horizon, **kwargs), quantile))


def factor_attribution(returns, factors: pd.DataFrame, lags: int | None = None) -> dict:
    """OLS of excess returns on factor returns with Newey–West (Bartlett) standard errors."""
    data = pd.concat([pd.Series(returns, name="_r"), factors], axis=1, join="inner").dropna()
    y = data.pop("_r").to_numpy()
    x = np.column_stack([np.ones(len(y)), data.to_numpy()])
    t, k = x.shape
    if t <= k + 2:
        raise ValueError("Too few aligned observations for attribution")
    lags = int(math.floor(4 * (t / 100) ** (2 / 9))) if lags is None else lags
    beta, *_ = np.linalg.lstsq(x, y, rcond=None)
    e = y - x @ beta
    xe = x * e[:, None]
    s = xe.T @ xe
    for lag in range(1, lags + 1):
        w = 1 - lag / (lags + 1)
        g = xe[lag:].T @ xe[:-lag]
        s += w * (g + g.T)
    inv = np.linalg.inv(x.T @ x)
    se = np.sqrt(np.diag(inv @ s @ inv))
    names = ["alpha", *data.columns]
    r2 = 1 - (e**2).sum() / ((y - y.mean())**2).sum()
    return {"coef": dict(zip(names, beta.tolist())), "t": dict(zip(names, (beta / se).tolist())),
            "r2": float(r2), "observations": t, "hac_lags": lags}


def cusum_arl0(k: float, h: float) -> float:
    """Siegmund's approximation of the in-control average run length (periods to false alarm)."""
    b = 2 * k * (h + 1.166)
    return (math.exp(b) - b - 1) / (2 * k * k)


def cusum_threshold(k: float, arl0: float) -> float:
    """Decision threshold h giving the requested in-control average run length."""
    lo, hi = 0.0, 1.0
    while cusum_arl0(k, hi) < arl0:
        hi *= 2
    for _ in range(100):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if cusum_arl0(k, mid) < arl0 else (lo, mid)
    return hi


def cusum_degradation(returns, expected_mean: float, sigma: float, degraded_mean: float = 0.0,
                      arl0: float = 2520) -> dict:
    """One-sided lower CUSUM: alarm when evidence favours ``degraded_mean`` over ``expected_mean``.

    Reference value k = δ/2 for the standardized shift δ = (expected - degraded)/σ; the
    threshold is set so a healthy process false-alarms once per ``arl0`` periods on
    average (default ≈ 10 years of daily data). Small daily Sharpe shifts take a long
    time to detect; that is a property of the data (cf. MinTRL), not of the test.
    """
    if sigma <= 0 or degraded_mean >= expected_mean:
        raise ValueError("Need positive sigma and a degraded mean below the expected mean")
    r = _clean(returns)
    k = (expected_mean - degraded_mean) / sigma / 2
    h = cusum_threshold(k, arl0)
    z = (r - expected_mean) / sigma
    s, path, alarm = 0.0, [], None
    for i, zi in enumerate(z):
        s = max(0.0, s - zi - k)
        path.append(s)
        if alarm is None and s > h:
            alarm = i
    return {"alarm_index": alarm, "statistic": s, "threshold": h, "k": k, "arl0": arl0,
            "path": np.array(path)}


# --- validation gate -----------------------------------------

THRESHOLDS = {"min_dsr": 0.95, "max_pbo": 0.20, "min_alpha_t": 2.0}


def validation_report(returns, trials: pd.DataFrame, stressed_returns, holdout_returns,
                      factors: pd.DataFrame | None = None, periods_per_year: int = 252,
                      thresholds: dict | None = None, selection: str = "in_sample_best") -> dict:
    """Everything the ``implemented → validated`` transition checks. ``trials`` holds every
    configuration tried (the selected one included), aligned by period.

    PBO measures a *selection procedure*. It gates only when the primary was chosen by
    in-sample performance; a primary fixed at registration has no selection step to
    overfit, and the search is still charged through the Deflated Sharpe."""
    if selection not in ("in_sample_best", "predeclared"):
        raise ValueError("selection must be in_sample_best or predeclared")
    limits = {**THRESHOLDS, **(thresholds or {})}
    trial_srs = [moments(trials[c])["sharpe"] for c in trials.columns]
    report = {"periods_per_year": periods_per_year, "trials": len(trial_srs),
              "diagnostics": diagnostics(returns, periods_per_year),
              "psr_vs_zero": probabilistic_sharpe(returns),
              "dsr": deflated_sharpe(returns, trial_srs),
              "min_track_record_years": min_track_record(returns) / periods_per_year,
              "stressed_sharpe_annual": diagnostics(stressed_returns, periods_per_year)["sharpe_annual"],
              "holdout_sharpe_annual": diagnostics(holdout_returns, periods_per_year)["sharpe_annual"],
              "pbo": pbo_cscv(trials.dropna())["pbo"] if trials.shape[1] >= 2 else None,
              "attribution": factor_attribution(returns, factors) if factors is not None else None,
              "thresholds": limits, "selection": selection}
    failures = []
    if report["dsr"] < limits["min_dsr"]:
        failures.append(f"Deflated Sharpe {report['dsr']:.3f} < {limits['min_dsr']}")
    if selection == "in_sample_best" and report["pbo"] is not None and report["pbo"] > limits["max_pbo"]:
        failures.append(f"PBO {report['pbo']:.2f} > {limits['max_pbo']}")
    if report["stressed_sharpe_annual"] <= 0:
        failures.append("Non-positive Sharpe under stressed costs")
    if report["holdout_sharpe_annual"] <= 0:
        failures.append("Non-positive Sharpe on untouched holdout")
    if report["attribution"] is None:
        failures.append("No factor attribution supplied")
    elif report["attribution"]["t"]["alpha"] < limits["min_alpha_t"]:
        failures.append(f"Factor-adjusted alpha t {report['attribution']['t']['alpha']:.2f} < {limits['min_alpha_t']}")
    report["passed"], report["failures"] = not failures, failures
    return report
