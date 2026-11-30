# The studio, and checking model output

## Studio: from a verdict to two videos

[src/qrd/studio/](../../src/qrd/studio/) is a separate A2A service with its own image (Manim, LaTeX,
ffmpeg). The desk sends it only the run id.

1. **Fact sheet (code):** verdict, checks, Sharpe ratios, drawdowns, trial counts and the monthly curves,
   read from the study result. It also lists which scenes this run can show.
2. **Script loop per format (LLM writes, code checks):** a fixed set of scene kinds (title, statement,
   formula, curves, weights, checks, verdict). Code rejects a script that breaks the format, uses a scene the
   run cannot show, states a number that is not in the fact sheet or the spec (digits or words), or
   misstates how many trials were run. The writer gets the exact reason and tries again, up to 3 times.
3. **Render (code):** Manim draws every chart from the stored data in Google colours; `gpt-4o-mini-tts`
   narrates (cached by text, about 1.5 cents a minute); ffmpeg joins the scenes. The disclaimer scene is
   appended by code, so no script can drop it. Outputs: a 9:16 short and a 16:9 explainer.

A check that earned its place: the first explainer said "penalized across nine trials" (the spec's own
text claimed 9; 3 were run). The number check let it through because nine is a small number; the trial
claim check now catches it.

## Evals: choosing models with evidence

`qrd eval-skeptic` runs candidate models on 12 fixed cases (4 sound specs, 8 with one planted flaw each)
and reports catches, false rejections, provider errors, cost and latency
([src/qrd/evals/cases.py](../../src/qrd/evals/cases.py)).

- The first comparison was invalid: every model rejected every sound spec, because the prompt did not say
  what code already enforces. Adding the fixed protocol (generated from `config/gate.yaml`) fixed that.
- Provider errors (quota, overload) are counted apart from wrong answers, and any error fails the bar.
- Twelve cases is a smoke test, and the prompt was changed after seeing results, so scores are optimistic.

## Routing: one model per role

[config/models.yaml](../../config/models.yaml) maps roles to models; [src/qrd/llm/router.py](../../src/qrd/llm/router.py)
builds them (Gemini via ADK, OpenAI via LiteLLM, Claude via the Anthropic API). Roles today: Spec Writer and
Scout on a cheap long-context Gemini, Skeptic on an OpenAI model chosen by the eval (a different provider from
the writer), lab on the cheapest Gemini, scriptwriter on Gemini. Gemini reasoning effort is set per role,
because thinking tokens are billed as output.
