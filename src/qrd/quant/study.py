"""Run a frozen StudySpec: every trial, benchmarks, cost stress, holdout, attribution.

Design fixed here and hashed into each result: next-day-or-later execution, untouched
final holdout, all trials charged to the Deflated Sharpe (prior studies of the same
idea included), exposure-matched benchmark so owning the market is not called skill.
"""
from __future__ import annotations

from datetime import datetime, timezone
import math

import numpy as np
import pandas as pd

from qrd.contracts import StudySpec
from qrd.data.datasets import Dataset
from qrd.hashing import digest
from qrd.quant import engine, strategies
from qrd.quant import validation as v
from qrd.quant.gate import evaluate

FACTORS = ["Mkt-RF", "SMB", "HML", "Mom"]


def _diag(excess: pd.Series) -> dict:
    d = v.diagnostics(excess)
    return {k: (None if isinstance(x, float) and not math.isfinite(x) else float(x)) for k, x in d.items()}


def _monthly_curve(ret: pd.Series) -> dict[str, float]:
    eq = (1 + ret).cumprod().resample("ME").last()
    return {str(k.date()): round(float(x), 5) for k, x in eq.items()}


def run(spec: StudySpec, dataset: Dataset, gate_cfg: dict, prior_trial_sharpes: list[float]) -> dict:
    impl = spec.implementation
    if impl.dataset != dataset.name:
        raise ValueError(f"Spec wants dataset {impl.dataset!r}, got {dataset.name!r}")
    f = dataset.frame.loc[: pd.Timestamp(spec.historical_end)]
    mkt, rf = f["mkt"], f["rf"]
    sim = dict(lag=impl.execution_lag_days, cost_bps=impl.cost_bps, rebalance=impl.rebalance,
               max_weight=impl.max_weight)

    factors = f[[c for c in ("SMB", "HML", "Mom") if c in f]]
    if impl.family == "custom":
        # Agent-written code: one sandbox call for all trials, then the full look-ahead suite on the
        # real data (later rows changed, later rows removed, repeat run) before anything is scored.
        from qrd.quant import custom
        data = custom.frame(mkt, rf, factors)
        targets = dict(zip(impl.trials, custom.run(impl.code, data, list(impl.trials.values()))))
        problems, n_checks = custom.lookahead_problems(impl.code, data, impl.trials, base=targets)
        if problems:
            raise ValueError("look-ahead test failed: " + "; ".join(problems[:3]))
        lookahead = {"checks": n_checks, "method": "custom: 4 cut points, later rows changed and removed, "
                                                   "plus a repeat run"}
    else:
        targets = {name: strategies.weights(impl.family, mkt, params, rf, factors)
                   for name, params in impl.trials.items()}
        # Second line of defence against look-ahead: every trial must ignore future returns.
        cuts = [int(len(f) * q) for q in (0.4, 0.7, 0.9)]
        for name, params in impl.trials.items():
            bad = [c for c in cuts if not perturbation_check(impl.family, params, mkt, c, rf, factors)]
            if bad:
                raise ValueError(f"trial {name} failed the look-ahead test: its signals up to day {bad[0]} "
                                 "change when later returns change")
        lookahead = {"checks": len(cuts) * len(impl.trials), "method": "3 cut points, later returns changed"}
    # Evaluate only once every trial has a live signal that has reached the book.
    ready = max(t.first_valid_index() for t in targets.values() if t.first_valid_index() is not None)
    pos = f.index.get_loc(ready) + impl.execution_lag_days + 1
    start = max(pd.Timestamp(spec.historical_start), f.index[min(pos, len(f) - 1)])
    window = f.index[f.index >= start]
    if len(window) < 252 * 4:
        raise ValueError(f"Only {len(window)} usable days after warm-up; need at least 4 years")
    split = window[int(len(window) * (1 - gate_cfg["holdout_fraction"]))]

    books = {n: engine.simulate(t, mkt, rf, **sim).loc[window] for n, t in targets.items()}
    primary = books[impl.primary]
    stressed = engine.simulate(targets[impl.primary], mkt, rf, **{
        **sim, "cost_bps": impl.cost_bps * gate_cfg["stress_cost_multiplier"]}).loc[window]
    avg_w = float(primary["weight"].mean())
    benches = {
        "buy_and_hold": engine.simulate(pd.Series(1.0, index=f.index), mkt, rf, **sim).loc[window],
        "exposure_matched": engine.simulate(pd.Series(avg_w, index=f.index), mkt, rf, **sim).loc[window],
    }

    ins = {n: b["excess"][b.index < split] for n, b in books.items()}
    out = {n: b["excess"][b.index >= split] for n, b in books.items()}
    trial_srs = [v.moments(s)["sharpe"] for s in ins.values()]
    all_srs = trial_srs + list(prior_trial_sharpes)
    p_in = ins[impl.primary]
    attribution = v.factor_attribution(p_in, f.loc[p_in.index, FACTORS])
    pbo = v.pbo_cscv(pd.DataFrame(ins).dropna())["pbo"] if len(ins) >= 2 else None

    metrics = {
        "dsr": float(v.deflated_sharpe(p_in, all_srs)) if len(all_srs) >= 2 else float(v.probabilistic_sharpe(p_in)),
        "psr_vs_zero": float(v.probabilistic_sharpe(p_in)),
        "trials_charged": len(all_srs), "trials_this_study": len(trial_srs),
        "alpha_t": float(attribution["t"]["alpha"]),
        "alpha_annual": float(attribution["coef"]["alpha"] * 252),
        "stressed_sharpe_annual": _diag(stressed["excess"][stressed.index < split])["sharpe_annual"],
        "holdout_sharpe_annual": _diag(out[impl.primary])["sharpe_annual"],
        "holdout_exposure_matched_sharpe_annual":
            _diag(benches["exposure_matched"]["excess"][benches["exposure_matched"].index >= split])["sharpe_annual"],
        "holdout_years": float((window >= split).sum() / 252),
        "pbo": pbo, "selection": "predeclared", "lookahead_checks": lookahead["checks"],
        "lookahead_method": lookahead["method"],
    }
    gate = evaluate(metrics, gate_cfg)

    publication = None
    if spec.publication_date is not None:
        pub = pd.Timestamp(spec.publication_date)
        ex = primary["excess"]
        before, after = ex[ex.index < pub], ex[ex.index >= pub]
        bh = benches["buy_and_hold"]["excess"]
        publication = {
            "date": str(pub.date()), "note": "diagnostic only, not part of the verdict",
            "before": {**_diag(before), "years": len(before) / 252},
            "after": {**_diag(after), "years": len(after) / 252} if len(after) else None,
            "buy_and_hold_after": _diag(bh[bh.index >= pub]) if len(after) else None}

    design = {"spec_idea": spec.idea_id, "spec_version": spec.version, "dataset": dataset.name,
              "dataset_mode": dataset.mode, "dataset_sha256": dataset.sha256,
              "window": [str(window[0].date()), str(window[-1].date())],
              "holdout_start": str(split.date()), "execution": f"trade at close t+{impl.execution_lag_days}",
              "cost_bps": impl.cost_bps, "stress_cost_bps": impl.cost_bps * gate_cfg["stress_cost_multiplier"],
              "rebalance": impl.rebalance, "max_weight": impl.max_weight, "primary": impl.primary,
              "trials": impl.trials, "gate_version": gate_cfg["version"]}
    if impl.code is not None:
        from qrd.quant.custom import code_sha256
        design["code_sha256"] = code_sha256(impl.code)
    return {
        "format": "qrd-study-v1", "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "design": design, "design_sha256": digest(design),
        "verdict": gate["verdict"], "reasons": gate["reasons"], "checks": gate["checks"],
        "metrics": metrics, "attribution": attribution,
        "trials": [{"name": n, "params": impl.trials[n], "is_primary": n == impl.primary,
                    "sharpe_per_period": float(s),
                    "in_sample": _diag(ins[n]), "holdout": _diag(out[n])}
                   for n, s in zip(ins, trial_srs)],
        "benchmarks": {n: {"in_sample": _diag(b["excess"][b.index < split]),
                           "holdout": _diag(b["excess"][b.index >= split])} for n, b in benches.items()},
        "avg_weight": avg_w, "publication_split": publication,
        "annual_turnover": float(primary["turnover"].sum() / (len(window) / 252)),
        "curves": {"primary": _monthly_curve(primary["return"]),
                   "buy_and_hold": _monthly_curve(benches["buy_and_hold"]["return"]),
                   "exposure_matched": _monthly_curve(benches["exposure_matched"]["return"]),
                   # month-end weight actually held by the primary trial (for charts and videos)
                   "primary_weight": {str(k.date()): round(float(x), 4) for k, x in
                                      primary["weight"].resample("ME").last().items()}},
    }


def perturbation_check(family: str, params: dict, mkt: pd.Series, cut: int,
                       rf: pd.Series | None = None, factors: pd.DataFrame | None = None) -> bool:
    """Signals decided at or before day ``cut`` must not change when later returns change.

    Later returns are negated and tripled, so any dependence on them shows up. The
    engine's own lag (tested separately) then keeps positions a further day behind.
    """
    base = strategies.weights(family, mkt, params, rf, factors)
    shocked = mkt.copy()
    shocked.iloc[cut + 1:] = -3 * mkt.iloc[cut + 1:]
    f_shocked = None
    if factors is not None:
        f_shocked = factors.copy()
        f_shocked.iloc[cut + 1:] = -3 * factors.iloc[cut + 1:]
    alt = strategies.weights(family, shocked, params, rf, f_shocked)
    a, b = base.iloc[: cut + 1].to_numpy(), alt.iloc[: cut + 1].to_numpy()
    return bool(np.array_equal(np.isnan(a), np.isnan(b)) and np.allclose(a[~np.isnan(a)], b[~np.isnan(b)]))
