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
