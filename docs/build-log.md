# Build log

Source material for the build video. Every entry should trace to a commit, a test or the ledger.

## 2026-11-29: Phases 0 to 2, offline

**Setup**
- Repo `ar7emiy/QRD`, branch `phase-0-2-first-e2e`. Pinned: google-adk 2.15.1 (a2a extra), a2a-sdk 1.3.1,
  mcp 2.3.0, litellm 1.111.1, anthropic 2.14.0, Python 3.13.
- Docker Desktop failed to start: stale socket files from 2025 in `%LOCALAPPDATA%\Docker\run`, undeletable
  from Windows. Removed from WSL; engine 28.3.2 up, Compose 2.38.2.

**Decisions**
- Three services plus two MCP servers. A2A only at the desk/lab boundary.
- The verdict is code: thresholds in `config/gate.yaml`, committed before any real-data backtest.
- The lab receives a spec hash, not a spec, so nothing can alter a spec in transit.
- Models are chosen per role from `config/models.yaml`; the Skeptic is chosen by a 12-case test set.
- Spend guard reserves worst-case cost before each call (estimated prompt + 8,192 output tokens) and blocks
  calls that would cross the cap. Recorded cost ignores cache discounts, so it is an upper bound.
- Ken French data downloaded at run time, never committed. FRED left out over its terms, including as
  an aggregator: macro data comes straight from the issuing agency (BLS, BEA, Fed Board, Treasury,
  Census), whose terms are checked one by one (owner decision, 2026-11-29).

**Things that broke, and fixes**
| Problem | Fix |
|---|---|
| Look-ahead test missed a deliberately cheating strategy (random shock sometimes kept signs) | Deterministic shock (negate and triple later returns) and compare signals directly |
| `anthropic` not installed by ADK | Added and pinned |
| Compose built one image tag three times in parallel | One service owns the build |
| ADK A2A refused `http://lab:8201` | Local CA and HTTPS for the lab |
| Python 3.13 rejected the certificate (`Missing Authority Key Identifier`) | Added key-identifier extensions; test now does a real strict handshake |
| Private project names in the first commit | Amended before any push; private plans moved to gitignored `private/` |

**Verified**
- 16 tests pass (engine timing, leverage clipping, look-ahead perturbation incl. a cheat it must catch,
  parameter validation, study on synthetic data, prior trials lowering the Deflated Sharpe, JSON
  extraction, all eval cases schema-valid, trial limits, budget block with no key and no network, TLS).
- Offline end to end in Docker Compose: spec, review, freeze, A2A over HTTPS, MCP `run_study`,
  code verdict, report. Verdict on synthetic data: reject (alpha t-stat 1.23 < 2.0). $0.
- Ken French daily data: 1926-11-03 to 2026-09-30, 26,237 rows, no gaps.

## 2026-11-29: First live runs

**Smoke test.** Gemini and OpenAI calls priced and logged. Anthropic rejected every call (account had
no credits), so Claude is backlogged.

**Skeptic comparison, attempt 1: invalid.** gpt-6.2-sol and gpt-6.1-terra caught 8/8 flaws but rejected
4/4 sound specs. Their reasons showed the prompt never stated the protocol code enforces (holdout split,
gates, what `mkt` and `rf` are), and the dataset note "updates monthly with a lag" read as a look-ahead
problem. Gemini scores were empty: `gemini-4-argon` returned 429 (no quota), `gemini-3.8-flash` 503
(overloaded), and the eval counted provider errors as wrong answers.

Fixes: the Skeptic prompt now includes the protocol, generated from `config/gate.yaml` and the dataset
catalog; the dataset note explains timing; Gemini calls retry on 5xx; the eval counts provider errors
separately and a model with any error cannot pass.

**Attempt 2.** gpt-6.1-terra passed (6/8 caught, 0/4 false, $0.079) and became the Skeptic; gpt-6.2-sol
also passed (7/8, $0.107). Both missed the T-bill-only benchmark case. Gemini models failed again: the
key was on the free tier (20 requests per model per day). The owner moved it to a paid project; a smoke
call during the exhausted window then succeeded. Until then, Gemini calls (smoke pings and the public
test specs only) had gone through the free tier, against the paid-tier plan.

**First live end-to-end run** (`run-20261129T173333Z-4a24`, 380 s, $0.23, 19 calls): Spec Writer
gemini-3.8-flash, Skeptic gpt-6.1-terra, lab gemini-3.5-flash-lite, real Ken French data 1990 to 2025.
Two revise rounds, frozen in round 3. Verdict **reject**: alpha t-stat 0.64 < 2.0; the other four checks
passed. Holdout Sharpe 0.76 vs 0.70 buy and hold, max drawdown 16% vs 34%.

Reading the report found three problems, fixed or disclosed:
| Problem | Fix |
|---|---|
| Round 3 left 4 major issues open (allowed on the last round), but the report showed "revise" next to a frozen spec without saying so | Gate records open majors; report states the spec was frozen with them |
| The writer bumped `version` each round and claimed "9 trials" from drafts that never ran; it also called the data point-in-time | Code check: version must be 1 + tested versions in the ledger (identical reruns allowed); writer prompt told to copy the dataset's notes |
| Called a Moreira and Muir replication, but the engine scales by inverse volatility, not inverse variance | Family description says so; an inverse-variance variant is backlog, and its trials will count against this idea |

**Replay.** The recorded replies reproduce the run offline in 3 s at $0: same spec hash, same study,
same verdict. With the version check added afterwards, replay still ends at the same frozen spec and
verdict, but the check rejects the round 2 draft, the Skeptic is skipped that round, and later recorded
critiques shift by one. Replays check the pipeline, not a fixed transcript; the original transcript is
in the report.

**Windows gotcha.** In Git Bash, `QRD_REPLAY_DIR=/data/...` reached the container as
`C:/Program Files/Git/data/...` (MSYS path conversion). Run Docker commands from PowerShell, or set
`MSYS_NO_PATHCONV=1`.

Spend to date: about $0.79 of the $10 cap.

**Not yet done**
- Claude models in the Skeptic comparison; gemini-3.8-flash and gemini-4-argon scores on a paid key.
- Inverse-variance variant (version 2 of the idea).

**Backlog**
- Claude models: the Anthropic API account has no credits, so Claude is out of the first runs. Options
  later: buy API credits, call Claude through Vertex AI on Google Cloud (billed to the GCP project), or
  a local CLI route.

## 2026-11-30: autonomy, building blocks, studio, Kubernetes

Owner decisions: build to the acceptance criteria; model-API cap raised to $25 (split per environment,
since each has its own ledger); GKE with a $10 budget alert and same-day teardown; push to a branch now;
commits rewritten to the GitHub no-reply address before the first push.

**Building blocks.** Strategies can be programs of backward-looking operations instead of hand-written
families. Test: a dynamic-trend program built from blocks matches an independent loop written straight
from the paper (Goulding, Harvey and Mazzoleni) to 0.0 difference over 427 months. A semantic slip found
on the way: carrying a monthly "no decision" forward to daily days refilled it with last month's weight.

**Look-ahead test on every study.** Each trial is re-run with later returns scrambled at three cut points
before a study; a trial whose earlier signals change is refused.

**Scout.** First version read 13 full papers in one conversation: about $1 per run, because every turn
re-sent all earlier text. Split into a screener plus one fresh reader session per paper: about $0.24.
First runs queued nothing: most recent q-fin papers need data the desk lacks. Two changes: a rule tested
on another single equity index counts as an out-of-sample US test; and arXiv's terms were read in full
(they allow using paper content for research, not serving it), so paper text is read regardless of licence
but never committed or published.

**Bugs found by running it**
| Problem | Fix |
|---|---|
| A frozen program failed in the backtest with "undefined step". First diagnosis (the writer changed the spec after validating) was wrong: frozen specs are stored with sorted keys, and the engine ran steps in key order. It cost the first official research run two of its three ideas | Programs run in dependency order (key order no longer matters, cycles rejected); the desk checks the spec exactly as stored |
| The Spec Writer returned nothing in four rounds: at "medium" reasoning it spent ~15,700 tokens thinking and hit the 16,384 output cap | Spec Writer reasoning set to "low" |
| Gemini had no output cap: one turn produced 19,000 tokens, the guard assumed 8,192 | `max_output_tokens` and a reasoning level per Gemini role |
| The writer called `validate_spec` up to 6 times a round, sending the whole spec each time | At most 3, enforced in a tool callback |
| A literal `{"program": ...}` in a prompt broke `str.format` | Escaped; a test renders every prompt |
| Two A2A services would overwrite one TLS certificate | One local CA under a lock; a certificate per service |
| Recordings collided when several runs share a process | Per-run recording scopes (`desk-<idea>`, `lab-<spec hash>`, `studio-<spec hash>`) |
| Kubernetes "replay" quietly ran live ($0.48): PowerShell 5.1 strips quotes from JSON arguments, so the ConfigMap patch never applied | Patch from a file; refuse to restart unless the ConfigMap changed |
| The Kubernetes Secret copied the $25 cap from `.env` | Secret holds only keys; each environment's cap is in its ConfigMap |
| Videos: text off the edge of the vertical frame, "2,000" year labels, overlapping legend, chart lines not moving with their axes, glyphs misplaced by Manim's centred Paragraph | Fit-to-frame, plain labels, vertical legend, one group per chart, centred lines |
| An explainer said "nine trials" (the spec's own false claim; 3 were run) | Exact check on trial claims; number words are checked too |

**Studio.** First videos for the volatility run: a 60 s vertical short and a 2.5 min explainer, every
number checked against the study, charts drawn from the data, narration about 1.5 cents a minute.

**Kubernetes.** All five services as Deployments with probes on Docker Desktop's cluster; a full live
desk run plus videos completed as a Job (that was the accidental live run).

**Auth.** A per-environment service token on every MCP and A2A service; agent cards stay public.

**Official run, second try.** Fresh project `qrd-official`, recorded: 2 Scout runs, 14 papers read, 4 ideas
queued, 3 verdicts (all reject), $1.43, about 25 minutes. One explainer was missing: the studio's checker
rejected three correct drafts ("two-hundred" read as 102, "0.786 across 4 trials" read as a trial count,
a value stored with 4 decimals missing from the whitelist). Fixed with tests in both directions; the
explainer re-made.

**Publication check false positive.** The scope name `desk-ewma-trend-following-us-market` contains
`sk-` followed by 20+ characters, the shape of an OpenAI key. The pattern now requires a word boundary.

**Windows PowerShell 5.1 and `Stop`.** Under `$ErrorActionPreference = "Stop"`, any redirected stderr
from docker or kubectl becomes a terminating error, so the acceptance script died at its second step.
The scripts now use `Continue` and check exit codes.

**GKE.** New project billed to the owner's chosen account, $10 budget alert, images in Artifact
Registry, Autopilot cluster. kubectl could not authenticate until `gke-gcloud-auth-plugin` was installed;
the winget-installed CLI refuses component installs non-interactively until `CLOUDSDK_PYTHON` points at
a copy of its bundled Python (`gcloud components copy-bundled-python`).

**GKE replay.** First attempt ran live ($0.12): `gke.ps1 deploy` built the Secret from the whole `.env`,
whose `QRD_MODEL_MODE=live` overrode the ConfigMap. Fixed twice over (Secret holds only keys; ConfigMap
listed last in `envFrom`). After a namespace reset the replay reproduced all three verdicts and spec
hashes on GKE at $0, with both videos per run; the lab pod was deleted on purpose and replaced in 8 s.

**Teardown.** Deleting the cluster left the data volume's disk behind (a billable resource); `verify`
caught it. `teardown` now deletes the namespace first and removes leftover `pvc-` disks. Final state:
no clusters, disks or images in the project.

## Agent-written strategy code (2026-11-30)

**Why.** In the unattended session, one of four queued ideas (adaptive volatility control,
arXiv:2603.01298) ended "no spec approved": its controller feeds the strategy's own realized volatility
back into the next weight, and building-block programs have no recursion. So the Spec Writer may now
write a rule as one Python function (`family: "custom"`), behind four layers: code rules, a sandbox
service, stronger look-ahead tests, and the owner's approval before any backtest
(docs/learning/10-agent-written-code.md).

**numpy and the import guard.** The worker gives the strategy an import function that knows only numpy,
pandas and math. The first real strategy then failed on `.std()`: numpy's C code imports
`numpy._core._methods` through the builtins of the calling frame, which is the strategy's. The runtime
guard now allows numpy and pandas submodules; the static rules still stop the strategy importing them.

**Shell quoting.** Several patch scripts written as bash heredocs failed to parse in the tool's shell
(an apostrophe count problem). Patches went into files instead.

**Isolation, checked from inside.** In the running sandbox container: only the service token in the
environment, no `/data`, writes to `/app` fail, `1.1.1.1:443` unreachable, other services do not resolve.
From the desk, a causal strategy passed 18 checks in 19 s, a full-sample-mean cheat failed 16, and a
strategy calling `open` was refused before running.

**The first real one.** Adaptive volatility control, run again in the recorded `qrd-official`
environment with its own recording scope (`desk-adaptive-vol-feedback-control-code`), so the original
session still replays as it happened. The Spec Writer chose `custom` on its first draft. Three Skeptic
rounds moved the controller onto the engine's real timing and added the cash leg to its feedback
return; the spec froze with 7 majors open and stopped at "Awaiting owner approval" ($0.23). After the
owner approved it, `qrd test` ran the look-ahead suite again on real data (27 checks) and the gate
rejected it: alpha t 0.48, holdout Sharpe 0.61 against 0.70 for the exposure-matched portfolio.

**Studio on a test-only run.** The studio read the spec from the run's state, which a `qrd test` run
did not carry, so both the fact sheet and the script step failed. Both now fall back to the ledger's
frozen copy, test runs carry the spec, and the scriptwriter is not shown the code. Videos made.

**Acceptance.** The script gained a sandbox self-check and a code-path replay on Compose and Kubernetes,
which uses `qrd spec-status` to prove the order: parked, approved, then tested. The first full run passed
all 12 checks, but the Compose replay of the code path made no videos (3 shorts, not 4). The check
then required only 3, so it passed anyway. The video check now requires one pair per verdict.
A repro on a fresh Compose project made both videos, and a second full run passed all 12 with 4 shorts
and 4 explainers on both platforms. The first miss is unexplained: the studio answered within seconds
and the log filter hid its reply. The filter now shows studio lines.
