"""Scout: searches recent papers and turns testable ones into briefs for the research queue.

The model proposes; code checks every candidate before it reaches the queue:
- the arXiv id must exist, and its first-posted date (from arXiv) must be on or after ``since``;
- a paper already in the queue is never queued twice;
- facts in the brief header (title, authors, link, date, licence) are written by code from arXiv
  metadata, not by the model.
Rejected and untestable candidates are logged too, so every attempt stays on record.
"""
from __future__ import annotations

from google.adk.agents import LlmAgent
from google.adk.agents.readonly_context import ReadonlyContext
from pydantic import BaseModel, Field, ValidationError

from qrd.data.literature import Arxiv, NotCached
from qrd.desk.agents import mcp
from qrd.desk.parsing import extract_json
from qrd.ledger import Ledger
from qrd.llm import router
from qrd.settings import REPO_ROOT, Settings

SINCE = "2022-01-01"


class Candidate(BaseModel):
    arxiv_id: str = Field(pattern=r"^\d{4}\.\d{4,5}$")
    idea_id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{2,63}$")
    testable: bool
    score: float = Field(ge=0, le=1, description="How promising and how cleanly testable, 0 to 1")
    reason: str = Field(min_length=20, description="Why it is or is not testable here")
    brief_markdown: str = Field(default="", description="Required when testable")


class ScoutReport(BaseModel):
    candidates: list[Candidate] = Field(max_length=12)
    searches: list[str] = Field(default_factory=list)


INSTRUCTION = """You are the Scout on a quantitative research desk. Find trading ideas first posted on
arXiv on or after {since} that this desk can test honestly, and write a research brief for each.

What the desk can test (call `list_datasets` and `list_strategy_families` to see details):
- Data: daily US stock market total return, 1-month T-bill return, and daily SMB, HML and Mom
  factor returns, from 1926. No individual stocks, options, VIX, futures, intraday prices, news,
  other countries or other asset classes.
- Trading: the US market index versus T-bills only, weight between 0 and 1 (no leverage, no
  shorting), daily, weekly or monthly rebalancing, next-close execution, trading costs.
- Rules: fixed families, or programs of building blocks (trailing and expanding statistics, lags,
  state-conditional averages, calendar inputs such as trading day of month, factor returns as signals).

An idea is testable only if the paper's rule can be computed from those inputs, either exactly or as a
faithful long-or-cash version for the US market, and the paper gives enough detail to write it down
(windows, thresholds, rebalancing). If the rule needs anything else, mark it untestable and say why.

Steps:
1. Run 4 to 8 searches with `search_papers` (since="{since}"). A plain query of up to four words is
   searched as a phrase; combine phrases with arXiv syntax, for example
   abs:"trend following" OR abs:"time series momentum". Topics worth covering: market timing, trend
   following, volatility timing or targeting, calendar or turn-of-the-month effects, drawdown
   control, equity premium or stock market return predictability.
2. Skip papers already in the queue: {known}
3. For up to 6 promising papers, call `paper_text`. When it returns no text (licence), judge from the
   abstract alone, and mark the idea untestable unless the abstract states the full rule.
4. Pick at most {want_plus} candidates, including untestable ones you looked at closely.

For each testable candidate write `brief_markdown` in this format (plain text, no tables):
{example}

Rules for briefs: describe only what the paper says; quote no more than one short phrase; name the
paper's own sample and findings only if you read them; state the long-or-cash adaptation; list a small
set of trials with a primary; set the historical window 1990 to the end of 2025.

Reply with only one ```json fenced block matching this schema:
{schema}
"""


def _known(ledger: Ledger) -> str:
    rows = [i for i in ledger.ideas() if i["source"] == "arxiv"]
    return ", ".join(i["source_id"] for i in rows) or "none yet"


def build_scout(settings: Settings, ledger: Ledger, want: int) -> LlmAgent:
    example = (REPO_ROOT / "ideas" / "vol-managed-equity.md").read_text(encoding="utf-8")

    def instruction(ctx: ReadonlyContext) -> str:
        return INSTRUCTION.format(since=SINCE, known=_known(ledger), want_plus=want + 3, example=example,
                                  schema=ScoutReport.model_json_schema())

    return LlmAgent(
        name="scout",
        description="Finds recent, testable trading ideas and writes research briefs.",
        model=router.build(router.model_for_role("scout")),
        instruction=instruction,
        tools=[mcp(settings.literature_mcp_url, ["search_papers", "paper_text"]),
               mcp(settings.data_mcp_url, ["list_datasets"]),
               mcp(settings.backtest_mcp_url, ["list_strategy_families"])],
        output_key="scout_raw",
    )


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
    ax = Arxiv(settings.literature_dir, settings.literature_mode)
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
    """``scope`` names this Scout run's recordings; give each run in a session its own."""
    from qrd.runtime import new_run_id, run_agent
    run_id = new_run_id().replace("run-", "scout-")
    state = {"run_id": run_id, "replay_scope": scope}
    final = await run_agent(settings, ledger, build_scout(settings, ledger, want), state,
                            f"Find up to {want} testable ideas.", verbose=verbose, prefix="  ")
    result = admit(settings, ledger, final.get("scout_raw"))
    result["run_id"] = run_id
    return result

