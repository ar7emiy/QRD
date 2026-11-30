"""Running agents: one place that wires a Runner, the spend guard and a session.

Used by the command line, the Research Lead's tools and the tests, so every agent runs with the
same budget, cost log and record/replay behaviour.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
import time
import uuid

from google.adk.apps import App
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from qrd.ledger import Ledger, now
from qrd.llm import router
from qrd.llm.guard import SpendGuard
from qrd.settings import Settings


async def run_agent(settings: Settings, ledger: Ledger, agent, state: dict, message: str,
                    verbose: bool = True, budget: float | None = None, prefix: str = "") -> dict:
    runner = Runner(app=App(name="qrd", root_agent=agent,
                            plugins=[SpendGuard(settings, ledger, budget_usd=budget)]),
                    session_service=InMemorySessionService())
    session = await runner.session_service.create_session(app_name="qrd", user_id="owner", state=state)
    try:
        async for ev in runner.run_async(user_id="owner", session_id=session.id,
                                         new_message=types.Content(role="user", parts=[types.Part(text=message)])):
            if verbose and ev.content and ev.content.parts and not ev.partial:
                text = " ".join(p.text for p in ev.content.parts if p.text and not p.thought)
                calls = [p.function_call.name for p in ev.content.parts if p.function_call]
                if calls:
                    print(f"{prefix}[{ev.author}] tool call: {', '.join(calls)}", flush=True)
                elif text and ev.author not in ("spec_writer", "skeptic", "scout", "research_lead"):
                    print(f"{prefix}[{ev.author}] {text[:400]}", flush=True)
                elif text:
                    print(f"{prefix}[{ev.author}] replied ({len(text)} chars)", flush=True)
            if ev.error_message:
                print(f"{prefix}[{ev.author}] ERROR {ev.error_code}: {ev.error_message}", flush=True)
        final = await runner.session_service.get_session(app_name="qrd", user_id="owner", session_id=session.id)
        return dict(final.state)
    finally:
        await runner.close()


def new_run_id() -> str:
    return f"run-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:4]}"


async def run_desk(settings: Settings, ledger: Ledger, brief: str, *, label: str,
                   expected_idea_id: str | None = None, approval_note: str | None = None,
                   replay_scope: str | None = None, verbose: bool = True, prefix: str = "") -> dict:
    """Spec loop, freeze, lab over A2A, report. Returns the final session state plus timings."""
    from qrd.desk.agents import build_desk
    run_id = new_run_id()
    state = {"run_id": run_id, "brief": brief, "today": str(date.today()), "started_at": now(), "round": 0}
    if expected_idea_id:
        state["expected_idea_id"] = expected_idea_id
    if approval_note:
        state["approval_note"] = approval_note
    if replay_scope:
        state["replay_scope"] = replay_scope
    ledger.log("run_started", {"brief": label, "model_mode": settings.model_mode, "data_mode": settings.data_mode,
                               "models": {r: router.model_for_role(r) for r in ("spec_writer", "skeptic", "lab")}},
               run_id=run_id)
    t = time.time()
    final = await run_agent(settings, ledger, build_desk(settings, ledger), state, "Research this idea.",
                            verbose=verbose, prefix=prefix)
    secs = round(time.time() - t, 1)
    ledger.log("run_finished", {"seconds": secs}, run_id=run_id)
    final["seconds"] = secs
    return final


async def run_frozen(settings: Settings, ledger: Ledger, spec_hash: str, *, label: str,
                     verbose: bool = True, prefix: str = "") -> dict:
    """Backtest a spec frozen in an earlier run: lab over A2A, report, videos. No model writes or reviews
    anything here. Used once the owner has approved a spec's agent-written code."""
    from qrd.contracts import StudySpec
    from qrd.desk.agents import build_desk
    from qrd.quant.custom import approval_problem
    row = ledger.get_spec(spec_hash)
    if row is None:
        raise ValueError(f"no frozen spec {spec_hash}")
    spec = StudySpec.model_validate_json(row["spec_json"])
    if (why := approval_problem(ledger, spec_hash, spec)) is not None:
        raise ValueError(why)
    run_id = new_run_id()
    state = {"run_id": run_id, "today": str(date.today()), "started_at": now(), "spec_hash": spec_hash,
             "frozen": True, "ready_to_test": True, "approved": True, "freeze_run_id": row["run_id"],
             "spec_json": row["spec_json"],
             "rounds": ledger.review_rounds(row["run_id"]) if row["run_id"] else []}
    ledger.log("run_started", {"brief": label, "frozen_spec": spec_hash, "model_mode": settings.model_mode,
                               "data_mode": settings.data_mode}, run_id=run_id)
    t = time.time()
    final = await run_agent(settings, ledger, build_desk(settings, ledger, frozen_only=True), state,
                            "Test the frozen spec.", verbose=verbose, prefix=prefix)
    final["seconds"] = round(time.time() - t, 1)
    ledger.log("run_finished", {"seconds": final["seconds"]}, run_id=run_id)
    return final
