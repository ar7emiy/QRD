"""Strategy families the engine supports. Each maps parameters to target weights
computed from returns observed up to and including each day (never later).

Parameters are validated here, so a spec cannot smuggle in unsupported behaviour.
"""
from __future__ import annotations

from typing import Any, Callable

import numpy as np
import pandas as pd

TRADING_DAYS = 252


def _int(params: dict, key: str, lo: int, hi: int, default: int | None = None) -> int:
    v = params.get(key, default)
    if v is None or not isinstance(v, (int, float)) or int(v) != v or not lo <= int(v) <= hi:
        raise ValueError(f"{key} must be an integer in [{lo}, {hi}], got {v!r}")
    return int(v)


def volatility_managed(mkt: pd.Series, params: dict) -> pd.Series:
    """Scale exposure down when recent volatility is high. Inspired by Moreira and Muir (2017),
    but NOT a replication: they scale by inverse variance with leverage; this scales by inverse
    volatility, capped at 1 (no leverage), so it reacts less strongly to volatility spikes.

    weight_t = min(1, target_t / realized_vol_t), where realized_vol_t uses the last
    ``lookback_days`` returns and target_t is the expanding median of realized vol
    up to day t (at least ``min_history_days`` of history). No full-sample statistic
    is used, so the rule is implementable in real time.
    """
    lookback = _int(params, "lookback_days", 5, 252)
    min_hist = _int(params, "min_history_days", 252, 2520, 504)
    rv = mkt.rolling(lookback, min_periods=lookback).std() * np.sqrt(TRADING_DAYS)
    target = rv.expanding(min_periods=min_hist).median()
    w = (target / rv).clip(upper=1.0)
    return w.where(target.notna() & rv.notna())


def time_series_momentum(mkt: pd.Series, params: dict) -> pd.Series:
    """Hold the market when its trailing return is positive, else cash."""
    lookback = _int(params, "lookback_days", 20, 504)
    trailing = (1 + mkt).rolling(lookback, min_periods=lookback).apply(np.prod, raw=True) - 1
    return (trailing > 0).astype(float).where(trailing.notna())


def composite(mkt: pd.Series, params: dict, rf: pd.Series | None = None,
              factors: pd.DataFrame | None = None) -> pd.Series:
    """A strategy written as a program of building blocks (see qrd.quant.blocks)."""
    from qrd.quant import blocks
    if set(params) != {"program"}:
        raise ValueError("composite trials take exactly one parameter: program")
    if rf is None:
        rf = pd.Series(0.0, index=mkt.index)
    return blocks.evaluate(params["program"], mkt, rf, factors)


def buy_and_hold(mkt: pd.Series, params: dict) -> pd.Series:
    if params:
        raise ValueError("buy_and_hold takes no parameters")
    return pd.Series(1.0, index=mkt.index)


FAMILIES: dict[str, Callable[[pd.Series, dict], pd.Series]] = {
    "volatility_managed": volatility_managed,
    "time_series_momentum": time_series_momentum,
    "buy_and_hold": buy_and_hold,
    "composite": composite,
}

FAMILY_DOCS: dict[str, dict[str, Any]] = {
    "volatility_managed": {
        "doc": volatility_managed.__doc__.strip(),
        "params": {"lookback_days": "int 5-252", "min_history_days": "int 252-2520, default 504"},
        "warmup_days": "min_history_days + lookback_days"},
    "time_series_momentum": {
        "doc": time_series_momentum.__doc__.strip(),
        "params": {"lookback_days": "int 20-504"}, "warmup_days": "lookback_days"},
    "buy_and_hold": {"doc": buy_and_hold.__doc__ or "Always fully invested.", "params": {},
                     "warmup_days": "0"},
    "composite": {"doc": "Write the rule as a program of building blocks when no fixed family "
                         "matches the paper. Use the fixed families when one matches exactly.",
                  "params": {"program": "object of node_name: [op, args...]; see building_blocks"},
                  "warmup_days": "whatever the program's windows need; data from 1926 is available"},
    "custom": {"doc": "Last resort: write the rule as a Python function in implementation.code, only when "
                      "neither a fixed family nor a building-block program can express it (for example a "
                      "feedback rule whose state depends on its own past weights, or a model refitted on "
                      "past data). The code runs in an isolated sandbox, must pass look-ahead tests, and "
                      "is not backtested until the owner has read and approved it.",
               "params": {"(any)": "each trial's params are passed to weights(data, params) unchanged"},
               "warmup_days": "whatever the code needs; data from 1926 is available",
               "contract": None},   # filled below from qrd.quant.custom.CONTRACT
}


def _custom_contract() -> str:
    from qrd.quant.custom import CONTRACT
    return CONTRACT


FAMILY_DOCS["custom"]["contract"] = _custom_contract()


def weights(family: str, mkt: pd.Series, params: dict, rf: pd.Series | None = None,
            factors: pd.DataFrame | None = None, code: str | None = None) -> pd.Series:
    if family == "custom":
        from qrd.quant import custom
        if code is None:
            raise ValueError("family custom needs implementation.code")
        return custom.run(code, custom.frame(mkt, rf, factors), [params])[0]
    if family not in FAMILIES:
        raise ValueError(f"Unknown family {family!r}")
    if family == "composite":
        return composite(mkt, params, rf, factors)
    return FAMILIES[family](mkt, params)


def trial_problems(family: str, trials: dict, code: str | None = None) -> list[str]:
    """Run every trial on synthetic data. A spec whose rules cannot run is never frozen.

    Used by the backtest server's validate_spec tool and by the desk's own code check, so the
    spec that gets frozen is checked even if the writer changed it after validating. Agent-written
    code also gets the full look-ahead and determinism tests here, before anyone reviews it.
    """
    from qrd.data import datasets
    if family == "custom":
        return custom_problems(code, trials, datasets.synthetic_market(years=40))[0]
    probe = datasets.synthetic_market(years=40 if family == "composite" else 3)
    problems = []
    for name, params in trials.items():
        try:
            w = weights(family, probe["mkt"], params, probe["rf"], probe[["SMB", "HML", "Mom"]])
        except ValueError as e:
            problems.append(f"trial {name}: {e}")
            continue
        if family == "composite" and w.notna().sum() == 0:
            problems.append(f"trial {name}: the program never produces a weight on 40 years of test data")
    return problems


def custom_problems(code: str | None, trials: dict, probe: pd.DataFrame) -> tuple[list[str], int]:
    """Code rules, a run of every trial, then the look-ahead tests, all in the sandbox."""
    from qrd.quant import custom
    if code is None:
        return ["family custom needs implementation.code"], 0
    rules = custom.check_code(code)
    if rules:
        return [f"code: {p}" for p in rules], 0
    data = custom.frame(probe["mkt"], probe["rf"], probe[["SMB", "HML", "Mom"]])
    try:
        base = dict(zip(trials, custom.run(code, data, list(trials.values()))))
    except custom.CodeError as e:
        return [f"code: {e}"], 0
    empty = [n for n, w in base.items() if w.notna().sum() == 0]
    if empty:
        return [f"trial {n}: the code never produces a weight on 40 years of test data" for n in empty], 0
    try:
        problems, checks = custom.lookahead_problems(code, data, trials, base=base)
    except custom.CodeError as e:
        return [f"code (look-ahead test run): {e}"], 0
    return problems, checks
