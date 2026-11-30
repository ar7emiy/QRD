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
        FR["freezer<br/>code: hash + ledger"]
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
    LEDGER[("ledger<br/>ideas, specs, trials,<br/>studies, costs")]
    SCR -- MCP --> LMCP
    RD -- MCP --> LMCP
    SW -- MCP --> DMCP
    SW -- MCP --> BMCP
    FR -- "A2A over HTTPS<br/>spec hash only" --> QL
    QL -- MCP --> BMCP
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
    class ADM,SC,RG,FR,REP,BMCP,CHK,RND code
    class LMCP,DMCP,LEDGER data
    class CRON human
```

Ground rules, enforced in code:

1. **Models propose, code decides.** Backtests, statistics, trial counts and the verdict are deterministic
   ([config/gate.yaml](config/gate.yaml) was committed before the first real run).
2. **The review loop edits specs, never results.** It finishes before any backtest runs.
3. **A frozen spec cannot change.** The lab receives only its SHA-256 hash and reads the spec from the ledger.
4. **Every trial counts, once.** Earlier studies of the same idea lower the Deflated Sharpe of later ones;
   replays are not new trials.
5. **No look-ahead.** Every trial's signals are re-computed with future returns scrambled at three points;
   a trial whose past signals change is refused.
6. **Every model call is priced and capped.** A plugin reserves the worst case before each call and blocks it
   if the cap would be crossed.
7. **Videos only say what the data say.** Every number in a script must come from the study; trial counts
   are checked exactly; charts are drawn from the data, not from the script.
8. **Services authenticate to each other** with a per-environment token; A2A traffic is HTTPS.

## First result (2026-11-29)

**Unlevered volatility-managed US equity: REJECT.** Full report:
[reports/run-20261129T173333Z-4a24.md](reports/run-20261129T173333Z-4a24.md).

| | Strategy (primary, 22-day vol) | Buy and hold | Same average exposure, constant |
|---|---|---|---|
| Sharpe, 1990 to 2016 | 0.51 | 0.45 | 0.45 |
| Sharpe, holdout 2016 to 2025 | 0.76 | 0.70 | 0.70 |
| Max drawdown, holdout | 16% | 34% | 27% |

It cut drawdowns and nudged the Sharpe ratio up, but its four-factor alpha is not distinguishable from
zero (t = 0.64; the gate needs 2.0). It passed the other four checks.

What to keep in mind:
- **Not a replication.** Moreira and Muir scale by inverse *variance* with leverage; the engine scales by
  inverse *volatility*, capped at 1. The Skeptic flagged this; the report says so.
- **Frozen with open issues.** The Skeptic still had 4 major issues in round 3; the rule allows majors on
  the last round. Two were false claims in the spec text (data called point-in-time; "9 trials" from
  review drafts that were never run). The code charged the 3 real trials. Code checks now enforce the
  version number from the ledger.
- The Deflated Sharpe check compares with cash, so any equity exposure passes it. The alpha and
  exposure-matched checks are what test skill.
- Cost of the run: $0.23 for 19 model calls. The recorded replies in
  [recordings/live-2026-11-29](recordings/live-2026-11-29) replay offline at $0 to the same frozen spec
  and verdict. The review trail differs slightly with today's code, because a check added after the
  run rejects one draft; the original trail is in the report.

## Run it

Prerequisites: Docker Desktop (with WSL 2 on Windows). On Windows, run these commands in PowerShell:
Git Bash rewrites paths like `/data/...` into Windows paths before Docker sees them.

**Offline, no keys, $0** (scripted model replies, synthetic data):

```powershell
docker compose -f docker-compose.yml -f compose.offline.yml -p qrd-offline up -d --build --wait
docker compose -f docker-compose.yml -f compose.offline.yml -p qrd-offline run --rm desk qrd run ideas/vol-managed-equity.md
```

**Live** (real models, real data):

1. Copy `.env.example` to `.env` and add API keys for Gemini and OpenAI (Anthropic is optional; the
   default roles do not use it). Use paid tiers: Gemini's free tier allows 20 requests per model per
   day and may use your prompts to improve Google products. Set a spend limit on
   each key in the provider's console too. `QRD_BUDGET_USD` is the system's own hard cap.
2. Start the services and run:

```powershell
docker compose up -d --build --wait
docker compose run --rm desk qrd smoke
docker compose run --rm desk qrd eval-skeptic
docker compose run --rm desk qrd run ideas/vol-managed-equity.md
```

Reports land in the `qrd-data` volume under `/data/reports/`. Copy one out with
`docker compose cp lab:/data/reports ./reports`.

**Without Docker** (development): `python -m venv .venv`, `pip install -e .[dev]`, then start
`python -m qrd.servers.data_mcp`, `python -m qrd.servers.backtest_mcp` and `python -m qrd.lab.server`
in three terminals and run `qrd run ideas/vol-managed-equity.md`. Tests: `pytest`.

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
| Broker or platform market data | Not used in the public repo |

Results built on licensed data stay private unless the rights allow sharing.

## Layout

```
src/qrd/desk/      ADK agents for the desk (loop, gates, freezer, reporter)
src/qrd/lab/       Quant Lab agent and its A2A server
src/qrd/servers/   MCP servers: data catalog, backtest
src/qrd/quant/     engine, strategies, study, verdict gate, validation statistics
src/qrd/llm/       model routing and the spend guard plugin
config/            models, prices, budget, gate thresholds
ideas/             research briefs
recordings/        model replies for offline replay
docs/learning/     notes on Docker, ADK, MCP and A2A tied to this code
```

## License

Apache 2.0 for the code in this repository. Third-party data keeps its own terms.
