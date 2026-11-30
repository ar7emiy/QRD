# Agent Development Kit (ADK) in this project

ADK 2.15.1 (Python). An agent is either an **LLM agent** (a model with instructions and tools) or a
**workflow agent** that runs other agents in a fixed pattern. Custom agents are plain Python.

## The hierarchy

All in [src/qrd/desk/agents.py](../../src/qrd/desk/agents.py):

| Agent | Type | Why this type |
|---|---|---|
| `desk_lead` | `SequentialAgent` | The order is fixed; no model should decide it. |
| `spec_loop` | `LoopAgent(max_iterations=3)` | Write, check, review, repeat until approved or out of rounds. |
| `spec_writer` | `LlmAgent` with MCP tools | Turns a brief into a spec; calls `validate_spec` itself before answering. |
| `spec_check`, `review_gate`, `freezer`, `reporter` | custom `BaseAgent` | Decisions that must be deterministic. |
| `skeptic` | `LlmAgent`, no tools | Reviews only the spec text, so it cannot be steered by the writer's reasoning. |
| `quant_lab` | `RemoteA2aAgent` | A different service; see the A2A notes. |

## Patterns worth copying

- **State, not chat, carries data.** `output_key="spec_draft"` writes a model's reply into session state;
  code agents read `ctx.session.state` and write back with `EventActions(state_delta=...)`.
- **Leaving a loop:** a sub-agent yields an event with `actions.escalate=True` (`ReviewGate`).
  `SequentialAgent` ignores escalation, so it only ends the loop.
- **Skipping an agent:** a `before_agent_callback` that returns content replaces the agent's run
  (the Skeptic is skipped when code checks fail, saving a paid call).
- **Instructions as functions:** `instruction=_skeptic_instruction` builds the prompt from state each time.
  Function instructions bypass `{placeholder}` templating, which matters when the prompt contains JSON.
- **`include_contents="none"`:** the agent sees its instruction and current tool calls, not the whole
  conversation. Used for both the writer and the Skeptic.
- **Plugins apply to every agent in a runner:** [src/qrd/llm/guard.py](../../src/qrd/llm/guard.py) hooks
  `before_model_callback` (budget, replay), `after_model_callback` (cost log, record) and
  `on_model_error_callback`.

## Mixing model providers

[src/qrd/llm/router.py](../../src/qrd/llm/router.py): Gemini through ADK's `Gemini` class, Claude through
`AnthropicLlm` (Anthropic API, not Vertex), OpenAI through `LiteLlm`. Each agent gets its own model.
Token usage differs by provider (thinking tokens are reported separately by some); we price
`total - prompt` as output so all three are counted the same way.

## Try it

```powershell
.venv\Scripts\activate
qrd smoke                                   # needs keys: one call per provider
qrd eval-skeptic --models claude-haiku-5-5  # one candidate on the 12-case test set
pytest tests/test_desk.py -k budget         # watch the plugin block a call with no key and no network
```
