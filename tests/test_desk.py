import asyncio
from datetime import date

import pytest
from google.adk.agents import LlmAgent
from google.adk.apps import App
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from qrd.contracts import Critique, StudySpec, code_checks
from qrd.desk.parsing import extract_json
from qrd.evals.cases import cases
from qrd.ledger import Ledger
from qrd.llm import router
from qrd.llm.guard import SpendGuard
from qrd.settings import load


def test_extract_json_prefers_fenced_block():
    text = 'Here you go {"not": "this"}\n```json\n{"a": {"b": "}"}}\n```'
    assert extract_json(text) == {"a": {"b": "}"}}


def test_extract_json_balanced_fallback():
    assert extract_json('noise {"x": [1, {"y": 2}]} trailing') == {"x": [1, {"y": 2}]}
    with pytest.raises(ValueError):
        extract_json("no json here")


def test_all_eval_cases_are_schema_valid_and_pass_code_checks():
    cs = cases()
    assert sum(c["flawed"] for c in cs) == 8 and sum(not c["flawed"] for c in cs) == 4
    for c in cs:
        spec = StudySpec.model_validate(c["spec"])
        assert code_checks(spec, date(2026, 11, 29)) == [], c["case"]


def test_trials_cannot_exceed_max_trials():
    bad = cases()[0]["spec"] | {"max_trials": 1}
    with pytest.raises(ValueError):
        StudySpec.model_validate(bad)


def test_critique_severity_helpers():
    c = Critique(decision="revise", summary="two issues found here", issues=[
        {"severity": "blocking", "category": "look-ahead", "description": "uses full sample", "fix": "expanding"},
        {"severity": "minor", "category": "wording", "description": "unclear sentence", "fix": "rewrite"}])
    assert len(c.blocking) == 1 and not c.major


def test_budget_guard_blocks_before_calling_the_provider(tmp_path, monkeypatch):
    """A zero budget must stop the call without any network request or key."""
    monkeypatch.setenv("QRD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("QRD_MODEL_MODE", "live")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    s = load()
    ledger = Ledger(s.ledger_path)
    agent = LlmAgent(name="probe", model=router.build("claude-haiku-5-5"), instruction="Say OK")

    async def go():
        runner = Runner(app=App(name="t", root_agent=agent, plugins=[SpendGuard(s, ledger, budget_usd=0.0)]),
                        session_service=InMemorySessionService())
        sess = await runner.session_service.create_session(app_name="t", user_id="u", state={"run_id": "b"})
        events = [e async for e in runner.run_async(user_id="u", session_id=sess.id,
                  new_message=types.Content(role="user", parts=[types.Part(text="hi")]))]
        await runner.close()
        return events

    events = asyncio.run(go())
    assert any(e.error_code == "BUDGET_EXCEEDED" for e in events)
    calls = ledger.calls("b")
    assert calls and calls[0]["mode"] == "blocked" and ledger.total_cost() == 0.0


def test_every_routed_model_has_a_price():
    cfg = router.model_config()
    for m in list(cfg["roles"].values()) + cfg["skeptic_candidates"]:
        assert router.price(m)["output"] > 0


def test_skeptic_protocol_follows_gate_config():
    from qrd.data.datasets import CATALOG
    from qrd.desk import prompts
    from qrd.quant.gate import load_gate
    gate = load_gate(load().config_dir)
    text = prompts.protocol(gate, CATALOG)
    assert f"final {gate['holdout_fraction']:.0%}" in text
    assert f"Deflated Sharpe >= {gate['thresholds']['min_dsr']}" in text
    assert "ff_us_market_daily" in text
    gate["thresholds"]["min_alpha_t"] = 3.5
    assert "t-stat >= 3.5" in prompts.protocol(gate, CATALOG)


def test_spec_check_enforces_version_from_ledger(tmp_path):
    from qrd.desk.agents import SpecCheck
    from qrd.hashing import digest
    import json as _json
    ledger = Ledger(tmp_path / "l.sqlite")
    spec = StudySpec.model_validate(cases()[0]["spec"])          # version 1, idea vol-managed-us-equity
    assert ledger.tested_versions(spec.idea_id) == 0
    ledger.record_study(study_id="s1", spec_hash=digest(spec), idea_id=spec.idea_id, data_mode="synthetic",
                        dataset_sha256=None, verdict="reject", result_path="x", trials=[])
    assert ledger.tested_versions(spec.idea_id) == 1

    async def check(s: dict) -> dict:
        agent = SpecCheck(name="spec_check", ledger=ledger)
        runner = Runner(app=App(name="t", root_agent=agent), session_service=InMemorySessionService())
        sess = await runner.session_service.create_session(
            app_name="t", user_id="u", state={"spec_draft": _json.dumps(s), "today": "2026-11-29"})
        async for _ in runner.run_async(user_id="u", session_id=sess.id,
                                        new_message=types.Content(role="user", parts=[types.Part(text="go")])):
            pass
        return (await runner.session_service.get_session(app_name="t", user_id="u", session_id=sess.id)).state

    base = spec.model_dump(mode="json")
    assert asyncio.run(check(base))["spec_valid"]                   # identical spec: a rerun, allowed
    changed = {**base, "signal_rule": base["signal_rule"] + " (edited)"}
    st = asyncio.run(check(changed))                                 # new design still claiming v1
    assert not st["spec_valid"] and "version: must be 2" in st["spec_errors"][-1]
    assert asyncio.run(check({**changed, "version": 2}))["spec_valid"]


def test_prior_trials_count_each_spec_trial_once(tmp_path):
    ledger = Ledger(tmp_path / "l.sqlite")
    def study(sid, spec, mode, sharpes):
        ledger.record_study(study_id=sid, spec_hash=spec, idea_id="idea", data_mode=mode, dataset_sha256=None,
                            verdict="reject", result_path="x",
                            trials=[{"name": f"t{i}", "params": {}, "sharpe_per_period": s, "is_primary": i == 0}
                                    for i, s in enumerate(sharpes)])
    study("a1", "specA", "french", [0.01, 0.02, 0.03])
    study("a2", "specA", "french", [0.01, 0.02, 0.03])        # replay of the same frozen spec
    study("a3", "specA", "french", [0.01, 0.02, 0.03])        # and another
    study("syn", "specS", "synthetic", [0.5])                 # a synthetic test of the same idea
    assert sorted(ledger.prior_trial_sharpes("idea", "specB", data_mode="french")) == [0.01, 0.02, 0.03]
    assert len(ledger.prior_trial_sharpes("idea", "specB")) == 4
    assert ledger.prior_trial_sharpes("idea", "specA", data_mode="french") == []   # never its own trials


def test_desk_prompts_render():
    from qrd.desk import prompts
    w = prompts.SPEC_WRITER.format(today="2026-11-30", brief="b", round=1, max_rounds=3, feedback="",
                                   schema=prompts.spec_schema())
    assert '{"program": {...}}' in w and 'family "custom"' in w
    plain = prompts.SKEPTIC.format(protocol="p", schema=prompts.critique_schema(), spec="{}", code_section="")
    assert plain.rstrip().endswith("```")
    code = prompts.SKEPTIC_CODE.format(code="def weights(data, params):\n    return {}", checks=9)
    assert "9 automatic checks" in code and "return {}" in code


def test_every_module_imports():
    import importlib, pkgutil
    import qrd
    for m in pkgutil.walk_packages(qrd.__path__, "qrd."):
        if m.name.startswith("qrd.studio.render"):
            continue                                  # needs Manim, only in the studio image
        importlib.import_module(m.name)
