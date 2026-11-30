from datetime import date

import numpy as np
import pandas as pd
import pytest

from qrd.contracts import StudySpec
from qrd.data.datasets import Dataset, synthetic_market
from qrd.quant import engine, strategies, study
from qrd.quant.gate import load_gate
from qrd.settings import REPO_ROOT
from tests.specs import clean_spec


@pytest.fixture(scope="module")
def ds():
    return Dataset("ff_us_market_daily", synthetic_market(), "test", "synthetic")


def test_engine_never_uses_same_day_signal():
    idx = pd.bdate_range("2020-01-01", periods=10)
    mkt = pd.Series(0.01, index=idx)
    target = pd.Series(1.0, index=idx)
    out = engine.simulate(target, mkt, mkt * 0, lag=1, cost_bps=0, rebalance="daily", max_weight=1)
    # decided day 0 -> traded close day 1 -> first earns day 2
    assert list(out["weight"].iloc[:3]) == [0.0, 0.0, 1.0]


def test_engine_rejects_zero_lag_and_clips_leverage():
    idx = pd.bdate_range("2020-01-01", periods=5)
    mkt = pd.Series(0.0, index=idx)
    with pytest.raises(ValueError):
        engine.simulate(mkt + 1, mkt, mkt, lag=0, cost_bps=0, rebalance="daily", max_weight=1)
    out = engine.simulate(mkt + 3, mkt, mkt, lag=1, cost_bps=0, rebalance="daily", max_weight=1)
    assert out["weight"].max() <= 1.0


@pytest.mark.parametrize("family,params", [("volatility_managed", {"lookback_days": 21}),
                                           ("time_series_momentum", {"lookback_days": 126})])
def test_future_data_perturbation(ds, family, params):
    mkt = ds.frame["mkt"].iloc[:3000]
    assert study.perturbation_check(family, params, mkt, cut=2000)


def test_perturbation_check_catches_a_cheat(ds, monkeypatch):
    def cheat(mkt, params):            # peeks at tomorrow's return
        return (mkt.shift(-2) > 0).astype(float)
    monkeypatch.setitem(strategies.FAMILIES, "cheat", cheat)
    assert not study.perturbation_check("cheat", {}, ds.frame["mkt"].iloc[:3000], cut=2000)


def test_strategy_params_are_validated(ds):
    with pytest.raises(ValueError):
        strategies.weights("volatility_managed", ds.frame["mkt"], {"lookback_days": 1})


def test_study_end_to_end_on_synthetic(ds):
    spec = StudySpec.model_validate(clean_spec())
    result = study.run(spec, ds, load_gate(REPO_ROOT / "config"), prior_trial_sharpes=[])
    assert result["verdict"] in {"pass", "reject", "insufficient_evidence"}
    assert len(result["trials"]) == len(spec.implementation.trials)
    assert {c["name"] for c in result["checks"]} >= {"deflated_sharpe", "alpha_t_stat", "holdout_sharpe"}
    assert 0 < result["avg_weight"] <= 1


def test_prior_trials_lower_dsr(ds):
    spec = StudySpec.model_validate(clean_spec())
    gate = load_gate(REPO_ROOT / "config")
    alone = study.run(spec, ds, gate, prior_trial_sharpes=[])["metrics"]["dsr"]
    crowded = study.run(spec, ds, gate, prior_trial_sharpes=list(np.linspace(-0.05, 0.05, 40)))["metrics"]
    assert crowded["trials_charged"] == len(spec.implementation.trials) + 40
    assert crowded["dsr"] <= alone


def test_publication_split_and_weight_curve(ds):
    spec = StudySpec.model_validate({**clean_spec(), "publication_date": "2010-06-30"})
    result = study.run(spec, ds, load_gate(REPO_ROOT / "config"), prior_trial_sharpes=[])
    pub = result["publication_split"]
    assert pub["date"] == "2010-06-30" and pub["before"]["years"] > 5 and pub["after"]["years"] > 5
    w = result["curves"]["primary_weight"]
    assert len(w) > 100 and all(0 <= x <= 1 for x in w.values())
    assert result["metrics"]["lookahead_checks"] == 3 * len(spec.implementation.trials)
