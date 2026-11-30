"""Building-block engine: equivalence with fixed families, the paper's dynamic-trend formulas,
look-ahead safety and input checking."""
import numpy as np
import pandas as pd
import pytest

from qrd.data.datasets import synthetic_market
from qrd.quant import blocks, strategies
from qrd.quant.study import perturbation_check


def dynamic_trend_program(slow: int = 12, fast: int = 2, refresh: int = 30, min_n: int = 12) -> dict:
    """Goulding, Harvey and Mazzoleni dynamic trend (FAJ 2023 eqs 7-10), long-or-cash."""
    return {
        "r": ["monthly_return", "mkt_excess"],
        "slow": ["trailing_mean", "r", slow], "fast": ["trailing_mean", "r", fast],
        "slow_up": ["ge", "slow", 0], "fast_up": ["ge", "fast", 0],
        "slow_dn": ["not", "slow_up"], "fast_dn": ["not", "fast_up"],
        "bull": ["and", "slow_up", "fast_up"], "bear": ["and", "slow_dn", "fast_dn"],
        "corr": ["and", "slow_up", "fast_dn"], "reb": ["and", "slow_dn", "fast_up"],
        "bull_p": ["lag", "bull", 1], "bear_p": ["lag", "bear", 1],
        "corr_p": ["lag", "corr", 1], "reb_p": ["lag", "reb", 1], "bb_p": ["or", "bull_p", "bear_p"],
        "m_co": ["conditional_mean", "r", "corr_p", 1, min_n], "q_co": ["conditional_mean", "r", "corr_p", 2, min_n],
        "m_re": ["conditional_mean", "r", "reb_p", 1, min_n], "q_re": ["conditional_mean", "r", "reb_p", 2, min_n],
        "m_bu": ["conditional_mean", "r", "bull_p", 1, min_n], "m_be": ["conditional_mean", "r", "bear_p", 1, min_n],
        "q_bb": ["conditional_mean", "r", "bb_p", 2, min_n],
        "f_bu": ["share", "bull_p", 1], "f_be": ["share", "bear_p", 1], "f_bb": ["share", "bb_p", 1],
        "w_bu": ["div", "f_bu", "f_bb"], "w_be": ["div", "f_be", "f_bb"],
        "c1": ["mul", "w_bu", "m_bu"], "c2": ["mul", "w_be", "m_be"], "c3": ["sub", "c1", "c2"],
        "C": ["div", "c3", "q_bb"],
        "t_co": ["div", "m_co", "q_co"], "u_co": ["div", "t_co", "C"], "v_co": ["sub", 1, "u_co"],
        "a_co_raw": ["mul", 0.5, "v_co"], "a_co_c": ["clip", "a_co_raw", 0, 1], "a_co": ["hold_every", "a_co_c", refresh],
        "t_re": ["div", "m_re", "q_re"], "u_re": ["div", "t_re", "C"], "v_re": ["sub", 1, "u_re"],
        "a_re_raw": ["mul", 0.5, "v_re"], "a_re_c": ["clip", "a_re_raw", 0, 1], "a_re": ["hold_every", "a_re_c", refresh],
        "p_co2": ["mul", 2, "a_co"], "p_co": ["sub", 1, "p_co2"], "pos_co": ["maximum", "p_co", 0],
        "p_re2": ["mul", 2, "a_re"], "p_re": ["sub", "p_re2", 1], "pos_re": ["maximum", "p_re", 0],
        "turn": ["where", "corr", "pos_co", "pos_re"], "nonbull": ["where", "bear", 0, "turn"],
        "weight": ["where", "bull", 1, "nonbull"],
    }


def reference_dynamic_trend(r: pd.Series, slow=12, fast=2, refresh=30, min_n=12) -> pd.Series:
    """Plain loop over months, written straight from the paper, independent of the blocks code."""
    v = r.to_numpy()
    n = len(v)
    out = np.full(n, np.nan)
    states: list[str | None] = []
    for m in range(n):
        if m + 1 < slow:
            states.append(None)
            continue
        s, f = v[m + 1 - slow:m + 1].mean(), v[m + 1 - fast:m + 1].mean()
        states.append("bu" if s >= 0 and f >= 0 else "be" if s < 0 and f < 0 else "co" if s >= 0 else "re")
    a_hold = {"co": np.nan, "re": np.nan}
    first_valid = {"co": None, "re": None}
    for m in range(n):
        # estimates from pairs (state at month j-1, return of month j) for j <= m
        pairs = [(states[j - 1], v[j]) for j in range(1, m + 1) if states[j - 1] is not None]
        def avg(cond, p):
            xs = [x ** p for st, x in pairs if st in cond]
            return np.mean(xs) if len(xs) >= min_n else np.nan
        bb = [st for st, _ in pairs if st in ("bu", "be")]
        freq_bu = bb.count("bu") / len(bb) if bb else np.nan
        freq_be = bb.count("be") / len(bb) if bb else np.nan
        C = (freq_bu * avg(("bu",), 1) - freq_be * avg(("be",), 1)) / avg(("bu", "be"), 2)
        for k in ("co", "re"):
            a = np.clip(0.5 * (1 - avg((k,), 1) / avg((k,), 2) / C), 0, 1)
            if first_valid[k] is None and not np.isnan(a):
                first_valid[k] = m
            if first_valid[k] is not None and (m - first_valid[k]) % refresh == 0:
                a_hold[k] = a
        st = states[m]
        if st is None:
            continue
        if st == "bu":
            out[m] = 1.0
        elif st == "be":
            out[m] = 0.0
        elif st == "co":
            out[m] = max(0.0, 1 - 2 * a_hold["co"]) if not np.isnan(a_hold["co"]) else np.nan
        else:
            out[m] = max(0.0, 2 * a_hold["re"] - 1) if not np.isnan(a_hold["re"]) else np.nan
    return pd.Series(out, index=r.index)


@pytest.fixture(scope="module")
def market():
    return synthetic_market(years=40)


def test_inverse_volatility_example_matches_fixed_family(market):
    prog = blocks.EXAMPLES["inverse_volatility_daily"]["program"]
    a = blocks.evaluate(prog, market["mkt"], market["rf"])
    b = strategies.volatility_managed(market["mkt"], {"lookback_days": 21})
    pd.testing.assert_series_equal(a, b, check_names=False)


def test_monthly_program_only_changes_at_month_ends(market):
    prog = blocks.EXAMPLES["trend_12m_monthly"]["program"]
    w = blocks.evaluate(prog, market["mkt"], market["rf"]).dropna()
    changes = w.index[w.diff().fillna(0) != 0]
    month_end = market.index.to_series().groupby(market.index.to_period("M")).max()
    assert len(changes) > 5 and set(changes) <= set(month_end)


def test_dynamic_trend_matches_independent_reference(market):
    w = blocks.evaluate(dynamic_trend_program(), market["mkt"], market["rf"])
    r = blocks._monthly_return(market["mkt"] - market["rf"])
    ref = reference_dynamic_trend(r)
    got = w.reindex(r.index)
    both = ref.notna() & got.notna()
    assert both.sum() > 200, "program should produce weights for most of 40 years"
    assert (ref.notna() == got.notna()).all()
    np.testing.assert_allclose(got[both], ref[both], atol=1e-10)
    assert ((got[both] >= 0) & (got[both] <= 1)).all()


def test_dynamic_trend_passes_lookahead_test(market):
    params = {"program": dynamic_trend_program()}
    for q in (0.3, 0.6, 0.85):
        assert perturbation_check("composite", params, market["mkt"], int(len(market) * q), market["rf"])


@pytest.mark.parametrize("program, message", [
    ({"weight": ["lag", "mkt", 0]}, "whole number >= 1"),
    ({"weight": ["shift", "mkt", -1]}, "op one of"),
    ({"x": ["trailing_mean", "mkt", 5]}, "named 'weight'"),
    ({"r": ["monthly_return", "mkt"], "weight": ["add", "r", "mkt"]}, "mixes daily and monthly"),
    ({"weight": ["trailing_mean", "later", 5]}, "node of this program"),
    ({"a": ["neg", "b"], "b": ["neg", "a"], "weight": ["add", "a", "b"]}, "cycle"),
    ({"weight": ["trailing_mean", "mkt", 99999]}, "exceeds"),
    ({"mkt": ["neg", "rf"], "weight": ["neg", "mkt"]}, "bad node name"),
])
def test_bad_programs_are_rejected(market, program, message):
    with pytest.raises(blocks.ProgramError, match=message):
        blocks.evaluate(program, market["mkt"], market["rf"])


def test_calendar_and_factor_inputs(market):
    prog = {"last3": ["le", "trading_days_left_in_month", 2], "first3": ["le", "trading_day_of_month", 3],
            "weight": ["or", "last3", "first3"]}
    w = blocks.evaluate(prog, market["mkt"], market["rf"], market[["SMB", "HML", "Mom"]])
    assert 0.2 < w.mean() < 0.4                     # about 6 of ~21 trading days
    mom_prog = {"m": ["trailing_mean", "mom", 21], "weight": ["ge", "m", 0]}
    params = {"program": mom_prog}
    f = market[["SMB", "HML", "Mom"]]
    assert perturbation_check("composite", params, market["mkt"], 5000, market["rf"], f)


def test_key_order_does_not_matter(market):
    """Frozen specs come back with sorted keys; a program must give the same weights either way."""
    import json
    prog = dynamic_trend_program()
    alphabetical = json.loads(json.dumps(prog, sort_keys=True))
    assert list(alphabetical) != list(prog)
    a = blocks.evaluate(prog, market["mkt"], market["rf"])
    b = blocks.evaluate(alphabetical, market["mkt"], market["rf"])
    pd.testing.assert_series_equal(a, b)
