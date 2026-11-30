"""Building blocks: a strategy written as a small program of backward-looking operations.

A program is an ordered mapping ``{node_name: [op, arg1, arg2, ...]}``. An argument is the name of
an input (``mkt``, ``rf``, ``mkt_excess``) or an earlier node, or a number. The node named
``weight`` is the target weight. Programs are data, not code: the Spec Writer composes them, the
spec hash freezes them, and only the operations below can run.

Every operation looks backward only (trailing windows, expanding statistics, lags of at least one
step), so a program decides each day's weight from data up to that day. The look-ahead test still
runs on every program before a study, as a second line of defence.

Two time grids exist: daily (``D``, one value per trading day) and monthly (``M``, one value per
month, stamped on the month's last trading day). ``monthly_return`` moves daily to monthly,
``to_daily`` moves back. Arithmetic needs both sides on the same grid. A monthly ``weight`` is
carried forward to daily automatically, so it applies from the month-end close it was decided at.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

import numpy as np
import pandas as pd

INPUTS = ("mkt", "rf", "mkt_excess", "smb", "hml", "mom",
          "trading_day_of_month", "trading_days_left_in_month", "month_of_year", "day_of_week")
FACTOR_INPUTS = {"smb": "SMB", "hml": "HML", "mom": "Mom"}


def _calendar(index: pd.DatetimeIndex) -> dict[str, pd.Series]:
    """Calendar inputs. They use the trading calendar, which is published in advance."""
    month = index.to_period("M")
    pos = pd.Series(1, index=index).groupby(month).cumsum()
    size = pd.Series(1, index=index).groupby(month).transform("sum")
    return {"trading_day_of_month": pos.astype(float),
            "trading_days_left_in_month": (size - pos).astype(float),
            "month_of_year": pd.Series(index.month, index=index, dtype=float),
            "day_of_week": pd.Series(index.day_of_week, index=index, dtype=float)}
MAX_NODES = 60
MAX_WINDOW = {"D": 2520, "M": 240}       # ten years either way


@dataclass(frozen=True)
class Op:
    args: str            # one letter per argument: s = series, x = series or number, n = int, f = number
    doc: str
    grid: str = "same"   # "same", "D->M" or "M->D"


OPS: dict[str, Op] = {
    "monthly_return": Op("s", "Compound a daily return series into monthly returns.", "D->M"),
    "to_daily": Op("s", "Carry a monthly series forward to every trading day.", "M->D"),
    "trailing_mean": Op("sn", "Mean of the last n values, including the current one."),
    "trailing_sum": Op("sn", "Sum of the last n values."),
    "trailing_std": Op("sn", "Standard deviation of the last n values."),
    "trailing_compound": Op("sn", "Compounded return of the last n returns: prod(1+r) - 1."),
    "expanding_mean": Op("sn", "Mean of all values so far; empty until n values exist."),
    "expanding_median": Op("sn", "Median of all values so far; empty until n values exist."),
    "lag": Op("sn", "The value n steps earlier (n >= 1)."),
    "conditional_mean": Op("ssnn",
                           "conditional_mean(x, cond, power, min_n): mean of x**power over all "
                           "steps so far where cond is 1; empty until cond has been 1 min_n times. "
                           "power is 1 or 2."),
    "share": Op("sn", "Fraction of steps so far where the 0/1 series is 1; empty before n steps."),
    "hold_every": Op("sn", "Keep the value only every n steps from its first value, carry it "
                           "forward in between (for estimates refreshed periodically)."),
    "add": Op("xx", "a + b"), "sub": Op("xx", "a - b"), "mul": Op("xx", "a * b"),
    "div": Op("xx", "a / b; empty where b is 0."),
    "neg": Op("s", "-a"), "abs": Op("s", "|a|"), "sqrt": Op("s", "square root; empty below 0."),
    "minimum": Op("xx", "smaller of a and b"), "maximum": Op("xx", "larger of a and b"),
    "clip": Op("sff", "clip(a, lo, hi)"),
    "gt": Op("xx", "1 if a > b else 0"), "ge": Op("xx", "1 if a >= b else 0"),
    "lt": Op("xx", "1 if a < b else 0"), "le": Op("xx", "1 if a <= b else 0"),
    "and": Op("ss", "1 if both are 1"), "or": Op("ss", "1 if either is 1"), "not": Op("s", "1 - a"),
    "where": Op("sxx", "where(cond, a, b): a where cond is 1, else b"),
}


class ProgramError(ValueError):
    pass


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v)


def _monthly_return(x: pd.Series) -> pd.Series:
    x = x.dropna()
    grouped = (1 + x).groupby(x.index.to_period("M"))
    out = grouped.prod() - 1
    out.index = grouped.apply(lambda g: g.index[-1]).to_numpy()
    return out.astype(float)


def _carry_to_daily(monthly: pd.Series, index: pd.DatetimeIndex) -> pd.Series:
    """Each month-end value (empty included) holds until the next month end."""
    sentinel = 1e300
    return monthly.fillna(sentinel).reindex(index).ffill().replace(sentinel, np.nan)


def _both_valid(*xs: Any) -> pd.Series | None:
    mask = None
    for x in xs:
        if isinstance(x, pd.Series):
            m = x.notna()
            mask = m if mask is None else (mask & m)
    return mask


def _cmp(fn: Callable) -> Callable:
    def run(a, b):
        out = fn(a, b).astype(float)
        mask = _both_valid(a, b)
        return out.where(mask) if mask is not None else out
    return run


def _hold_every(x: pd.Series, n: int) -> pd.Series:
    first = x.first_valid_index()
    out = pd.Series(np.nan, index=x.index)
    if first is None:
        return out
    k0 = x.index.get_loc(first)
    keep = x.index[k0::n]
    out.loc[keep] = x.loc[keep]
    return out.ffill()


def _conditional_mean(x: pd.Series, cond: pd.Series, power: int, min_n: int) -> pd.Series:
    hit = (cond > 0.5) & cond.notna() & x.notna()
    vals = (x ** power).where(hit, 0.0)
    count = hit.astype(float).cumsum()
    return (vals.cumsum() / count).where(count >= min_n)


def _apply(op: str, a: list[Any]) -> pd.Series:
    if op == "monthly_return":
        return _monthly_return(a[0])
    if op == "trailing_mean":
        return a[0].rolling(a[1], min_periods=a[1]).mean()
    if op == "trailing_sum":
        return a[0].rolling(a[1], min_periods=a[1]).sum()
    if op == "trailing_std":
        return a[0].rolling(a[1], min_periods=a[1]).std()
    if op == "trailing_compound":
        return (1 + a[0]).rolling(a[1], min_periods=a[1]).apply(np.prod, raw=True) - 1
    if op == "expanding_mean":
        return a[0].expanding(min_periods=a[1]).mean()
    if op == "expanding_median":
        return a[0].expanding(min_periods=a[1]).median()
    if op == "lag":
        return a[0].shift(a[1])
    if op == "conditional_mean":
        if a[2] not in (1, 2):
            raise ProgramError("conditional_mean power must be 1 or 2")
        return _conditional_mean(a[0], a[1], a[2], a[3])
    if op == "share":
        valid = a[0].notna()
        count = valid.astype(float).cumsum()
        return ((a[0] > 0.5) & valid).astype(float).cumsum().div(count).where(count >= a[1])
    if op == "hold_every":
        return _hold_every(a[0], a[1])
    if op == "add":
        return a[0] + a[1]
    if op == "sub":
        return a[0] - a[1]
    if op == "mul":
        return a[0] * a[1]
    if op == "div":
        b = a[1].where(a[1] != 0) if isinstance(a[1], pd.Series) else (np.nan if a[1] == 0 else a[1])
        return a[0] / b
    if op == "neg":
        return -a[0]
    if op == "abs":
        return a[0].abs()
    if op == "sqrt":
        return np.sqrt(a[0].where(a[0] >= 0))
    if op in ("minimum", "maximum"):
        s = a[0] if isinstance(a[0], pd.Series) else a[1]
        other = a[1] if s is a[0] else a[0]
        res = s.clip(upper=other) if op == "minimum" else s.clip(lower=other)
        mask = _both_valid(a[0], a[1])
        return res.where(mask)
    if op == "clip":
        if a[1] > a[2]:
            raise ProgramError("clip needs lo <= hi")
        return a[0].clip(a[1], a[2])
    if op in ("gt", "ge", "lt", "le"):
        fn = {"gt": lambda p, q: p > q, "ge": lambda p, q: p >= q,
              "lt": lambda p, q: p < q, "le": lambda p, q: p <= q}[op]
        return _cmp(fn)(a[0], a[1])
    if op in ("and", "or"):
        p, q = a[0] > 0.5, a[1] > 0.5
        out = (p & q) if op == "and" else (p | q)
        return out.astype(float).where(_both_valid(a[0], a[1]))
    if op == "not":
        return (1.0 - (a[0] > 0.5).astype(float)).where(a[0].notna())
    if op == "where":
        cond = a[0]
        yes = a[1] if isinstance(a[1], pd.Series) else pd.Series(float(a[1]), index=cond.index)
        no = a[2] if isinstance(a[2], pd.Series) else pd.Series(float(a[2]), index=cond.index)
        return yes.where(cond > 0.5, no).where(cond.notna())
    raise ProgramError(f"unknown op {op!r}")      # pragma: no cover  (checked before)


def _dependency_order(program: dict[str, list]) -> list[tuple[str, list]]:
    """Nodes in an order where every node comes after the nodes it uses.

    Key order cannot be trusted: frozen specs are stored as canonical JSON with sorted keys, so a
    program comes back alphabetised. (The first live research run froze two programs that then failed
    in the backtest for exactly this reason.) Ties keep the written order; cycles are an error.
    """
    names = list(program)
    deps = {n: {a for a in (program[n][1:] if isinstance(program[n], list) else [])
                if isinstance(a, str) and a in program and a != n} for n in names}
    for n in names:
        node = program[n]
        if isinstance(node, list) and any(isinstance(a, str) and a == n for a in node[1:]):
            raise ProgramError(f"node {n!r} uses itself")
    done: list[str] = []
    remaining = list(names)
    while remaining:
        ready = [n for n in remaining if deps[n] <= set(done)]
        if not ready:
            raise ProgramError(f"nodes depend on each other in a cycle: {sorted(remaining)}")
        for n in ready:
            done.append(n)
            remaining.remove(n)
    return [(n, program[n]) for n in done]


def evaluate(program: dict[str, list], mkt: pd.Series, rf: pd.Series,
             factors: pd.DataFrame | None = None) -> pd.Series:
    """Run a program on daily data and return the daily target weight."""
    if not isinstance(program, dict) or not program:
        raise ProgramError("program must be a non-empty object of node_name: [op, args...]")
    if len(program) > MAX_NODES:
        raise ProgramError(f"program has {len(program)} nodes; at most {MAX_NODES}")
    if "weight" not in program:
        raise ProgramError("program needs a node named 'weight'")
    env: dict[str, pd.Series] = {"mkt": mkt.astype(float), "rf": rf.astype(float),
                                 "mkt_excess": (mkt - rf).astype(float), **_calendar(mkt.index)}
    for name, col in FACTOR_INPUTS.items():
        if factors is not None and col in factors:
            env[name] = factors[col].reindex(mkt.index).astype(float)
    grid: dict[str, str] = {k: "D" for k in env}
    for name, node in _dependency_order(program):
        if not isinstance(name, str) or not name.replace("_", "").isalnum() or name in INPUTS:
            raise ProgramError(f"bad node name {name!r}: letters, digits and _ only, not an input name")
        if not isinstance(node, list) or not node or node[0] not in OPS:
            raise ProgramError(f"node {name!r}: must be [op, args...] with op one of {sorted(OPS)}")
        op, args = OPS[node[0]], node[1:]
        if len(args) != len(op.args):
            raise ProgramError(f"node {name!r}: {node[0]} takes {len(op.args)} arguments, got {len(args)}")
        vals, grids = [], set()
        for kind, arg in zip(op.args, args):
            if kind in "sx" and isinstance(arg, str):
                if arg not in env:
                    raise ProgramError(f"node {name!r}: {arg!r} is not an input or a node of this program")
                vals.append(env[arg])
                grids.add(grid[arg])
            elif kind == "x" and _num(arg):
                vals.append(float(arg))
            elif kind == "n" and _num(arg) and int(arg) == arg and int(arg) >= 1:
                vals.append(int(arg))
            elif kind == "f" and _num(arg):
                vals.append(float(arg))
            else:
                want = {"s": "a node name", "x": "a node name or number", "n": "a whole number >= 1",
                        "f": "a number"}[kind]
                raise ProgramError(f"node {name!r}: argument {arg!r} must be {want}")
        if not grids:
            raise ProgramError(f"node {name!r}: needs at least one series argument")
        if len(grids) > 1:
            raise ProgramError(f"node {name!r}: mixes daily and monthly series; convert with "
                               "monthly_return or to_daily first")
        g = grids.pop()
        if op.grid == "D->M" and g != "D":
            raise ProgramError(f"node {name!r}: monthly_return needs a daily series")
        if op.grid == "M->D" and g != "M":
            raise ProgramError(f"node {name!r}: to_daily needs a monthly series")
        for kind, v in zip(op.args, vals):
            if kind == "n" and v > MAX_WINDOW[g]:
                raise ProgramError(f"node {name!r}: window {v} exceeds {MAX_WINDOW[g]} on the {g} grid")
        if node[0] == "lag" and vals[1] < 1:
            raise ProgramError("lag must be at least 1")
        if node[0] == "to_daily":
            out, g_out = _carry_to_daily(vals[0], mkt.index), "D"
        else:
            out = _apply(node[0], vals)
            g_out = "M" if op.grid == "D->M" else g
        env[name], grid[name] = out.astype(float), g_out
    w = env["weight"]
    if grid["weight"] == "M":
        w = _carry_to_daily(w, mkt.index)
    if not np.isfinite(w.dropna()).all():
        raise ProgramError("weight has infinite values")
    return w


def docs() -> dict[str, Any]:
    """What the Spec Writer sees: the operations, the grids and two worked examples."""
    return {
        "how": __doc__.strip(),
        "inputs": {"mkt": "daily market total return", "rf": "daily T-bill return",
                   "mkt_excess": "mkt - rf",
                   "smb": "daily size factor return (signal only; not tradable here)",
                   "hml": "daily value factor return (signal only)", "mom": "daily momentum factor return (signal only)",
                   "trading_day_of_month": "1 on the month's first trading day, 2 on the second, ...",
                   "trading_days_left_in_month": "0 on the month's last trading day, 1 the day before, ...",
                   "month_of_year": "1 to 12", "day_of_week": "0 Monday to 4 Friday"},
        "ops": {k: {"args": v.args, "doc": v.doc, "grid": v.grid} for k, v in OPS.items()},
        "arg_kinds": {"s": "node or input name", "x": "node name or number", "n": "whole number >= 1",
                      "f": "number"},
        "limits": {"max_nodes": MAX_NODES, "max_window": MAX_WINDOW},
        "examples": EXAMPLES,
        "trial_params": "each trial is {\"program\": {...}}; trials may differ in any node",
    }


EXAMPLES: dict[str, dict[str, Any]] = {
    "inverse_volatility_daily": {
        "what": "Same rule as the volatility_managed family with a 21-day lookback.",
        "program": {
            "dev": ["trailing_std", "mkt", 21],
            "rv": ["mul", "dev", 15.874507866387544],
            "target": ["expanding_median", "rv", 504],
            "ratio": ["div", "target", "rv"],
            "weight": ["minimum", "ratio", 1],
        }},
    "trend_12m_monthly": {
        "what": "Hold the market for the next month when the last 12 monthly excess returns "
                "average at least zero, else T-bills.",
        "program": {
            "r": ["monthly_return", "mkt_excess"],
            "trend": ["trailing_mean", "r", 12],
            "weight": ["ge", "trend", 0],
        }},
}
