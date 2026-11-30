"""Studio: fact sheets come from the study result, scripts may only use supported numbers."""
import json

import pytest
from pydantic import ValidationError

from qrd.contracts import StudySpec
from qrd.data.datasets import Dataset, synthetic_market
from qrd.hashing import canonical_json, digest
from qrd.ledger import Ledger
from qrd.quant import study
from qrd.quant.gate import load_gate
from qrd.settings import REPO_ROOT, load
from qrd.studio import facts as fs
from qrd.studio.script import Scene, Script
from tests.specs import clean_spec


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    import os
    d = tmp_path_factory.mktemp("studio")
    os.environ["QRD_DATA_DIR"] = str(d)
    s = load()
    ledger = Ledger(s.ledger_path)
    spec = StudySpec.model_validate(clean_spec())
    res = study.run(spec, Dataset("ff_us_market_daily", synthetic_market(), "x", "synthetic"),
                    load_gate(REPO_ROOT / "config"), [])
    (s.results_dir / "st-1.json").write_text(json.dumps(res, default=float), encoding="utf-8")
    ledger.record_study(study_id="st-1", spec_hash=digest(spec), idea_id=spec.idea_id, data_mode="synthetic",
                        dataset_sha256="x", verdict=res["verdict"], result_path="st-1.json", trials=[])
    (s.data_dir / "reports").mkdir(exist_ok=True)
    (s.data_dir / "reports" / "run-t-1.json").write_text(json.dumps({
        "run_id": "run-t-1", "study_id": "st-1",
        "state": {"spec_json": canonical_json(spec), "spec_hash": digest(spec)}}), encoding="utf-8")
    yield s, ledger, fs.build(s, ledger, "run-t-1"), res
    os.environ.pop("QRD_DATA_DIR", None)


def test_fact_sheet_comes_from_the_result(run):
    s, ledger, f, res = run
    assert f["verdict"] == res["verdict"] and f["alpha_t"] == round(res["metrics"]["alpha_t"], 2)
    assert len(f["curves"]["primary_weight"]) > 100


def test_fact_sheet_for_a_run_that_only_tested_a_frozen_spec(run):
    """`qrd test` runs carry no spec in their state; the studio reads the frozen copy from the ledger."""
    s, ledger, f, res = run
    spec = StudySpec.model_validate(clean_spec())
    ledger.freeze_spec(spec_hash=digest(spec), run_id="run-t-0", idea_id=spec.idea_id, version=1,
                       spec_json=canonical_json(spec), approval="t")
    (s.data_dir / "reports" / "run-t-2.json").write_text(json.dumps({
        "run_id": "run-t-2", "study_id": "st-1", "state": {"spec_hash": digest(spec), "frozen": True}}),
        encoding="utf-8")
    assert fs.build(s, ledger, "run-t-2")["title"] == f["title"]


def test_number_check(run):
    s, ledger, f, res = run
    allowed = f["allowed_numbers"]
    good = [f"The Sharpe ratio was {f['sharpe_holdout']:.2f} in the holdout, over {f['holdout_years']} years.",
            f"Worst drawdown {round(f['max_dd_holdout'] * 100)}% with a 21-day lookback and 5 bps costs."]
    assert fs.check_script_numbers(good, allowed) == []
    assert fs.check_script_numbers(["It returned 37.4% a year with a Sharpe of 3.21."], allowed) == ["3.21", "37.4"]


def scene(kind, words=8, **kw):
    return Scene(kind=kind, narration=" ".join(["word"] * words), **kw)


def test_script_rules():
    ok = Script(format="short", title="Does it work?", scenes=[
        scene("title"), scene("formula", latex=r"w_t = \min(1, \sigma^* / \sigma_t)"), scene("curves"), scene("verdict")])
    assert ok.format == "short"
    with pytest.raises(ValidationError, match="first scene"):
        Script(format="short", title="Does it work?", scenes=[scene("curves"), scene("title"), scene("verdict"), scene("checks")])
    with pytest.raises(ValidationError, match="verdict"):
        Script(format="short", title="Does it work?", scenes=[scene("title"), scene("curves"), scene("checks"), scene("weights")])
    with pytest.raises(ValidationError, match="words"):
        Script(format="short", title="Does it work?", scenes=[scene("title", 60), scene("curves", 60), scene("checks", 60), scene("verdict")])
    with pytest.raises(ValidationError, match="latex"):
        scene("formula", latex=r"\input{/etc/passwd}")


def test_trial_claims_and_number_words(run):
    s, ledger, f, res = run
    assert fs.check_claims(["We ran three trials and charged three trials."], {**f, "trials": 3, "trials_charged": 3}) == []
    assert fs.check_claims(["Penalized across nine cumulative research trials."], {**f, "trials": 3, "trials_charged": 3})
    assert fs.check_script_numbers(["It beat the market by forty percent."], f["allowed_numbers"]) == ["forty"]


def test_checker_false_positives_from_the_first_official_run(run):
    """Drafts rejected wrongly in the first official run: these must pass now."""
    s, ledger, f, res = run
    f2 = {**f, "trials": 4, "trials_charged": 4}
    assert fs.check_claims(["The primary Sharpe was 0.786 across 4 trials."], f2) == []
    assert fs.check_claims(["Four trials run, 4 charged trials."], f2) == []
    assert fs.check_claims(["Every trial is accounted for, from 1990 through 2025."], f2) == []
    assert fs.check_claims(["We ran nine trials."], f2)                       # a real misstatement still fails
    assert fs._as_number("two-hundred") == 200 and fs._as_number("twenty-one") == 21
    assert 0.0181 in fs.allowed_numbers({"alpha_annual": 0.0181}, {})
