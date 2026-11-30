"""Literature MCP server: the Scout's only window onto research papers.

Searches arXiv's quantitative-finance listings, returns metadata (CC0), and returns paper text for
research use (arXiv's terms allow that; the text is never published or served). Dates come from
arXiv, never from a model. See qrd.data.literature for the terms this follows.
"""
from __future__ import annotations

import os

from mcp.server.mcpserver import MCPServer

from qrd.data.literature import Arxiv, NotCached
from qrd.servers.common import transport_security
from qrd.settings import load

server = MCPServer(name="qrd-literature", instructions="Search recent quantitative-finance papers on arXiv.")


def _arxiv() -> Arxiv:
    s = load()
    return Arxiv(s.literature_dir, s.literature_mode, seed_dirs=s.literature_seeds)


@server.tool()
def search_papers(query: str, since: str = "2022-01-01", max_results: int = 15) -> dict:
    """Newest arXiv q-fin papers whose abstracts match ``query`` (plain words, or arXiv syntax such
    as abs:"time series momentum"). Only papers first posted on or after ``since`` are returned."""
    try:
        papers = _arxiv().search(query, since=since, max_results=max_results)
    except NotCached as e:
        return {"papers": [], "error": str(e)}
    # compact on purpose: search results stay in the screener's context for the whole session
    return {"papers": [{"arxiv_id": p.arxiv_id, "title": p.title, "published": p.published,
                        "abstract": p.abstract[:600] + ("..." if len(p.abstract) > 600 else "")}
                       for p in papers]}


@server.tool()
def paper_text(arxiv_id: str, max_chars: int = 40000) -> dict:
    """Text of one paper (truncated), for research use only, with its licence."""
    try:
        return _arxiv().text(arxiv_id.strip(), max_chars=min(int(max_chars), 60000))
    except NotCached as e:
        return {"arxiv_id": arxiv_id, "text": None, "error": str(e)}
    except ValueError as e:
        return {"arxiv_id": arxiv_id, "text": None, "error": str(e)}


def main() -> None:
    server.run("streamable-http", host="0.0.0.0", port=int(os.environ.get("PORT", "8103")),
               stateless_http=True, json_response=True, transport_security=transport_security())


if __name__ == "__main__":
    main()
