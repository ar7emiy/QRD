# The autonomous research loop

`qrd research --target 3` (or the Kubernetes CronJob) runs without anyone watching:

```
Research Lead (LLM coordinator, tools enforced in code)
  ├─ scout_for_ideas ─> Scout
  │     screener (LLM + literature MCP search) ─> shortlist
  │     code: on arXiv? posted since 2022? already known?   (drops the rest before anything is read)
  │     reader per paper (LLM, fresh session, paper text) ─> brief or "untestable, because ..."
  │     code: admit to the queue; facts in the brief header come from arXiv, not the model
  ├─ test_idea ─> the desk (fixed pipeline): spec loop ─> freeze ─> lab (A2A) ─> report ─> studio (A2A)
  └─ skip_idea ─> recorded with a reason
```

## Two kinds of hierarchy, on purpose

- The **Research Lead** is an `LlmAgent` coordinator: it decides what to do next (scout, test, skip).
  That is where flexibility helps.
- The **desk** below it is a `SequentialAgent` of fixed steps: no model can decide to skip review or
  change a verdict.
- Every Lead tool has limits in code: a budget reserve ($1.50), a run cap, a scout cap, and an idea can
  never be tested twice.

## Sources and their terms

- arXiv's API terms allow automated search and storing metadata (CC0), and using paper content "for your
  own personal use, or for research purposes"; serving papers to others is not allowed. So paper text is
  read for research, cached in the private data volume, never committed or published, and every brief
  records the paper's licence. Requests are spaced at least 3 seconds apart, as arXiv asks.
- Macro data, if an idea needs it, comes straight from the issuing agency (BLS, BEA, Federal Reserve Board,
  Treasury), never from an aggregator such as FRED.

## What "testable" means here

Only daily US market and T-bill returns plus the size, value and momentum factors are available, and the
account is long-or-cash on the market. A rule a paper tested on another single equity index, using only
that index's returns and the calendar, may be applied to the US market as an out-of-sample test. Most
recent papers need data the desk does not have (futures panels, macro predictors, single stocks,
intraday prices); the Scout says so and logs them as untestable rather than stretching them.

## Building blocks instead of new code

When no fixed strategy family fits, the Spec Writer writes the rule as a program of backward-looking
operations ([src/qrd/quant/blocks.py](../../src/qrd/quant/blocks.py)): trailing and expanding statistics,
lags, state-conditional means, periodic re-estimation, calendar inputs. Programs are data, frozen in the
spec hash; the engine evaluates them; every trial passes the look-ahead test at three cut points before a
study runs, and the desk's code check runs every program before freezing it.

## Replays

Every model reply is recorded per scope (`scout-1`, `scout-1-read3`, `desk-<idea>`, `lab-<spec hash>`,
`studio-<spec hash>`), and the arXiv metadata the run used ships with the recording. Replaying it on a
fresh volume reaches the same queue, specs and verdicts at $0; narration falls back to silence.
