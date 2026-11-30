# QRD: Quant Research Desk

A multi-agent research desk that finds recent trading ideas on its own, writes down how each could
fail **before** testing it, tests it with deterministic code on real market data, reports an honest
verdict, and turns the result into a short video and a longer explainer of the strategy's math.

Built with Google's [Agent Development Kit (ADK)](https://adk.dev), the
[Agent2Agent (A2A)](https://a2a-protocol.org) protocol and the
[Model Context Protocol (MCP)](https://modelcontextprotocol.io), following the ideas in Google
Cloud's *Deploy Multi-Agent Architectures* skill path. Models from Google and OpenAI are mixed per
task (Anthropic is supported). The same containers run on Docker Desktop, local Kubernetes and GKE.

> **Research only.** No orders, no broker connection, no investment advice. Most ideas should
> fail; a rejected idea is a successful run.

**Status (2026-11-30):** one unattended session scouted recent arXiv papers and produced 3 verdicts on real data; a fourth idea needed agent-written code, which ran in the sandbox and was backtested after the owner approved it; [scripts/acceptance.ps1](scripts/acceptance.ps1) passed all 12 checks twice (tests, publication check, offline demo, sandbox self-check, and replays on fresh Docker Compose and Kubernetes environments reproducing every verdict and spec hash at $0, the code path in its required order included); the same replay ran on GKE and the cluster was torn down. A guided tour of the system is in [docs/guide/qrd-guide.html](docs/guide/qrd-guide.html).

## How it works

```mermaid
flowchart TB
    CRON([CronJob or you]) --> RL
    subgraph RESEARCH["research loop (ADK)"]
        RL["research_lead<br/>LLM coordinator"]
        SCR["scout screener<br/>LLM"]
        RD["scout reader<br/>LLM, one per paper"]
        ADM["admit<br/>code: arXiv id, date, duplicates"]
        RL -- scout_for_ideas --> SCR --> ADM
        SCR --> RD --> ADM
    end
    subgraph DESK["desk (ADK, fixed pipeline)"]
        subgraph LOOP["spec_loop: LoopAgent, max 3 rounds"]
            SW["spec_writer<br/>LLM"]
            SC["spec_check<br/>code: schema, dates,<br/>programs run, version"]
            SK["skeptic<br/>LLM, other provider"]
            RG["review_gate<br/>code"]
            SW --> SC --> SK --> RG
        end
        FR["freezer<br/>code: hash + ledger;<br/>custom code waits for owner"]
        REP["reporter<br/>code"]
        LOOP --> FR
    end
    RL -- test_idea --> LOOP
    subgraph LAB["lab service (A2A)"]
        QL["quant_lab<br/>LLM router"]
    end
    subgraph STUDIO["studio service (A2A)"]
        SWR["scriptwriter<br/>LLM"]
        CHK["script check<br/>code: numbers, claims"]
        RND["render<br/>code: Manim, TTS, ffmpeg"]
        SWR --> CHK --> RND
    end
    LMCP[("literature MCP<br/>arXiv")]
    DMCP[("data MCP<br/>Ken French")]
    BMCP["backtest MCP<br/>engine, blocks,<br/>look-ahead test, gate"]
    LEDGER[("ledger<br/>ideas, specs, trials,<br/>studies, costs, approvals")]
    SBX["sandbox<br/>runs agent-written code:<br/>no keys, no data, no network"]
    OWNER([owner: qrd approve])
    SCR -- MCP --> LMCP
    RD -- MCP --> LMCP
    SW -- MCP --> DMCP
    SW -- MCP --> BMCP
    FR -- "A2A over HTTPS<br/>spec hash only" --> QL
    QL -- MCP --> BMCP
    SC -- "custom code" --> SBX
    BMCP -- "custom code" --> SBX
    OWNER -- "approves code hash" --> LEDGER
    BMCP --> LEDGER
    ADM --> LEDGER
    FR --> LEDGER
    LEDGER --> REP
    REP -- "A2A over HTTPS<br/>run id only" --> SWR
    classDef agent fill:#4285F4,stroke:#1967D2,color:#fff
    classDef code fill:#34A853,stroke:#137333,color:#fff
    classDef data fill:#FBBC04,stroke:#E37400,color:#202124
    classDef human fill:#EA4335,stroke:#B31412,color:#fff
    class RL,SCR,RD,SW,SK,QL,SWR agent
    class ADM,SC,RG,FR,REP,BMCP,CHK,RND,SBX code
    class LMCP,DMCP,LEDGER data
    class CRON,OWNER human
```

Ground rules, enforced in code:

1. **Models propose, code decides.** Backtests, statistics, trial counts and the verdict are deterministic
   ([config/gate.yaml](config/gate.yaml) was committed before the first real run).
2. **The review loop edits specs, never results.** It finishes before any backtest runs.
3. **A frozen spec cannot change.** The lab receives only its SHA-256 hash and reads the spec from the ledger.
4. **Every trial counts, once.** Earlier studies of the same idea lower the Deflated Sharpe of later ones;
   replays are not new trials.
5. **No look-ahead.** Every trial's signals are re-computed with future returns scrambled at three points;
   a trial whose past signals change is refused. Agent-written code gets a stronger test: four cut points,
   later rows changed and removed, and a repeat run.
6. **Every model call is priced and capped.** A plugin reserves the worst case before each call and blocks it
   if the cap would be crossed.
7. **Videos only say what the data say.** Every number in a script must come from the study; trial counts
   are checked exactly; charts are drawn from the data, not from the script.
8. **Services authenticate to each other** with a per-environment token; A2A traffic is HTTPS.
9. **Agent-written code runs only in the sandbox, and only after you approve it.** When no fixed family or
   building-block program can express a paper's rule, the Spec Writer may write it as one Python function.
   It runs in a separate container with no keys, no data and no network, must pass the look-ahead tests,
   and is not backtested until you have read it and approved its exact hash, before any result exists
   ([docs/learning/10-agent-written-code.md](docs/learning/10-agent-written-code.md)).

## Results

Every verdict so far is **reject**. That is the expected outcome for most published ideas, and the
reports say why in plain numbers.

**Autonomous session, 2026-11-30** (`qrd research --target 3`, about 25 minutes, $1.43 in model calls).
The Research Lead ran the Scout twice; the Scout read 14 recent arXiv papers, judged 10 untestable with
this data (futures panels, single stocks, intraday prices, macro predictors, theory only) and queued 4.
One never got an approved spec; three were frozen and tested. Each strategy below was written by the Spec
Writer as a building-block program, not as new engine code.

| Idea (source, first posted) | Primary rule | Sharpe 1990-2016 / holdout | Failed checks | Report |
|---|---|---|---|---|
| EWMA trend following (Sepp and Lucic, [arXiv:2607.19497](https://arxiv.org/abs/2607.19497), July 2026) | long when the 250-day average of volatility-scaled returns is above the 20-day one | 0.28 / 0.14 | Deflated Sharpe 0.79, alpha t -1.17, holdout below exposure-matched | [17df](reports/run-20261130T130144Z-17df.md) |
| Dampened time-series momentum (Butler, Zawadzki and Butler, [arXiv:2611.15646](https://arxiv.org/abs/2611.15646), Nov 2026) | long when the 1-year risk-adjusted return is positive, scaled down when it is extreme | 0.60 / 0.53 | alpha t 0.59, holdout below exposure-matched | [0dd6](reports/run-20261130T130805Z-0dd6.md) |
| Short-term trend ensemble (Benhamou et al., [arXiv:2507.15876](https://arxiv.org/abs/2507.15876), July 2025) | exposure from clipped 10 to 60-day trend scores | 0.28 / 0.71 | Deflated Sharpe 0.84, alpha t -1.12 | [d5ea](reports/run-20261130T131528Z-d5ea.md) |

Buy and hold over the same periods: Sharpe 0.45 / 0.70. Each run also produced a vertical short and a
landscape explainer (kept out of git: their charts plot series derived from licensed data).

**First agent-written strategy, 2026-11-30.** The one idea the session could not specify, adaptive
volatility control (Devanathan et al., [arXiv:2603.01298](https://arxiv.org/abs/2603.01298), March 2026),
was run again once the code path existed. Its rule is a feedback controller: exposure targets 15%
volatility and corrects itself from the strategy's own realized volatility, which no building-block
program can express. The Spec Writer wrote it as a Python function. It passed 27 look-ahead checks in the
sandbox and was frozen after three review rounds with 7 major issues open. The owner read it and approved
it, and only then was it backtested ($0.28 in all, videos included). Unlevered, unlike the paper.

| Idea | Primary rule | Sharpe 1990-2016 / holdout | Failed checks | Reports |
|---|---|---|---|---|
| Adaptive volatility control | weight = min(e^kappa x 15% / EWMA vol, 1); kappa is a leaky, saturated controller on the strategy's own realized volatility | 0.49 / 0.61 | alpha t 0.48, holdout below exposure-matched (0.61 vs 0.70) | [frozen, parked](reports/run-20261130T212621Z-ca36.md), [tested](reports/run-20261130T214117Z-a8c4.md) |

It passed the Deflated Sharpe gate (0.99) and cut the holdout drawdown from 34% to 21%, but its
returns are explained by market exposure (beta 0.68, average weight 0.89). The same rule with the feedback
switched off (trial 3) did about as well: holdout Sharpe 0.59.

**First manual run, 2026-11-29.** Unlevered volatility-managed US equity: **reject** (alpha t-stat 0.64; the
gate needs 2.0). It cut the holdout drawdown from 34% to 16% and nudged the Sharpe ratio up, which is not
the same as skill. [Report](reports/run-20261129T173333Z-4a24.md). Not a replication: Moreira and Muir scale
by inverse variance with leverage, the engine by inverse volatility capped at 1.

What to keep in mind:
- **Specs frozen with open issues.** The Skeptic often still had major issues in round 3; the rule allows
  majors on the last round, and each report lists them.
- **Recent papers are not out-of-sample here.** Their authors saw most of 1990 to 2025; the reports show the
  period after publication separately, and the prospective period is the real test.
- **Model costs are upper bounds** (cache discounts ignored). Recorded replies replay the session at $0.

## Run it

Prerequisites: Docker Desktop (with WSL 2 on Windows). On Windows, run these commands in PowerShell:
Git Bash rewrites paths like `/data/...` into Windows paths before Docker sees them.

**Offline, no keys, $0** (scripted model replies, synthetic data):

```powershell
docker compose -f docker-compose.yml -f compose.offline.yml -p qrd-offline up -d --build --wait
docker compose -f docker-compose.yml -f compose.offline.yml -p qrd-offline run --rm desk qrd run ideas/vol-managed-equity.md
```

**Replay the recorded autonomous session, $0** (real data, recorded model replies, silent narration):

```powershell
$env:QRD_MODEL_MODE="replay"; $env:QRD_REPLAY_DIR="/app/recordings/research-official"; $env:QRD_LITERATURE_MODE="cache"
docker compose -p qrd-replay up -d --build --wait
docker compose -p qrd-replay run --rm desk qrd research --target 3
```

**Live** (real models, real data):

1. Copy `.env.example` to `.env`: add API keys for Gemini and OpenAI (Anthropic is optional; the default roles
   do not use it), a random `QRD_INTERNAL_TOKEN`, and `QRD_BUDGET_USD`. Use paid tiers: Gemini's free tier
   allows 20 requests per model per day and may use your prompts to improve Google products. Set a spend
   limit in each provider's console too. Each environment keeps its own ledger, so each has its own cap.
2. Start the services and run:

```powershell
docker compose up -d --build --wait
docker compose run --rm desk qrd smoke                          # one call per provider
docker compose run --rm desk qrd research --target 3            # scout, test, report, videos
docker compose run --rm desk qrd run ideas/vol-managed-equity.md   # one brief through the desk
docker compose run --rm desk qrd queue                          # every idea the Scout looked at, and why
docker compose run --rm desk qrd costs
```

When a run ends "awaiting owner approval", the spec contains agent-written code. Read it, then decide:

```powershell
docker compose run --rm desk qrd show-code <hash>     # the rules, the trials, the code, the Skeptic's review
docker compose run --rm desk qrd approve <hash>       # type "approve" to record your approval of that exact code
docker compose run --rm desk qrd test <hash>          # backtest, report, videos
```

Reports, results, videos and the ledger live in the `qrd-data` volume under `/data`. Copy them out with
`docker compose cp lab:/data/reports ./reports`.

**Kubernetes** (Docker Desktop's cluster) and **GKE**: see [docs/learning/06-kubernetes.md](docs/learning/06-kubernetes.md)
and [docs/learning/07-gke.md](docs/learning/07-gke.md).

```powershell
.\scripts\k8s.ps1 up
.\scripts\k8s.ps1 mode replay /app/recordings/research-official
.\scripts\k8s.ps1 run qrd research --target 3
```

**Acceptance** (everything above, checked, $0): `.\scripts\acceptance.ps1`.

**Without Docker** (development): `python -m venv .venv`, `pip install -e .[dev]`, `pytest`.

## Choosing models

Agents ask for a role; [config/models.yaml](config/models.yaml) maps roles to models and prices.
`qrd eval-skeptic` runs every candidate on a fixed test set of 4 sound and 8 deliberately flawed specs
([src/qrd/evals/cases.py](src/qrd/evals/cases.py)) and reports catches, false rejections, cost and
latency. The cheapest model that clears the bar becomes the Skeptic. Twelve cases is a smoke test,
not a benchmark.

Results on 2026-11-29 (bar: at least 6/8 flaws caught, at most 1/4 sound specs rejected, no errors):

| Model | Caught | Sound specs rejected | Cost, 12 cases | Seconds per case |
|---|---|---|---|---|
| gpt-6-luna | 3/8 | 0/4 | $0.014 | 15.5 |
| gemini-3.5-flash-lite | 1/8 | 0/4 | $0.011 | 1.1 |
| **gpt-6.1-terra** (chosen) | **6/8** | **0/4** | **$0.079** | 16.3 |
| gpt-6.2-sol | 7/8 | 0/4 | $0.107 | 9.6 |

gemini-3.8-flash and gemini-4-argon hit quota limits and have no valid score yet; Claude models are
not tested yet. Both passing models missed the spec whose only benchmark is T-bills. The Skeptic
prompt gained the fixed evaluation protocol after a first run in which every model rejected every
sound spec, so these cases are no longer unseen.

## Data and rights

| Source | Use here |
|---|---|
| Kenneth R. French Data Library | Downloaded at run time for private research; copyrighted, never committed or republished |
| FRED / ALFRED | Not used, not even as an aggregator: its terms restrict use in connection with software or machine-learning development and caching |
| Primary US agencies (BLS, BEA, Federal Reserve Board, Treasury, Census) | The source for any macro data: pulled directly from the issuing agency. Each agency's terms are checked before first use. Point-in-time values must come from the agency's own release archives, because later revisions replace history |
| arXiv | Metadata (CC0) stored and shared; paper text read for research only, per arXiv's API terms, kept in the private data volume, never committed or served |
| Broker or platform market data | Not used in the public repo |

Results built on licensed data stay private unless the rights allow sharing.

## Layout

```
src/qrd/research/  Research Lead (LLM coordinator) and Scout (screener + per-paper readers)
src/qrd/desk/      the desk: spec loop, code checks, freezer, reporter, studio call
src/qrd/lab/       Quant Lab agent and its A2A server
src/qrd/studio/    fact sheet, script checks, Manim rendering, narration; A2A server
src/qrd/servers/   MCP servers (data, backtest, literature) and service-token auth
src/qrd/quant/     engine, building blocks, custom-code rules and look-ahead tests, strategies, study, gate
src/qrd/sandbox/   the only place agent-written code runs: HTTP service, per-call worker with limits
src/qrd/data/      Ken French download, arXiv client
src/qrd/llm/       model routing and the spend guard plugin
config/            models, roles, prices, budget, reasoning levels, gate thresholds
ideas/             hand-written research briefs
recordings/        model replies (and arXiv metadata) for $0 replays
reports/           published run reports
k8s/               Kubernetes base, local and GKE overlays, Job template
scripts/           k8s.ps1, gke.ps1, acceptance.ps1, check_public.py
docs/learning/     notes on every part of the stack, tied to this code
docs/build-log.md  what was built, what broke, how it was fixed
```

## License

Apache 2.0 for the code in this repository. Third-party data keeps its own terms.
