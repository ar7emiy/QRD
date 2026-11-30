"""Research Lead: an LLM coordinator that decides what to scout and which queued idea to test next.

This is the dynamic half of the hierarchy. The desk below it stays a fixed pipeline (a model never
decides to skip review or change a verdict); the Lead only chooses among safe actions, each a tool
whose limits are enforced in code: a budget reserve, a cap on runs and scouts, no re-testing.
"""
from __future__ import annotations

from typing import Any

from google.adk.agents import LlmAgent
from google.adk.tools import FunctionTool

from qrd.desk.agents import AUTONOMOUS_APPROVAL
from qrd.ledger import Ledger
from qrd.llm import router
from qrd.llm.guard import SpendGuard
from qrd.settings import Settings

RESERVE_USD = 1.50          # never start a desk run with less than this left under the cap

INSTRUCTION = """You are the Research Lead. Goal: reach {target} new verdicts from the research queue
in this session, spending as little as possible.

Tools:
- `queue_status()`: queued ideas (best first), what this session has done, budget left.
- `scout_for_ideas(how_many)`: ask the Scout for more ideas when the queue cannot reach the goal.
- `test_idea(idea_id)`: run the full desk on one queued idea (spec, review, frozen backtest, report),
  or backtest an "approved" idea (its agent-written code was approved by the owner).
- `skip_idea(idea_id, reason)`: drop an idea you judge not worth testing (duplicate of a tested idea,
  too vague, or not really about the US stock market).

Work: check the queue; scout if needed; test the most promising idea; repeat until the goal is reached
or a tool says to stop. Prefer ideas that differ from each other. Never test an idea twice. A run that
ends "awaiting owner approval" is not a verdict: it waits for the owner, so move on to another idea.
When done, reply with a short plain summary: each idea tested, its verdict, anything awaiting the
owner's approval, and anything skipped and why."""


class Lead:
    """Holds the session's counters; its methods become the Lead's tools."""

    def __init__(self, settings: Settings, ledger: Ledger, target: int, max_scouts: int = 2,
                 verbose: bool = True):
        self.s, self.ledger, self.target, self.max_scouts, self.verbose = settings, ledger, target, max_scouts, verbose
        self.tested: list[dict] = []
        self.scouts = 0
        self.runs = 0           # every desk run, verdict or not
        self.budget = SpendGuard(settings, ledger).budget

    def _left(self) -> float:
        return self.budget - self.ledger.total_cost()

    def queue_status(self) -> dict[str, Any]:
        """Queued ideas, this session's progress and the budget left."""
        queued = [{"idea_id": i["idea_id"], "title": i["title"], "published": i["published"],
                   "score": i["score"], "why": (i["reason"] or "")[:300]} for i in self.ledger.ideas("queued")]
        approved = [{"idea_id": i["idea_id"], "title": i["title"]} for i in self.ledger.ideas("approved")]
        waiting = [i["idea_id"] for i in self.ledger.ideas("awaiting_approval")]
        return {"queued": queued[:12], "approved_code_ready_to_test": approved,
                "awaiting_owner_approval": waiting, "tested_this_session": self.tested,
                "verdicts_needed": max(self.target - len(self.tested), 0),
                "scouts_left": self.max_scouts - self.scouts, "budget_left_usd": round(self._left(), 2)}

    async def scout_for_ideas(self, how_many: int) -> dict[str, Any]:
        """Run the Scout to find up to ``how_many`` more testable ideas (1 to 5)."""
        from qrd.research.scout import run_scout
        if self.scouts >= self.max_scouts:
            return {"error": "No scout runs left this session."}
        if self._left() < RESERVE_USD:
            return {"error": "Budget reserve reached; stop."}
        self.scouts += 1
        return await run_scout(self.s, self.ledger, want=max(1, min(int(how_many), 5)),
                               verbose=self.verbose, scope=f"scout-{self.scouts}")

    async def test_idea(self, idea_id: str) -> dict[str, Any]:
        """Run the full research desk on one queued idea and return its verdict."""
        from qrd.runtime import run_desk
        from qrd.runtime import run_frozen
        idea = self.ledger.get_idea(idea_id)
        if idea is None or idea["status"] not in ("queued", "approved"):
            return {"error": f"{idea_id!r} is not a queued or approved idea."}
        if self.runs >= self.target + 3:
            return {"error": "Run limit for this session reached; stop."}
        if self._left() < RESERVE_USD:
            return {"error": f"Less than ${RESERVE_USD:.2f} left under the cap; stop."}
        was = idea["status"]
        self.runs += 1
        self.ledger.update_idea(idea_id, status="running")
        spent0 = self.ledger.total_cost()
        try:
            if was == "approved":   # code approved by the owner: backtest the spec frozen earlier
                spec = self.ledger.latest_spec_for_idea(idea_id)
                final = await run_frozen(self.s, self.ledger, spec["spec_hash"], label=f"queue:{idea_id}",
                                         verbose=self.verbose, prefix="    ")
            else:
                final = await run_desk(self.s, self.ledger, idea["brief"], label=f"queue:{idea_id}",
                                       expected_idea_id=idea_id, approval_note=AUTONOMOUS_APPROVAL,
                                       replay_scope=f"desk-{idea_id}", verbose=self.verbose, prefix="    ")
        except Exception as e:    # a failed run is recorded, never retried silently
            self.ledger.update_idea(idea_id, status="failed", reason=f"{type(e).__name__}: {str(e)[:300]}")
            return {"idea_id": idea_id, "error": f"run failed: {type(e).__name__}"}
        if final.get("status") == "awaiting_code_approval":
            self.ledger.update_idea(idea_id, status="awaiting_approval", run_id=final.get("run_id"),
                                    verdict="awaiting code approval")
            return {"idea_id": idea_id, "status": "awaiting owner approval of agent-written code; not a verdict",
                    "run_id": final.get("run_id"), "cost_usd": round(self.ledger.total_cost() - spent0, 4)}
        verdict = final.get("verdict") or ("no spec approved" if not final.get("frozen") else "no result")
        self.ledger.update_idea(idea_id, status="tested" if final.get("verdict") else "failed",
                                run_id=final.get("run_id"), verdict=verdict)
        row = {"idea_id": idea_id, "verdict": verdict, "run_id": final.get("run_id"),
               "report": final.get("report_path"), "cost_usd": round(self.ledger.total_cost() - spent0, 4)}
        if final.get("verdict"):
            self.tested.append(row)
        return row

    def skip_idea(self, idea_id: str, reason: str) -> dict[str, Any]:
        """Drop a queued idea, with the reason recorded."""
        idea = self.ledger.get_idea(idea_id)
        if idea is None or idea["status"] != "queued":
            return {"error": f"{idea_id!r} is not a queued idea."}
        self.ledger.update_idea(idea_id, status="skipped", reason=f"skipped by Research Lead: {reason[:300]}")
        return {"idea_id": idea_id, "status": "skipped"}

    def agent(self) -> LlmAgent:
        return LlmAgent(
            name="research_lead",
            description="Decides what to scout and which queued idea to test next.",
            model=router.build(router.model_for_role("research_lead")), generate_content_config=router.generate_config("research_lead"),
            instruction=INSTRUCTION.format(target=self.target),
            tools=[FunctionTool(self.queue_status), FunctionTool(self.scout_for_ideas),
                   FunctionTool(self.test_idea), FunctionTool(self.skip_idea)],
            output_key="lead_summary",
        )


async def run_research(settings: Settings, ledger: Ledger, target: int = 3, verbose: bool = True) -> dict:
    from qrd.runtime import new_run_id, run_agent
    lead = Lead(settings, ledger, target, verbose=verbose)
    run_id = new_run_id().replace("run-", "research-")
    ledger.log("research_started", {"target": target}, run_id=run_id)
    final = await run_agent(settings, ledger, lead.agent(), {"run_id": run_id, "replay_scope": "lead"},
                            f"Reach {target} new verdicts.", verbose=verbose)
    out = {"run_id": run_id, "tested": lead.tested, "scouts": lead.scouts,
           "summary": final.get("lead_summary", ""), "spent_usd": round(ledger.total_cost(), 4)}
    ledger.log("research_finished", {k: v for k, v in out.items() if k != "summary"}, run_id=run_id)
    return out
