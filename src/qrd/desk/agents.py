"""The research desk: an ADK agent hierarchy.

desk_lead (SequentialAgent)
├── spec_loop (LoopAgent, at most 3 rounds)
│   ├── spec_writer   LLM, MCP tools: data catalog, strategy families, validate_spec
│   ├── spec_check    code: schema + code rules
│   ├── skeptic       LLM, no tools, sees only the spec (skipped if spec_check failed)
│   └── review_gate   code: approve (exit loop) or send feedback to the next round
├── freezer           code: hash the approved spec and write it to the ledger; a spec with
│                     agent-written code stops here until the owner approves the code
├── quant_lab         remote agent over A2A (separate service)
└── reporter          code: load the study result and write the report

Models write and criticize; code validates, freezes, tests and decides.
"""
from __future__ import annotations

from datetime import date
import json
import re
from typing import Any, AsyncGenerator, Optional

from google.adk.agents import BaseAgent, LlmAgent, LoopAgent, SequentialAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.invocation_context import InvocationContext
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.agents.remote_a2a_agent import RemoteA2aAgent
from google.adk.events import Event, EventActions
from google.adk.tools.mcp_tool.mcp_session_manager import StreamableHTTPConnectionParams
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
from google.genai import types
from pydantic import ValidationError

from qrd.contracts import Critique, StudySpec, code_checks
from qrd.desk import prompts
from qrd.desk.parsing import extract_json
from qrd.hashing import canonical_json, digest
from qrd.ledger import Ledger
from qrd.llm import router
from qrd.settings import Settings

MAX_ROUNDS = 3
APPROVAL_NOTE = "auto-approved: owner pre-approved the first end-to-end run (2026-11-29)"
AUTONOMOUS_APPROVAL = ("auto-approved: owner's standing approval for autonomous research runs within "
                       "the budget cap (2026-11-30)")


def _event(agent: BaseAgent, ctx: InvocationContext, text: str | None = None, *,
           state: dict | None = None, escalate: bool = False) -> Event:
    return Event(author=agent.name, invocation_id=ctx.invocation_id, branch=ctx.branch,
                 content=types.Content(role="model", parts=[types.Part(text=text)]) if text else None,
                 actions=EventActions(state_delta=state or {}, escalate=escalate or None))


def _skip_unless(flag: str, message: str):
    def callback(callback_context: CallbackContext) -> Optional[types.Content]:
        if not callback_context.state.get(flag):
            return types.Content(role="model", parts=[types.Part(text=message)])
        return None
    return callback


# --- LLM agents ------------------------------------------------------------

def _spec_writer_instruction(ctx: ReadonlyContext) -> str:
    s = ctx.state
    fb = s.get("feedback")
    feedback = ("Fix these problems from the previous round:\n" + fb) if fb else "This is the first draft."
    return prompts.SPEC_WRITER.format(today=s.get("today"), brief=s.get("brief"), round=s.get("round", 0) + 1,
                                      max_rounds=MAX_ROUNDS, feedback=feedback, schema=prompts.spec_schema())


def _skeptic_instruction(ctx: ReadonlyContext) -> str:
    code = ctx.state.get("spec_code")
    code_section = (prompts.SKEPTIC_CODE.format(code=code, checks=ctx.state.get("code_checks", 0))
                    if code else "")
    return prompts.SKEPTIC.format(protocol=_protocol(), schema=prompts.critique_schema(),
                                  spec=ctx.state.get("spec_pretty", "{}"), code_section=code_section)


def _protocol() -> str:
    from qrd.data.datasets import CATALOG
    from qrd.quant.gate import load_gate
    from qrd.settings import load
    return prompts.protocol(load_gate(load().config_dir), CATALOG)


def mcp(url: str, tools: list[str]) -> McpToolset:
    from qrd.servers.auth import client_headers
    return McpToolset(connection_params=StreamableHTTPConnectionParams(url=url, timeout=30, sse_read_timeout=300,
                                                                       headers=client_headers()),
                      tool_filter=tools)


def build_spec_writer(settings: Settings) -> LlmAgent:
    return LlmAgent(
        name="spec_writer", model=router.build(router.model_for_role("spec_writer")), generate_content_config=router.generate_config("spec_writer"),
        description="Drafts a StudySpec from a research brief.",
        instruction=_spec_writer_instruction, include_contents="none", output_key="spec_draft",
        before_tool_callback=_limit_validation,
        tools=[mcp(settings.data_mcp_url, ["list_datasets", "describe_dataset"]),
               mcp(settings.backtest_mcp_url, ["list_strategy_families", "validate_spec"])])


MAX_VALIDATIONS = 3


def _limit_validation(tool, args, tool_context) -> Optional[dict]:
    """The prompt asks for at most 3 validate_spec calls per round; this makes it so. Each call
    sends the whole spec, so unlimited retries were the largest cost in a round."""
    if getattr(tool, "name", "") != "validate_spec":
        return None
    key = f"validations_round_{tool_context.state.get('round', 0)}"
    n = tool_context.state.get(key, 0) + 1
    tool_context.state[key] = n
    if n > MAX_VALIDATIONS:
        return {"valid": None, "errors": [f"Validation limit ({MAX_VALIDATIONS}) reached for this round. "
                                          "Reply now with your best spec; code checks it again."]}
    return None


def build_skeptic(model: str | None = None) -> LlmAgent:
    return LlmAgent(
        name="skeptic", model=router.build(model or router.model_for_role("skeptic")),
        description="Adversarial reviewer of research specs.",
        instruction=_skeptic_instruction, include_contents="none", output_key="critique_raw",
        before_agent_callback=_skip_unless("spec_valid", "Skipped review: the spec failed code checks."))


# --- code agents -----------------------------------------------------------

class SpecCheck(BaseAgent):
    """Parse and validate the draft. Code rules cannot be overridden by any reviewer."""
    ledger: Any = None

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        raw = ctx.session.state.get("spec_draft", "")
        errors: list[str] = []
        spec = None
        checks = 0
        try:
            spec = StudySpec.model_validate(_with_code_block(extract_json(raw), raw))
            errors = code_checks(spec, date.fromisoformat(ctx.session.state["today"]))
            from qrd.quant import strategies
            from qrd.data.datasets import synthetic_market
            # check the spec exactly as it will be stored and later run: canonical JSON, keys sorted
            stored = StudySpec.model_validate_json(canonical_json(spec))
            impl = stored.implementation
            if impl.family == "custom":   # runs in the sandbox service, never in this process
                problems, checks = strategies.custom_problems(impl.code, impl.trials, synthetic_market(years=40))
                errors += problems
            else:
                errors += strategies.trial_problems(impl.family, impl.trials)
            want = ctx.session.state.get("expected_idea_id")
            if want and spec.idea_id != want:
                errors.append(f"idea_id: must be {want!r}, the id this idea has in the research queue")
            if self.ledger is not None:
                # Versions count tested designs, which only the ledger knows. Review drafts are not
                # versions; in the first live run the writer bumped the version each round and then
                # claimed trials from "earlier versions" that were never run.
                tested = self.ledger.tested_versions(spec.idea_id)
                rerun = self.ledger.latest_study_for_spec(digest(spec)) is not None
                if spec.version != tested + 1 and not rerun:
                    errors.append(f"version: must be {tested + 1}; {tested} tested version(s) of "
                                  f"'{spec.idea_id}' exist in the ledger and review rounds do not "
                                  "create versions. Do not claim trials from untested versions.")
        except ValidationError as e:
            errors = [f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()][:15]
        except ValueError as e:
            errors = [str(e)]
        if errors or spec is None:
            yield _event(self, ctx, "Spec failed code checks:\n- " + "\n- ".join(errors),
                         state={"spec_valid": False, "spec_errors": errors})
            return
        shown = spec.model_dump(mode="json", exclude_none=True)
        code = shown["implementation"].pop("code", None)
        if code is not None:
            shown["implementation"]["code"] = "(Python source shown separately below)"
        msg = f"Spec passed code checks (hash {digest(spec)[:12]})."
        if code is not None:
            msg += f" Agent-written code passed {checks} look-ahead and repeat-run checks in the sandbox."
        yield _event(self, ctx, msg,
                     state={"spec_valid": True, "spec_errors": [], "spec_json": canonical_json(spec),
                            "spec_pretty": json.dumps(shown, indent=1), "spec_code": code,
                            "code_checks": checks, "spec_hash": digest(spec)})


_PY_BLOCK = re.compile(r"```python\s*\n(.*?)```", re.S)


def _with_code_block(data: dict, raw: str) -> dict:
    """Writers sometimes put custom code in a ```python block next to the JSON instead of inside it."""
    impl = data.get("implementation") if isinstance(data, dict) else None
    if isinstance(impl, dict) and impl.get("family") == "custom" and "def weights" not in (impl.get("code") or ""):
        m = _PY_BLOCK.search(raw or "")
        if m:
            impl["code"] = m.group(1)
    return data


class ReviewGate(BaseAgent):
    """Exit the loop when the spec is valid and has no blocking (or, before the last round, major) issues."""
    ledger: Any = None

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        st = ctx.session.state
        rnd = st.get("round", 0) + 1
        rounds = list(st.get("rounds", []))
        record: dict[str, Any] = {"round": rnd, "spec_hash": st.get("spec_hash") if st.get("spec_valid") else None}
        if not st.get("spec_valid"):
            record.update(outcome="code_errors", errors=st.get("spec_errors"))
            feedback = "Code checks failed:\n- " + "\n- ".join(st.get("spec_errors", []))
            approved = False
        else:
            try:
                crit = Critique.model_validate(extract_json(st.get("critique_raw")))
            except (ValueError, ValidationError) as e:
                crit = None
                record.update(outcome="review_unparseable", error=str(e)[:300])
                feedback = "The review could not be parsed; resubmit the same spec unchanged."
                approved = False
            if crit is not None:
                record.update(outcome=crit.decision, critique=crit.model_dump())
                approved = not crit.blocking and (not crit.major or rnd == MAX_ROUNDS)
                # Last-round approval may leave major issues open; they must show in the report.
                record["open_major"] = len(crit.major) if approved else 0
                feedback = "\n".join(f"- [{i.severity}] {i.category}: {i.description} Fix: {i.fix}"
                                     for i in crit.issues if i.severity != "minor")
        record["approved"] = approved
        rounds.append(record)
        self.ledger.log("review_round", record, run_id=st.get("run_id"))
        state = {"round": rnd, "rounds": rounds, "feedback": feedback, "approved": approved}
        msg = f"Round {rnd}: {'approved' if approved else record['outcome']}."
        if record.get("open_major"):
            msg = f"Round {rnd}: approved on the last round with {record['open_major']} major issue(s) open."
        yield _event(self, ctx, msg, state=state, escalate=approved)


class Freezer(BaseAgent):
    """Write the approved spec to the ledger. From here on it can only be run, not edited."""
    ledger: Any = None

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        st = ctx.session.state
        if not st.get("approved"):
            yield _event(self, ctx, f"No spec approved after {MAX_ROUNDS} rounds; nothing will be tested.",
                         state={"frozen": False, "status": "spec_not_approved"})
            return
        spec = StudySpec.model_validate_json(st["spec_json"])
        self.ledger.freeze_spec(spec_hash=st["spec_hash"], run_id=st.get("run_id"), idea_id=spec.idea_id,
                                version=spec.version, spec_json=st["spec_json"],
                                approval=st.get("approval_note", APPROVAL_NOTE))
        self.ledger.log("spec_frozen", {"spec_hash": st["spec_hash"],
                                        "approval": st.get("approval_note", APPROVAL_NOTE)},
                        run_id=st.get("run_id"))
        from qrd.quant.custom import approval_problem, code_sha256
        if approval_problem(self.ledger, st["spec_hash"], spec) is not None:
            # Agent-written code: the owner reads and approves it before any result exists.
            self.ledger.log("code_awaiting_approval", {"spec_hash": st["spec_hash"],
                                                       "code_sha256": code_sha256(spec.implementation.code)},
                            run_id=st.get("run_id"))
            yield _event(self, ctx, "Spec frozen with agent-written code; it is not tested until the owner "
                                    f"approves the code.\nspec_hash: {st['spec_hash']}",
                         state={"frozen": True, "ready_to_test": False, "status": "awaiting_code_approval"})
            return
        yield _event(self, ctx, f"Spec frozen.\nspec_hash: {st['spec_hash']}",
                     state={"frozen": True, "ready_to_test": True})


def _lab_request(ctx: InvocationContext, agent_name: str, converter) -> tuple[list, Optional[str]]:
    """Send the lab only what it needs: the frozen spec's hash. Nothing else crosses the boundary."""
    text = f"Run the frozen study.\nspec_hash: {ctx.session.state['spec_hash']}"
    part = converter(types.Part(text=text))
    return ([part] if part is not None else []), None


class Reporter(BaseAgent):
    settings: Any = None
    ledger: Any = None

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        from qrd import report   # local import keeps agent construction light
        st = ctx.session.state
        lab_text = ""
        for ev in reversed(ctx.session.events):
            if ev.author == "quant_lab" and ev.content and ev.content.parts:
                lab_text = "\n".join(p.text for p in ev.content.parts if p.text)
                break
        m = re.search(r"STUDY\s+(\S+)\s+VERDICT\s+(\S+)", lab_text)
        path = report.write(self.settings, self.ledger, run_id=st["run_id"], state=dict(st),
                            lab_text=lab_text, lab_study_id=m.group(1) if m else None,
                            lab_verdict=m.group(2) if m else None)
        out = {"report_path": str(path)}
        row = self.ledger.latest_study_for_spec(st["spec_hash"]) if st.get("frozen") else None
        if row:   # the verdict of record comes from the ledger, not from the lab's reply text
            out.update(study_id=row["study_id"], verdict=row["verdict"])
        yield _event(self, ctx, f"Report written: {path}", state=out)


def _studio_request(ctx: InvocationContext, agent_name: str, converter) -> tuple[list, Optional[str]]:
    """The studio gets only the run id; it reads the report from the shared data volume."""
    part = converter(types.Part(text=f"Make the videos.\nrun_id: {ctx.session.state['run_id']}"))
    return ([part] if part is not None else []), None


class StudioCall(BaseAgent):
    """Ask the studio (over A2A) for the videos. A studio failure is logged, never fatal: the
    research result is already in the report."""
    ledger: Any = None

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        st = ctx.session.state
        if not st.get("verdict"):
            yield _event(self, ctx, "Studio skipped: no verdict to explain.")
            return
        try:
            async for ev in self.sub_agents[0].run_async(ctx):
                yield ev
        except Exception as e:
            self.ledger.log("studio_failed", {"error": f"{type(e).__name__}: {str(e)[:300]}"}, run_id=st.get("run_id"))
            yield _event(self, ctx, f"Studio unavailable: {type(e).__name__}")


def build_desk(settings: Settings, ledger: Ledger, frozen_only: bool = False) -> SequentialAgent:
    """The full desk, or with ``frozen_only`` just lab, report and studio for a spec frozen earlier
    (used after the owner approves agent-written code)."""
    from qrd.servers.auth import a2a_client
    lab = RemoteA2aAgent(name="quant_lab", agent_card=settings.lab_card_url, httpx_client=a2a_client(900),
                         description="Runs frozen specs through the deterministic backtest.",
                         context_builder=_lab_request, timeout=900,
                         before_agent_callback=_skip_unless("ready_to_test", "Lab skipped: no spec ready to test."))
    steps: list[BaseAgent] = [lab, Reporter(name="reporter", settings=settings, ledger=ledger)]
    if not frozen_only:
        loop = LoopAgent(name="spec_loop", max_iterations=MAX_ROUNDS, sub_agents=[
            build_spec_writer(settings), SpecCheck(name="spec_check", ledger=ledger), build_skeptic(),
            ReviewGate(name="review_gate", ledger=ledger)])
        steps = [loop, Freezer(name="freezer", ledger=ledger)] + steps
    if settings.studio_card_url:
        studio = RemoteA2aAgent(name="studio", agent_card=settings.studio_card_url, httpx_client=a2a_client(3600),
                                description="Makes the short video and the explainer for a finished run.",
                                context_builder=_studio_request, timeout=3600)
        steps.append(StudioCall(name="studio_call", ledger=ledger, sub_agents=[studio]))
    return SequentialAgent(name="desk_lead", description="Research desk orchestrator.", sub_agents=steps)
