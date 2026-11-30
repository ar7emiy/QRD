"""Scout: searches recent papers and turns testable ones into briefs for the research queue.

The model proposes; code checks every candidate before it reaches the queue:
- the arXiv id must exist, and its first-posted date (from arXiv) must be on or after ``since``;
- a paper already in the queue is never queued twice;
- facts in the brief header (title, authors, link, date, licence) are written by code from arXiv
  metadata, not by the model.
Rejected and untestable candidates are logged too, so every attempt stays on record.
"""
from __future__ import annotations

import json

from google.adk.agents import LlmAgent
from google.adk.agents.readonly_context import ReadonlyContext
from pydantic import BaseModel, Field, ValidationError

from qrd.data.literature import Arxiv, NotCached
from qrd.desk.agents import mcp
from qrd.desk.parsing import extract_json
from qrd.ledger import Ledger
from qrd.llm import router
from qrd.settings import Settings

SINCE = "2022-01-01"


class Candidate(BaseModel):
    arxiv_id: str = Field(pattern=r"^\d{4}\.\d{4,5}$")
    idea_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{2,63}$")
    testable: bool
    score: float = Field(ge=0, le=1, description="How promising and how cleanly testable, 0 to 1")
    reason: str = Field(min_length=20, description="Why it is or is not testable here")
    brief_markdown: str = Field(default="", description="Required when testable")


class ScoutReport(BaseModel):
    candidates: list[Candidate] = Field(max_length=14)
    searches: list[str] = Field(default_factory=list)


class Pick(BaseModel):
    arxiv_id: str = Field(pattern=r"^\d{4}\.\d{4,5}$")
    why: str = Field(min_length=10)


class Shortlist(BaseModel):
    shortlist: list[Pick] = Field(max_length=10)
    searches: list[str] = Field(default_factory=list)


CAPABILITIES = """What the desk can test:
- Data: daily US stock market total return, 1-month T-bill return, and daily SMB, HML and Mom factor
  returns, from 1926. No individual stocks, options, VIX, futures, intraday prices, news, macro series,
  other countries or other asset classes.
- Trading: the US market index versus T-bills only, weight between 0 and 1 (no leverage, no shorting),
  daily, weekly or monthly rebalancing, next-close execution, trading costs.
- Rules: fixed families, or programs of building blocks: trailing and expanding statistics, lags,
  state-conditional averages, periodic re-estimation, calendar inputs (trading day of month, days left
  in month, month, weekday), factor returns as signals.
An idea is testable if its rule can be computed from those inputs and the paper gives enough detail to
write it down (windows, thresholds, rebalancing). A rule the paper tested on another single equity index
or on equity index futures, using only that index's own returns and the calendar, counts as testable:
applying it to the US market is an out-of-sample test, and the brief must say so."""

SCREEN = """You are the Scout's screener on a quantitative research desk. Find papers first posted on
arXiv on or after {since} whose trading rule this desk could test.

{capabilities}

Run 6 to 10 searches with `search_papers` (since="{since}"). A plain query of up to four words is searched
as a phrase; combine phrases with arXiv syntax, for example abs:"trend following" OR abs:"moving average".
Cover: market timing, trend following and moving averages, time-series momentum, volatility timing or
targeting, drawdown or stop-loss rules, calendar and seasonal effects (turn of the month, Halloween,
weekday), momentum crashes, equity index return predictability from past returns.
Ignore papers already in the queue: {known}

Shortlist up to {n} papers most likely to be testable, best first. Reply with only one ```json fenced block:
{schema}"""

READ = """You are the Scout's reader on a quantitative research desk. Decide whether this one paper's
trading rule can be tested here, and if so write the research brief.

{capabilities}

Paper: {title} (arXiv:{arxiv_id}, first posted {published})
Abstract: {abstract}

Call `paper_text` once with arxiv_id "{arxiv_id}". If it returns no text, judge from the abstract alone and
mark the idea untestable unless the abstract states the complete rule.

If testable, write `brief_markdown` in this format (plain text, no tables):
{example}

Brief rules: describe only what the paper says; quote no more than one short phrase; give the exact rule
(signals, windows, thresholds, rebalancing) so a spec can implement it; state the long-or-cash US-market
adaptation and whether the US test is out-of-sample for the paper; list 2 to 4 trials with a primary;
set the historical window 1990 to the end of 2025. Choose a short lowercase idea_id with hyphens.

Reply with only one ```json fenced block matching:
{schema}"""


# The format every brief follows (a copy of ideas/vol-managed-equity.md, kept in the package so it
# is available wherever the code is installed).
EXAMPLE_BRIEF = """# Brief: volatility-managed US equity exposure

**Origin:** replication of a published result, adapted to an unlevered cash account.

**Source:** Alan Moreira and Tyler Muir, "Volatility-Managed Portfolios", NBER Working Paper 22208
(https://www.nber.org/papers/w22208), Journal of Finance 2017.

**Claim to test:** scaling equity exposure inversely to recent realized volatility raises
return per unit of risk, because volatility is persistent while expected returns do not rise
proportionally when volatility rises.

**Our constraints:**
- US stock market index versus T-bills only (dataset `ff_us_market_daily`).
- No leverage, no shorting: weight between 0 and 1. The paper's levered version is not testable here;
  say how that changes what the test can show.
- Decisions at a close, trades no earlier than the next close; trading costs included.
- A small, predeclared set of lookbacks, with the primary fixed before testing.
- Historical window from 1990 to the end of 2025; the prospective (paper-forward) period starts after today.

**What would count against it:** no factor-adjusted alpha, no improvement over a constant portfolio
with the same average exposure, or the effect disappearing after costs or in the holdout."""


def _known(ledger: Ledger) -> str:
    rows = [i for i in ledger.ideas() if i["source"] == "arxiv"]
    return ", ".join(i["source_id"] for i in rows) or "none yet"


def build_screener(settings: Settings, ledger: Ledger, want: int) -> LlmAgent:
    def instruction(ctx: ReadonlyContext) -> str:
        return SCREEN.format(since=SINCE, capabilities=CAPABILITIES, known=_known(ledger), n=want + 4,
                             schema=Shortlist.model_json_schema())
    return LlmAgent(name="scout", description="Searches recent papers and shortlists testable ones.",
                    model=router.build(router.model_for_role("scout")), generate_content_config=router.generate_config("scout"), instruction=instruction,
                    tools=[mcp(settings.literature_mcp_url, ["search_papers"])], output_key="shortlist_raw")


def build_reader(settings: Settings, paper) -> LlmAgent:
    text = READ.format(capabilities=CAPABILITIES, title=paper.title, arxiv_id=paper.arxiv_id,
                       published=paper.published, abstract=paper.abstract, example=EXAMPLE_BRIEF,
                       schema=Candidate.model_json_schema())
    return LlmAgent(name="scout_reader", description="Reads one paper and writes a brief if testable.",
                    model=router.build(router.model_for_role("scout")), generate_content_config=router.generate_config("scout"), instruction=lambda ctx: text,
                    include_contents="none",
                    tools=[mcp(settings.literature_mcp_url, ["paper_text"])], output_key="candidate_raw")


def _header(p, licence: str) -> str:
    authors = ", ".join(p.authors[:6]) + (" et al." if len(p.authors) > 6 else "")
    return (f"<!-- written by code from arXiv metadata -->\n"
            f"**Paper:** {p.title}. {authors}. arXiv:{p.arxiv_id}, first posted {p.published} ({p.url}).\n"
            f"**Licence:** {licence or 'arXiv default'}. **publication_date:** {p.published}\n\n")


def admit(settings: Settings, ledger: Ledger, raw: str | None) -> dict:
    """Check the Scout's reply and write accepted ideas to the queue. Pure code, no model."""
    out = {"queued": [], "untestable": [], "rejected": []}
    try:
        report = ScoutReport.model_validate(extract_json(raw))
    except (ValueError, ValidationError) as e:
        out["rejected"].append({"reason": f"unparseable scout reply: {str(e)[:200]}"})
        return out
    ax = Arxiv(settings.literature_dir, settings.literature_mode, seed_dirs=settings.literature_seeds)
    for c in report.candidates:
        try:
            p = ax.paper(c.arxiv_id)
            licence = ax.license(c.arxiv_id)
        except (ValueError, NotCached) as e:
            out["rejected"].append({"arxiv_id": c.arxiv_id, "reason": f"not verifiable on arXiv: {e}"})
            continue
        if p.published < SINCE:
            out["rejected"].append({"arxiv_id": c.arxiv_id, "reason": f"first posted {p.published}, before {SINCE}"})
            continue
        if ledger.source_known("arxiv", c.arxiv_id):
            out["rejected"].append({"arxiv_id": c.arxiv_id, "reason": "already in the queue"})
            continue
        idea_id, n = c.idea_id, 2
        while ledger.get_idea(idea_id):
            idea_id, n = f"{c.idea_id[:60]}-{n}", n + 1
        brief = _header(p, licence) + c.brief_markdown.strip()
        if c.testable and len(c.brief_markdown) < 300:
            out["rejected"].append({"arxiv_id": c.arxiv_id, "reason": "marked testable but the brief is too short"})
            continue
        if c.testable:
            brief += f"\n\n**Use idea_id:** {idea_id}\n"
        ledger.add_idea(idea_id=idea_id, source="arxiv", source_id=c.arxiv_id, title=p.title, url=p.url,
                        published=p.published, score=c.score, brief=brief, reason=c.reason)
        if not c.testable:
            ledger.update_idea(idea_id, status="skipped")
            out["untestable"].append({"idea_id": idea_id, "arxiv_id": c.arxiv_id, "reason": c.reason})
        else:
            (settings.ideas_dir / f"{idea_id}.md").write_text(brief, encoding="utf-8")
            out["queued"].append({"idea_id": idea_id, "arxiv_id": c.arxiv_id, "title": p.title,
                                  "published": p.published, "score": c.score})
    ledger.log("scout_admitted", {k: len(v) for k, v in out.items()} | {"searches": report.searches})
    return out


async def run_scout(settings: Settings, ledger: Ledger, want: int = 3, verbose: bool = True,
                    scope: str = "scout-1") -> dict:
    """Screen, filter in code, then read each shortlisted paper in its own fresh session.

    ``scope`` names this Scout run's recordings; give each run in a session its own. Reading papers in
    separate sessions keeps every model call small: no paper's text is re-sent with the next one.
    """
    from qrd.runtime import new_run_id, run_agent
    run_id = new_run_id().replace("run-", "scout-")
    final = await run_agent(settings, ledger, build_screener(settings, ledger, want),
                            {"run_id": run_id, "replay_scope": scope},
                            f"Shortlist up to {want + 4} papers.", verbose=verbose, prefix="  ")
    pre_rejected: list[dict] = []
    try:
        shortlist = Shortlist.model_validate(extract_json(final.get("shortlist_raw")))
    except (ValueError, ValidationError) as e:
        ledger.log("scout_admitted", {"queued": 0, "untestable": 0, "rejected": 1}, run_id=run_id)
        return {"queued": [], "untestable": [], "run_id": run_id,
                "rejected": [{"reason": f"unparseable shortlist: {str(e)[:200]}"}]}
    ax = Arxiv(settings.literature_dir, settings.literature_mode, seed_dirs=settings.literature_seeds)
    candidates: list[dict] = []
    seen: set[str] = set()
    for k, pick in enumerate(shortlist.shortlist[: want + 4], start=1):
        if pick.arxiv_id in seen:
            continue
        seen.add(pick.arxiv_id)
        try:
            paper = ax.paper(pick.arxiv_id)
        except (ValueError, NotCached) as e:
            pre_rejected.append({"arxiv_id": pick.arxiv_id, "reason": f"not verifiable on arXiv: {e}"})
            continue
        if paper.published < SINCE or ledger.source_known("arxiv", pick.arxiv_id):
            pre_rejected.append({"arxiv_id": pick.arxiv_id,
                                 "reason": "already in the queue" if paper.published >= SINCE
                                 else f"first posted {paper.published}, before {SINCE}"})
            continue
        try:
            st = await run_agent(settings, ledger, build_reader(settings, paper),
                                 {"run_id": run_id, "replay_scope": f"{scope}-read{k}"},
                                 "Read the paper and decide.", verbose=verbose, prefix="    ")
        except Exception as e:     # one unreadable paper must not end the whole Scout run
            pre_rejected.append({"arxiv_id": pick.arxiv_id, "reason": f"reader failed: {type(e).__name__}: {str(e)[:160]}"})
            continue
        try:
            candidates.append(Candidate.model_validate(extract_json(st.get("candidate_raw"))).model_dump())
        except (ValueError, ValidationError) as e:
            pre_rejected.append({"arxiv_id": pick.arxiv_id, "reason": f"unparseable reader reply: {str(e)[:160]}"})
    report = json.dumps({"candidates": candidates, "searches": shortlist.searches})
    result = admit(settings, ledger, report)
    result["rejected"] = pre_rejected + result["rejected"]
    result["run_id"] = run_id
    return result
