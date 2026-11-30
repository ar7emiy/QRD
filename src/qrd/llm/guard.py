"""ADK plugin applied to every model call in a runner.

1. Budget: before each call, reserve the worst-case cost (estimated prompt plus the
   maximum output). If spent + reserve would exceed the cap, the call is not made.
2. Cost log: after each call, record tokens and cost in the ledger.
3. Record / replay: in ``record`` mode every response is saved; in ``replay`` mode
   saved responses are returned instead of calling any provider, so the whole
   pipeline runs offline at zero cost.
"""
from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
from typing import Optional

from google.adk.agents.callback_context import CallbackContext
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.genai import types

from qrd.ledger import Ledger
from qrd.llm import router
from qrd.settings import Settings


def _model_name(req: LlmRequest) -> str:
    name = req.model or "unknown"
    return name.split("/", 1)[1] if name.startswith(("openai/", "anthropic/")) else name


def usage_cost(model: str, resp: LlmResponse) -> tuple[int, int, float]:
    u = resp.usage_metadata
    if u is None:
        return 0, 0, 0.0
    prompt = u.prompt_token_count or 0
    if u.total_token_count:
        out = max(u.total_token_count - prompt, 0)        # includes thinking for every provider
    else:
        out = (u.candidates_token_count or 0) + (u.thoughts_token_count or 0)
    p = router.price(model)
    return prompt, out, (prompt * p["input"] + out * p["output"]) / 1e6


class SpendGuard(BasePlugin):
    def __init__(self, settings: Settings, ledger: Ledger, budget_usd: float | None = None):
        super().__init__(name="qrd_spend_guard")
        self.settings = settings
        self.ledger = ledger
        cfg = router.model_config(settings.config_dir)
        self.budget = budget_usd if budget_usd is not None else (
            settings.budget_usd if settings.budget_usd is not None else float(cfg["budget_usd"]))
        self.max_out = int(cfg["max_output_tokens"])
        self._calls: dict[tuple[str, str], int] = defaultdict(int)
        self._last_model: dict[tuple[str, str], str] = {}

    def _replay_path(self, agent: str, n: int, scope: str | None = None) -> Path:
        # A session may set state["replay_scope"] so several runs in one process (or one lab
        # serving many specs) keep separate recordings. No scope keeps the original layout.
        base = self.settings.replay_dir / scope if scope else self.settings.replay_dir
        return base / agent / f"{n:03d}.json"

    def _key(self, ctx: CallbackContext) -> tuple[str, str]:
        return (ctx.session.id if ctx.session else "-", ctx.agent_name)

    async def before_model_callback(self, *, callback_context: CallbackContext,
                                    llm_request: LlmRequest) -> Optional[LlmResponse]:
        key = self._key(callback_context)
        self._calls[key] += 1
        model = _model_name(llm_request)
        self._last_model[key] = model
        run_id = callback_context.state.get("run_id")
        if self.settings.model_mode == "replay":
            path = self._replay_path(key[1], self._calls[key], callback_context.state.get("replay_scope"))
            if not path.exists():
                return LlmResponse(error_code="REPLAY_MISSING",
                                   error_message=f"No recorded response at {path}")
            resp = LlmResponse.model_validate_json(path.read_text(encoding="utf-8"))
            self.ledger.record_call(run_id=run_id, agent=key[1], model=model, mode="replay",
                                    input_tokens=0, output_tokens=0, cost_usd=0.0, ok=True)
            return resp
        p = router.price(model)
        est_prompt = len(llm_request.model_dump_json(exclude_none=True)) // 3
        reserve = (est_prompt * p["input"] + self.max_out * p["output"]) / 1e6
        spent = self.ledger.total_cost()
        if spent + reserve > self.budget:
            msg = (f"Budget stop: spent ${spent:.4f} + worst-case ${reserve:.4f} for {model} "
                   f"would exceed the ${self.budget:.2f} cap")
            self.ledger.record_call(run_id=run_id, agent=key[1], model=model, mode="blocked",
                                    input_tokens=0, output_tokens=0, cost_usd=0.0, ok=False, note=msg)
            return LlmResponse(error_code="BUDGET_EXCEEDED", error_message=msg,
                               content=types.Content(role="model", parts=[types.Part(text=msg)]))
        return None

    async def after_model_callback(self, *, callback_context: CallbackContext,
                                   llm_response: LlmResponse) -> Optional[LlmResponse]:
        if self.settings.model_mode == "replay" or llm_response.partial:
            return None
        key = self._key(callback_context)
        model = self._resolve(self._last_model.get(key) or llm_response.model_version or "unknown", key[1])
        prompt, out, cost = usage_cost(model, llm_response)
        self.ledger.record_call(run_id=callback_context.state.get("run_id"), agent=key[1], model=model,
                                mode=self.settings.model_mode, input_tokens=prompt, output_tokens=out,
                                cost_usd=cost, ok=llm_response.error_code is None,
                                note=llm_response.error_message or "")
        if self.settings.model_mode == "record":
            path = self._replay_path(key[1], self._calls[key], callback_context.state.get("replay_scope"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(llm_response.model_dump_json(exclude_none=True, indent=1), encoding="utf-8")
        return None

    async def on_model_error_callback(self, *, callback_context: CallbackContext,
                                      llm_request: LlmRequest, error: Exception) -> Optional[LlmResponse]:
        self.ledger.record_call(run_id=callback_context.state.get("run_id"), agent=callback_context.agent_name,
                                model=_model_name(llm_request), mode=self.settings.model_mode,
                                input_tokens=0, output_tokens=0, cost_usd=0.0, ok=False,
                                note=f"{type(error).__name__}: {str(error)[:300]}")
        return None

    @staticmethod
    def _resolve(reported: str, agent: str) -> str:
        """Providers report versioned names; map back to a priced name."""
        models = router.model_config()["models"]
        if reported in models:
            return reported
        for name in sorted(models, key=len, reverse=True):
            if reported.startswith(name) or reported.endswith(name):
                return name
        raise KeyError(f"Cannot price model {reported!r} used by {agent}; add it to config/models.yaml")
