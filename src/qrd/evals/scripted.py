"""Hand-written model replies for the offline demo and CI.

These are scripted, not recorded: they prove the plumbing (agents, MCP, A2A, freezing,
backtest, gate, report) without any API key. Recordings of real runs live in
recordings/<name>/ and are produced with QRD_MODEL_MODE=record.
"""
from __future__ import annotations

import json
from pathlib import Path

from google.adk.models.llm_response import LlmResponse
from google.genai import types

from qrd.contracts import Critique, StudySpec
from qrd.evals.cases import clean_spec
from qrd.hashing import digest


def _write(root: Path, agent: str, n: int, resp: LlmResponse) -> None:
    p = root / agent / f"{n:03d}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(resp.model_dump_json(exclude_none=True, indent=1), encoding="utf-8")


def _text(t: str) -> LlmResponse:
    return LlmResponse(content=types.Content(role="model", parts=[types.Part(text=t)]))


def build(root: Path) -> str:
    spec = StudySpec.model_validate(clean_spec())
    h = digest(spec)
    _write(root, "spec_writer", 1, _text("```json\n" + json.dumps(spec.model_dump(mode="json"), indent=1) + "\n```"))
    crit = Critique(decision="approve", summary="Scripted review for the offline demo; not a real review.",
                    issues=[])
    _write(root, "skeptic", 1, _text("```json\n" + crit.model_dump_json() + "\n```"))
    _write(root, f"lab-{h[:12]}/quant_lab", 1, LlmResponse(content=types.Content(role="model", parts=[
        types.Part(function_call=types.FunctionCall(id="scripted-1", name="run_study", args={"spec_hash": h}))])))
    _write(root, f"lab-{h[:12]}/quant_lab", 2, _text("STUDY scripted VERDICT see-ledger\nScripted lab reply: the ledger holds the real verdict."))
    return h
