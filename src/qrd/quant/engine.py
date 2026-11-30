"""Daily backtest for one risky asset plus cash, from close-to-close returns.

Timing contract (no look-ahead):
- A weight computed from data through the close of day t is traded at the close of
  day t + ``lag`` (lag >= 1), so it first earns the return of day t + lag + 1.
  With only daily closes available, lag = 1 is the conservative equivalent of
  "decide tonight, trade tomorrow".
- Turnover pays ``cost_bps`` of traded notional on the day it is traded.
- Uninvested cash earns the risk-free rate. Weights are clipped to [0, max_weight]
  with max_weight <= 1: no leverage, no shorting (enforced here, not trusted).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

REBALANCE_RULES = ("daily", "weekly", "monthly")


def rebalance_mask(index: pd.DatetimeIndex, rule: str) -> np.ndarray:
    """True on the last trading day of each period, when a new target is decided."""
    if rule not in REBALANCE_RULES:
        raise ValueError(f"Unknown rebalance rule {rule}")
    if rule == "daily":
        return np.ones(len(index), dtype=bool)
    key = index.to_period("W" if rule == "weekly" else "M")
    nxt = np.append(key[1:].to_numpy(), [None])
    return key.to_numpy() != nxt


def simulate(target: pd.Series, mkt: pd.Series, rf: pd.Series, *, lag: int, cost_bps: float,
             rebalance: str, max_weight: float) -> pd.DataFrame:
    """Book returns given target weights decided at each close (NaN = no signal yet)."""
    if lag < 1:
        raise ValueError("Execution lag must be at least one day")
    if not 0 < max_weight <= 1:
        raise ValueError("max_weight must be in (0, 1]")
    decided = target.where(pd.Series(rebalance_mask(target.index, rebalance), index=target.index))
    decided = decided.ffill().fillna(0.0).clip(0.0, max_weight)
    traded = decided.shift(lag).fillna(0.0)          # position held after day t's close
    held = traded.shift(1).fillna(0.0)               # position earning day t's return
    turnover = traded.diff().abs().fillna(traded.abs())
    cost = turnover * cost_bps / 1e4
    ret = held * mkt + (1 - held) * rf - cost
    return pd.DataFrame({"return": ret, "excess": ret - rf, "weight": held, "turnover": turnover,
                         "cost": cost})
