# QRD: Quant Research Desk

A small multi-agent system that takes a published trading idea, writes down how it could fail
**before** testing it, tests it with deterministic code, and reports an honest verdict.

Built with Google's [Agent Development Kit (ADK)](https://adk.dev), the
[Agent2Agent (A2A)](https://a2a-protocol.org) protocol and the
[Model Context Protocol (MCP)](https://modelcontextprotocol.io), following the ideas in Google
Cloud's *Deploy Multi-Agent Architectures* skill path. Models from Google, OpenAI and Anthropic are
mixed per task. Runs locally on Docker Desktop first; Kubernetes and Google Cloud come next.

> **Research only.** No orders, no broker connection, no investment advice. Most ideas should
> fail; a rejected idea is a successful run.

## How it works

```mermaid
flowchart TB
    U([You]) --> LEAD
    subgraph DESK["desk (ADK)"]
        LEAD["desk_lead<br/>SequentialAgent"]
        subgraph LOOP["spec_loop: LoopAgent, max 3 rounds"]
            SW["spec_writer<br/>LLM"]
            SC["spec_check<br/>code"]
            SK["skeptic<br/>LLM, different provider"]
            RG["review_gate<br/>code"]
            SW --> SC --> SK --> RG
        end
        FR["freezer<br/>code: hash + ledger"]
        REP["reporter<br/>code"]
        LEAD --> LOOP --> FR
    end
    subgraph LAB["lab service"]
        QL["quant_lab<br/>LLM router"]
    end
    DMCP[("data MCP server")]
    BMCP["backtest MCP server<br/>engine + verdict gate"]
    LEDGER[("ledger<br/>SQLite")]
    SW -- MCP --> DMCP
    SW -- MCP --> BMCP
    FR -- "A2A over HTTPS<br/>spec hash only" --> QL
    QL -- MCP --> BMCP
    BMCP --> LEDGER
    FR --> LEDGER
    QL --> REP
    LEDGER --> REP
    classDef agent fill:#4285F4,stroke:#1967D2,color:#fff
    classDef code fill:#34A853,stroke:#137333,color:#fff
    classDef data fill:#FBBC04,stroke:#E37400,color:#202124
    classDef human fill:#EA4335,stroke:#B31412,color:#fff
    class SW,SK,QL agent
    class SC,RG,FR,REP,BMCP,LEAD code
    class DMCP,LEDGER data
    class U human
```

Ground rules, enforced in code:

1. **Models propose, code decides.** Backtests, statistics, trial counts and the verdict are deterministic
   ([config/gate.yaml](config/gate.yaml) was committed before the first real run).
2. **The review loop edits specs, never results.** It finishes before any backtest runs.
3. **A frozen spec cannot change.** The lab receives only its SHA-256 hash and reads the spec from the ledger.
4. **Every trial counts.** Earlier studies of the same idea lower the Deflated Sharpe of later ones.
5. **Every model call is priced and capped.** A plugin reserves the worst-case cost before each call and
   blocks it if the budget would be exceeded.

## Run it

Prerequisites: Docker Desktop (with WSL 2 on Windows).

**Offline, no keys, $0** (scripted model replies, synthetic data):

```powershell
docker compose -f docker-compose.yml -f compose.offline.yml -p qrd-offline up -d --build --wait
docker compose -f docker-compose.yml -f compose.offline.yml -p qrd-offline run --rm desk qrd run ideas/vol-managed-equity.md
```

**Live** (real models, real data):

1. Copy `.env.example` to `.env` and add API keys for Gemini, OpenAI and Anthropic. Set a spend limit on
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

## Data and rights

| Source | Use here |
|---|---|
| Kenneth R. French Data Library | Downloaded at run time for private research; copyrighted, never committed or republished |
| FRED / ALFRED | Not used: its terms restrict use in connection with software or machine-learning development and caching |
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
