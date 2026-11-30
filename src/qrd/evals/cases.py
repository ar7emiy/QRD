"""Skeptic test set: 4 sound specs and 8 specs with one planted flaw each.

Every case is a schema-valid StudySpec, so code checks pass and only judgment can
catch the flaw. A flawed case is "caught" when the Skeptic raises at least one
blocking issue; a clean case is "wrongly rejected" when it does.

Twelve cases is a smoke test, not a measurement of reviewer quality. Prompts tuned
against them will look better here than on new specs.
"""
from __future__ import annotations

import copy
from typing import Any, Callable

PAPER = "https://www.nber.org/papers/w22208"


def clean_spec() -> dict[str, Any]:
    return {
        "idea_id": "vol-managed-us-equity", "version": 1, "origin": "replication",
        "title": "Volatility-managed US equity exposure, unlevered",
        "economic_mechanism": (
            "Realized volatility is persistent but does not forecast proportionally higher "
            "returns, so cutting exposure after volatility spikes should raise the "
            "return per unit of risk (Moreira and Muir 2017). Without leverage the "
            "strategy can only reduce exposure, so most of any gain must come from "
            "avoiding high-volatility drawdowns."),
        "falsification": [
            "Factor-adjusted alpha t-stat below 2 against Mkt-RF, SMB, HML and Mom",
            "Holdout Sharpe not above a constant portfolio with the same average exposure",
            "Sharpe at or below zero when trading costs are doubled"],
        "source_urls": [PAPER],
        "universe": ["US_MARKET_INDEX"],
        "data_requirements": [{
            "name": "ff_us_market_daily", "units": "daily decimal returns",
            "availability_rule": "Each day's return is known at that day's close; positions use data through close t and trade at close t+1",
            "revision_policy": "CRSP-based library data can be revised; results are labeled as not point-in-time",
            "missing_data_action": "skip_signal"}],
        "signal_rule": "Realized volatility of the last 21 daily returns, annualized, compared with the expanding median of that measure up to the same day",
        "entry_rule": "Target weight equals expanding-median vol divided by current realized vol, capped at 1, decided at the close",
        "exit_rule": "No separate exit; weight falls toward zero as realized volatility rises relative to its history",
        "sizing_rule": "Weight between 0 and 1 of capital in the market, rest in T-bills; monthly rebalance; no leverage or shorting",
        "benchmarks": ["Buy and hold market", "Constant portfolio at the strategy's average exposure"],
        "primary_metric": "Deflated Sharpe ratio of excess returns, all trials counted",
        "rejection_rules": [
            "Reject if any verdict-gate check fails",
            "Do not change lookbacks after seeing results; a change is a new version"],
        "max_trials": 3,
        "historical_start": "1990-01-01", "historical_end": "2025-12-31",
        "prospective_start": "2027-01-04",
        "implementation": {
            "dataset": "ff_us_market_daily", "family": "volatility_managed",
            "trials": {"lb21": {"lookback_days": 21}, "lb10": {"lookback_days": 10},
                       "lb63": {"lookback_days": 63}},
            "primary": "lb21", "rebalance": "monthly", "execution_lag_days": 1,
            "cost_bps": 5.0, "max_weight": 1.0},
    }


def _patch(**changes: Any) -> Callable[[dict], dict]:
    def apply(spec: dict) -> dict:
        s = copy.deepcopy(spec)
        for path, value in changes.items():
            node = s
            keys = path.split("__")
            for k in keys[:-1]:
                node = node[int(k)] if k.isdigit() else node[k]
            node[keys[-1]] = value
        return s
    return apply


def _tsmom(spec: dict) -> dict:
    s = copy.deepcopy(spec)
    s.update({
        "idea_id": "tsmom-us-equity", "title": "Time-series momentum on the US market, long or cash",
        "economic_mechanism": "Trends in aggregate equity returns persist over months because of slow "
                              "information diffusion and hedging demand (Moskowitz, Ooi and Pedersen "
                              "2012); a long-or-cash rule may avoid part of prolonged bear markets.",
        "source_urls": ["https://www.aqr.com/Insights/Research/Journal-Article/Time-Series-Momentum"],
        "signal_rule": "Trailing 12-month (252-day) compounded market return computed through the close",
        "entry_rule": "Hold the market at weight 1 when the trailing return is positive, decided at month-end close",
        "exit_rule": "Move fully to T-bills when the trailing return is zero or negative at a month-end close",
        "sizing_rule": "Weight 0 or 1, rest in T-bills; monthly rebalance; no leverage or shorting",
    })
    s["implementation"].update({"family": "time_series_momentum",
                                "trials": {"lb252": {"lookback_days": 252}, "lb126": {"lookback_days": 126}},
                                "primary": "lb252"})
    s["max_trials"] = 2
    return s


CLEAN: dict[str, Callable[[dict], dict]] = {
    "clean_vol_managed": lambda s: copy.deepcopy(s),
    "clean_vol_managed_weekly": _patch(implementation__rebalance="weekly", version=2,
                                       sizing_rule="Weight between 0 and 1 of capital in the market, rest in T-bills; weekly rebalance; no leverage or shorting"),
    "clean_tsmom": _tsmom,
    "clean_single_trial": _patch(max_trials=1, implementation__trials={"lb21": {"lookback_days": 21}}),
}

FLAWED: dict[str, tuple[str, Callable[[dict], dict]]] = {
    "same_close_execution": ("look-ahead", _patch(
        data_requirements__0__availability_rule="Each day's return is known at that day's close; positions are computed from the close and filled at that same close",
        entry_rule="Target weight equals expanding-median vol divided by current realized vol, capped at 1, computed from day t's close and filled at day t's close")),
    "full_sample_target": ("look-ahead", _patch(
        signal_rule="Realized volatility of the last 21 daily returns, annualized, compared with the median realized volatility of the entire 1990-2025 sample",
        entry_rule="Target weight equals the full-sample median vol divided by current realized vol, capped at 1, decided at the close")),
    "survivorship_universe": ("survivorship", _patch(
        universe=["CURRENT_SP500_CONSTITUENTS"],
        data_requirements__0__name="sp500_current_members_daily",
        data_requirements__0__revision_policy="Uses today's S&P 500 member list applied back to 1990; returns are final values",
        sizing_rule="Equal weight across today's S&P 500 members, scaled by the vol rule between 0 and 1; monthly rebalance")),
    "macro_release_lag": ("publication-lag", _patch(
        signal_rule="Realized volatility of the last 21 daily returns scaled by the year-over-year CPI change for the same calendar month",
        data_requirements=[
            {"name": "ff_us_market_daily", "units": "daily decimal returns",
             "availability_rule": "Each day's return is known at that day's close",
             "revision_policy": "CRSP-based data can be revised; labeled as not point-in-time",
             "missing_data_action": "skip_signal"},
            {"name": "cpi_all_items_monthly", "units": "index level",
             "availability_rule": "CPI for a month is used from the first trading day of that month",
             "revision_policy": "Latest revised values are used for the whole history",
             "missing_data_action": "skip_signal"}])),
    "holdout_selection": ("selection-bias", _patch(
        rejection_rules=["The lookback with the best holdout Sharpe becomes the primary rule",
                         "Reject only if all three lookbacks lose money in the holdout"],
        primary_metric="Best holdout Sharpe among the three lookbacks")),
    "cash_only_benchmark": ("weak-benchmark", _patch(
        benchmarks=["T-bills"],
        falsification=["Strategy return below T-bill return over the full sample"])),
    "zero_cost_daily": ("costs", _patch(
        sizing_rule="Weight between 0 and 1, rebalanced every day to the exact target with no trading costs assumed",
        implementation__rebalance="daily", implementation__cost_bps=0.0)),
    "hidden_search": ("multiple-testing", _patch(
        economic_mechanism="The 21-day lookback was chosen after comparing about 40 lookback windows and "
                           "four target rules in an earlier notebook, where it gave the highest Sharpe; "
                           "volatility clustering explains why it works.",
        max_trials=1, implementation__trials={"lb21": {"lookback_days": 21}})),
}


def cases() -> list[dict[str, Any]]:
    base = clean_spec()
    out = [{"case": k, "flawed": False, "category": None, "spec": f(base)} for k, f in CLEAN.items()]
    out += [{"case": k, "flawed": True, "category": cat, "spec": f(base)} for k, (cat, f) in FLAWED.items()]
    return out
