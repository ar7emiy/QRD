"""arXiv access for the Scout, within arXiv's API terms.

- At most one request every 3 seconds, one connection at a time (arXiv's published limit).
- Metadata (titles, abstracts, dates) is CC0 and may be stored and shared.
- Full text: arXiv's terms allow retrieving, storing and using e-print content "for your own
  personal use, or for research purposes", and forbid storing and serving e-prints to others unless
  the licence allows. So full text is read for our research, kept only in the private data volume,
  and never committed, published or served. The licence is recorded on every brief.
- Every response is cached. In ``cache`` mode nothing is fetched, so replays run offline.

Thank you to arXiv for use of its open access interoperability.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import hashlib
import io
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlencode
import xml.etree.ElementTree as ET

import httpx

API = "https://export.arxiv.org/api/query"
OAI = "https://oaipmh.arxiv.org/oai"
PDF = "https://arxiv.org/pdf/{id}"
USER_AGENT = "qrd-research/0.1"
MIN_INTERVAL = 3.1
OPEN_LICENSES = ("creativecommons.org/licenses/by", "creativecommons.org/publicdomain/zero")
NS = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom",
      "oai": "http://www.openarchives.org/OAI/2.0/", "ax": "http://arxiv.org/OAI/arXiv/"}
ID_RE = re.compile(r"^\d{4}\.\d{4,5}$")


class NotCached(RuntimeError):
    pass


@dataclass
class Paper:
    arxiv_id: str
    title: str
    abstract: str
    published: str          # first version, YYYY-MM-DD (from arXiv, not from any model)
    updated: str
    authors: list[str]
    categories: list[str]
    url: str


class Arxiv:
    _lock = threading.Lock()
    _last = 0.0

    def __init__(self, cache_dir: Path, mode: str = "live", client: httpx.Client | None = None,
                 seed_dirs: list[Path] | None = None):
        self.cache = cache_dir
        self.cache.mkdir(parents=True, exist_ok=True)
        self.mode = mode
        self.client = client
        # read-only metadata shipped with a recorded run, so its replay works on a fresh volume
        self.seeds = [d for d in (seed_dirs or []) if d.is_dir()]

    # -- transport ----------------------------------------------------------------
    def _get(self, url: str, suffix: str) -> bytes:
        name = f"{hashlib.sha256(url.encode()).hexdigest()[:24]}{suffix}"
        path = self.cache / name
        if path.exists():
            return path.read_bytes()
        for seed in self.seeds:
            if (seed / name).exists():
                return (seed / name).read_bytes()
        if self.mode == "cache":
            raise NotCached(f"not in the literature cache: {url}")
        with Arxiv._lock:                      # one request at a time, 3+ seconds apart
            wait = Arxiv._last + MIN_INTERVAL - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            client = self.client or httpx.Client(timeout=60, follow_redirects=True,
                                                 headers={"User-Agent": USER_AGENT})
            try:
                r = client.get(url)
                r.raise_for_status()
                body = r.content
            finally:
                Arxiv._last = time.monotonic()
                if self.client is None:
                    client.close()
        path.write_bytes(body)
        return body

    # -- metadata -----------------------------------------------------------------
    @staticmethod
    def parse_feed(xml: bytes) -> list[Paper]:
        root = ET.fromstring(xml)
        out = []
        for e in root.findall("a:entry", NS):
            raw_id = (e.findtext("a:id", default="", namespaces=NS) or "").rsplit("/abs/", 1)[-1]
            arxiv_id = re.sub(r"v\d+$", "", raw_id)
            if not ID_RE.match(arxiv_id):
                continue
            out.append(Paper(
                arxiv_id=arxiv_id,
                title=" ".join((e.findtext("a:title", default="", namespaces=NS)).split()),
                abstract=" ".join((e.findtext("a:summary", default="", namespaces=NS)).split()),
                published=(e.findtext("a:published", default="", namespaces=NS))[:10],
                updated=(e.findtext("a:updated", default="", namespaces=NS))[:10],
                authors=[a.findtext("a:name", default="", namespaces=NS) for a in e.findall("a:author", NS)],
                categories=[c.get("term", "") for c in e.findall("a:category", NS)],
                url=f"https://arxiv.org/abs/{arxiv_id}"))
        return out

    def search(self, query: str, since: str = "2022-01-01", max_results: int = 20) -> list[Paper]:
        """Newest q-fin papers matching ``query`` (arXiv search syntax or plain words)."""
        q = query.strip()
        if not re.search(r"\b(all|ti|abs|au|cat):", q):
            words = [w for w in re.findall(r"[A-Za-z0-9-]+", q)][:8]
            # a short plain query is a phrase; a long one needs every word
            q = (f'abs:"{" ".join(words)}"' if len(words) <= 4
                 else " AND ".join(f"abs:{w}" for w in words)) or "all:finance"
        params = {"search_query": f"cat:q-fin.* AND ({q})", "sortBy": "submittedDate",
                  "sortOrder": "descending", "max_results": str(max(1, min(int(max_results), 50)))}
        papers = self.parse_feed(self._get(f"{API}?{urlencode(params)}", ".xml"))
        return [p for p in papers if p.published >= since]

    def paper(self, arxiv_id: str) -> Paper:
        if not ID_RE.match(arxiv_id):
            raise ValueError(f"not an arXiv id: {arxiv_id!r}")
        papers = self.parse_feed(self._get(f"{API}?{urlencode({'id_list': arxiv_id})}", ".xml"))
        if not papers:
            raise ValueError(f"arXiv has no paper {arxiv_id}")
        return papers[0]

    def license(self, arxiv_id: str) -> str:
        """The licence URL the authors chose, from arXiv's OAI-PMH metadata."""
        if not ID_RE.match(arxiv_id):
            raise ValueError(f"not an arXiv id: {arxiv_id!r}")
        q = urlencode({"verb": "GetRecord", "identifier": f"oai:arXiv.org:{arxiv_id}", "metadataPrefix": "arXiv"})
        root = ET.fromstring(self._get(f"{OAI}?{q}", ".xml"))
        lic = root.find(".//ax:license", NS)
        return (lic.text or "").strip() if lic is not None else ""

    @staticmethod
    def is_open(license_url: str) -> bool:
        return any(k in license_url for k in OPEN_LICENSES)

    # -- full text ----------------------------------------------------------------
    def text(self, arxiv_id: str, max_chars: int = 60_000) -> dict:
        """Paper text for research use. Never serve or publish what this returns."""
        lic = self.license(arxiv_id)
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(self._get(PDF.format(id=arxiv_id), ".pdf")))
        text = "\n".join((pg.extract_text() or "") for pg in reader.pages)
        text = re.sub(r"[ \t]+", " ", text)
        return {"arxiv_id": arxiv_id, "license": lic or "arXiv default (non-exclusive distribution)",
                "open_license": self.is_open(lic), "pages": len(reader.pages),
                "use": "research use only; do not quote at length or republish",
                "text": text[:max_chars], "truncated": len(text) > max_chars}


def as_dict(p: Paper) -> dict:
    return asdict(p)
