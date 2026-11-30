"""Studio pipeline: fact sheet (code) -> script loop per format (LLM writes, code checks) -> render (code).

Reached over A2A with a message containing `run_id: <id>`. It reads the run's report and study result
from the shared data volume, so nothing but the run id crosses the service boundary.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, AsyncGenerator

from google.adk.agents import BaseAgent, LlmAgent, LoopAgent, SequentialAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.events import Event
from pydantic import ValidationError

from qrd.desk.agents import _event, _skip_unless
from qrd.desk.parsing import extract_json
from qrd.ledger import Ledger
from qrd.llm import router
from qrd.settings import Settings
from qrd.studio import facts as factsheet
from qrd.studio.script import FORMAT_RULES, WRITER, Script

FORMATS = ("short", "explainer")
MAX_ROUNDS = 3


class FactSheet(BaseAgent):
    settings: Any = None
    ledger: Any = None

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        content = ctx.user_content
        text = " ".join(p.text or "" for p in (content.parts if content and content.parts else []))
        m = re.search(r"run_id:\s*(run-[\w-]+)", text)
        if not m:
            yield _event(self, ctx, "ERROR no run_id in request", state={"facts_ok": False})
            return
        try:
            f = factsheet.build(self.settings, self.ledger, m.group(1))
        except (FileNotFoundError, ValueError, KeyError) as e:
            yield _event(self, ctx, f"ERROR {type(e).__name__}: {e}", state={"facts_ok": False})
            return
        factsheet.save(self.settings, f)
        rep_state = json.loads((self.settings.data_dir / "reports" / f"{f['run_id']}.json")
                               .read_text(encoding="utf-8"))["state"]
        spec = json.loads(rep_state.get("spec_json") or self.ledger.get_spec(rep_state["spec_hash"])["spec_json"])
        spec.get("implementation", {}).pop("code", None)   # the script explains the rule, not the source
        prompt_facts = {k: v for k, v in f.items() if k not in ("curves", "allowed_numbers")}
        yield _event(self, ctx, f"Fact sheet ready for {f['run_id']}.", state={
            "facts_ok": True, "run_id": f"studio:{f['run_id']}", "video_run": f["run_id"],
            "replay_scope": f"studio-{rep_state['spec_hash'][:12]}",   # deterministic across replays
            "facts_json": json.dumps(prompt_facts, indent=1), "spec_json": json.dumps(spec, indent=1),
            "allowed_numbers": f["allowed_numbers"], "facts_full": json.dumps(f)})


def _writer(fmt: str) -> LlmAgent:
    def instruction(ctx: ReadonlyContext) -> str:
        fb = ctx.state.get(f"script_feedback_{fmt}")
        fix = f"\nThe previous draft was rejected. Fix exactly this:\n{fb}\n" if fb else ""
        return WRITER.format(fmt=fmt, fmt_rule=FORMAT_RULES[fmt], fix=fix, facts=ctx.state.get("facts_json", "{}"),
                             spec=ctx.state.get("spec_json", "{}"), schema=json.dumps(Script.model_json_schema()))
    return LlmAgent(name=f"writer_{fmt}", description=f"Writes the {fmt} video script.",
                    model=router.build(router.model_for_role("scriptwriter")), generate_content_config=router.generate_config("scriptwriter"), instruction=instruction,
                    include_contents="none", output_key=f"script_raw_{fmt}",
                    before_agent_callback=_skip_unless("facts_ok", "Skipped: no fact sheet."))


class ScriptCheck(BaseAgent):
    """Schema, format limits and the number check. Leaves the loop when the script is clean."""
    fmt: str = "short"

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        st = ctx.session.state
        if not st.get("facts_ok"):
            yield _event(self, ctx, "No fact sheet.", escalate=True)
            return
        try:
            script = Script.model_validate(extract_json(st.get(f"script_raw_{self.fmt}")))
            if script.format != self.fmt:
                raise ValueError(f"format must be {self.fmt}")
        except (ValueError, ValidationError) as e:
            yield _event(self, ctx, f"{self.fmt} script invalid.", state={f"script_feedback_{self.fmt}": str(e)[:1500]})
            return
        facts = json.loads(st.get("facts_full", "{}"))
        unavailable = sorted({s.kind for s in script.scenes} - set(facts.get("available_scenes", [])))
        if unavailable:
            yield _event(self, ctx, f"{self.fmt} script uses unavailable scenes.", state={
                f"script_feedback_{self.fmt}": f"These scene kinds are not available for this run: {unavailable}"})
            return
        wrong = factsheet.check_claims(script.texts(), facts)
        if wrong:
            yield _event(self, ctx, f"{self.fmt} script misstates the trials.", state={
                f"script_feedback_{self.fmt}": "Wrong claims: " + "; ".join(wrong)})
            return
        bad = factsheet.check_script_numbers(script.texts(), st.get("allowed_numbers", []))
        if bad:
            yield _event(self, ctx, f"{self.fmt} script has unsupported numbers: {', '.join(bad)}", state={
                f"script_feedback_{self.fmt}": "These numbers are not in the fact sheet or spec; remove them or use "
                                               f"allowed values: {', '.join(bad)}"})
            return
        yield _event(self, ctx, f"{self.fmt} script passed checks.", state={
            f"script_{self.fmt}": script.model_dump_json()}, escalate=True)


class Renderer(BaseAgent):
    settings: Any = None
    ledger: Any = None

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        from qrd.studio.render import render
        st = ctx.session.state
        if not st.get("facts_ok"):
            yield _event(self, ctx, "ERROR no fact sheet")
            return
        facts = json.loads(st["facts_full"])
        out, problems = {}, []
        for fmt in FORMATS:
            raw = st.get(f"script_{fmt}")
            if not raw:
                problems.append(f"{fmt}: no script passed the checks in {MAX_ROUNDS} rounds")
                continue
            try:
                path = await asyncio.to_thread(render, self.settings, self.ledger, Script.model_validate_json(raw), facts)
                out[fmt] = str(path)
            except Exception as e:     # rendering problems are reported, never hidden
                problems.append(f"{fmt}: render failed: {type(e).__name__}: {str(e)[:300]}")
        self.ledger.log("videos", {"run": facts["run_id"], "videos": out, "problems": problems},
                        run_id=f"studio:{facts['run_id']}")
        lines = [f"VIDEO {k} {v}" for k, v in out.items()] + [f"PROBLEM {p}" for p in problems]
        yield _event(self, ctx, "\n".join(lines) or "ERROR nothing rendered", state={"videos": out})


def build(settings: Settings, ledger: Ledger) -> SequentialAgent:
    loops = [LoopAgent(name=f"script_loop_{fmt}", max_iterations=MAX_ROUNDS,
                       sub_agents=[_writer(fmt), ScriptCheck(name=f"check_{fmt}", fmt=fmt)]) for fmt in FORMATS]
    return SequentialAgent(name="studio", description="Makes a short video and an explainer from a finished run.",
                           sub_agents=[FactSheet(name="fact_sheet", settings=settings, ledger=ledger), *loops,
                                       Renderer(name="renderer", settings=settings, ledger=ledger)])
