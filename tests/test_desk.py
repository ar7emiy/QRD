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
