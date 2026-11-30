"""Scout admission rules, arXiv parsing and licence handling, and the Research Lead's limits.
All offline: arXiv responses are written into the literature cache, models are never called."""
import asyncio
import hashlib
import json
from urllib.parse import urlencode

import pytest

from qrd.data.literature import API, OAI, Arxiv, NotCached
from qrd.ledger import Ledger
from qrd.research import lead as lead_mod
from qrd.research.scout import admit
from qrd.settings import load


def feed(arxiv_id: str, published: str, title: str = "Turn of the month in US stocks") -> bytes:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
 <entry><id>http://arxiv.org/abs/{arxiv_id}v2</id><updated>{published}T00:00:00Z</updated>
  <published>{published}T00:00:00Z</published><title>{title}</title>
  <summary>We document a  rule.</summary><author><name>A. Author</name></author>
  <category term="q-fin.PM"/></entry></feed>""".encode()


def oai(licence: str) -> bytes:
    return f"""<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><GetRecord><record><metadata>
<arXiv xmlns="http://arxiv.org/OAI/arXiv/"><license>{licence}</license></arXiv></metadata></record>
</GetRecord></OAI-PMH>""".encode()


def cache(dirpath, url: str, body: bytes, suffix: str = ".xml"):
    (dirpath / f"{hashlib.sha256(url.encode()).hexdigest()[:24]}{suffix}").write_bytes(body)


def put_paper(dirpath, arxiv_id, published, licence="http://creativecommons.org/licenses/by/4.0/"):
    cache(dirpath, f"{API}?{urlencode({'id_list': arxiv_id})}", feed(arxiv_id, published))
    q = urlencode({"verb": "GetRecord", "identifier": f"oai:arXiv.org:{arxiv_id}", "metadataPrefix": "arXiv"})
    cache(dirpath, f"{OAI}?{q}", oai(licence))


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("QRD_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("QRD_LITERATURE_MODE", "cache")
    s = load()
    return s, Ledger(s.ledger_path)


def test_feed_parsing_strips_versions_and_whitespace():
    [p] = Arxiv.parse_feed(feed("2301.01234", "2023-01-05"))
    assert p.arxiv_id == "2301.01234" and p.published == "2023-01-05"
    assert p.abstract == "We document a rule." and p.url == "https://arxiv.org/abs/2301.01234"


def test_licence_rules_and_cache_only_mode(tmp_path):
    assert Arxiv.is_open("http://creativecommons.org/licenses/by-nc-sa/4.0/")
    assert Arxiv.is_open("http://creativecommons.org/publicdomain/zero/1.0/")
    assert not Arxiv.is_open("http://arxiv.org/licenses/nonexclusive-distrib/1.0/")
    ax = Arxiv(tmp_path, mode="cache")
    with pytest.raises(NotCached):
        ax.paper("2301.99999")
    put_paper(tmp_path, "2301.00002", "2023-01-02", licence="http://arxiv.org/licenses/nonexclusive-distrib/1.0/")
    with pytest.raises(NotCached):                                 # cache mode never downloads a PDF
        ax.text("2301.00002")


def scout_reply(*cands) -> str:
    return "```json\n" + json.dumps({"candidates": list(cands), "searches": ["market timing"]}) + "\n```"


def cand(arxiv_id, idea_id, testable=True, brief="x" * 400):
    return {"arxiv_id": arxiv_id, "idea_id": idea_id, "testable": testable, "score": 0.7,
            "reason": "The rule uses only market returns and calendar days.", "brief_markdown": brief}


def test_admit_checks_every_candidate(env):
    s, ledger = env
    put_paper(s.literature_dir, "2301.00001", "2023-01-02")
    put_paper(s.literature_dir, "2101.00001", "2021-01-02")
    put_paper(s.literature_dir, "2402.00003", "2024-02-01")
    out = admit(s, ledger, scout_reply(
        cand("2301.00001", "tom-us"),                      # good
        cand("2101.00001", "old-paper"),                   # posted before 2022
        cand("2309.99999", "invented"),                    # not on arXiv (not in cache here)
        cand("2402.00003", "needs-options", testable=False, brief=""),
    ))
    assert [q["idea_id"] for q in out["queued"]] == ["tom-us"]
    assert {r["arxiv_id"] for r in out["rejected"]} == {"2101.00001", "2309.99999"}
    assert out["untestable"][0]["idea_id"] == "needs-options"
    idea = ledger.get_idea("tom-us")
    assert idea["status"] == "queued" and idea["published"] == "2023-01-02"
    assert "written by code from arXiv metadata" in idea["brief"] and "Use idea_id:** tom-us" in idea["brief"]
    assert ledger.get_idea("needs-options")["status"] == "skipped"
    again = admit(s, ledger, scout_reply(cand("2301.00001", "tom-us-again")))
    assert again["rejected"][0]["reason"] == "already in the queue"


def test_admit_survives_garbage(env):
    s, ledger = env
    assert admit(s, ledger, "no json here")["rejected"]


def test_lead_limits(env, monkeypatch):
    s, ledger = env
    put_paper(s.literature_dir, "2301.00001", "2023-01-02")
    admit(s, ledger, scout_reply(cand("2301.00001", "tom-us")))
    lead = lead_mod.Lead(s, ledger, target=1, verbose=False)

    async def fake_desk(settings, ledger_, brief, **kw):
        assert kw["expected_idea_id"] == "tom-us" and kw["replay_scope"] == "desk-tom-us"
        return {"run_id": "run-x", "frozen": True, "verdict": "reject", "report_path": "r.md"}
    monkeypatch.setattr("qrd.runtime.run_desk", fake_desk)

    assert "error" in asyncio.run(lead.test_idea("nope"))
    lead.budget = ledger.total_cost() + 1.0                            # under the reserve
    assert "stop" in asyncio.run(lead.test_idea("tom-us"))["error"]
    lead.budget = 100.0
    row = asyncio.run(lead.test_idea("tom-us"))
    assert row["verdict"] == "reject" and ledger.get_idea("tom-us")["status"] == "tested"
    assert "error" in asyncio.run(lead.test_idea("tom-us"))            # never twice
    assert lead.queue_status()["verdicts_needed"] == 0


def test_lead_parks_code_awaiting_approval_and_tests_it_once_approved(env, monkeypatch):
    s, ledger = env
    put_paper(s.literature_dir, "2301.00001", "2023-01-02")
    admit(s, ledger, scout_reply(cand("2301.00001", "feedback-rule")))
    lead = lead_mod.Lead(s, ledger, target=1, verbose=False)
    lead.budget = 100.0

    async def fake_desk(settings, ledger_, brief, **kw):
        return {"run_id": "run-1", "frozen": True, "spec_hash": "a" * 64, "status": "awaiting_code_approval"}

    async def fake_frozen(settings, ledger_, spec_hash, **kw):
        assert spec_hash == "a" * 64
        return {"run_id": "run-2", "frozen": True, "verdict": "reject", "report_path": "r.md"}
    monkeypatch.setattr("qrd.runtime.run_desk", fake_desk)
    monkeypatch.setattr("qrd.runtime.run_frozen", fake_frozen)

    row = asyncio.run(lead.test_idea("feedback-rule"))
    assert "awaiting owner approval" in row["status"] and not lead.tested       # not a verdict
    assert ledger.get_idea("feedback-rule")["status"] == "awaiting_approval"
    assert lead.queue_status()["awaiting_owner_approval"] == ["feedback-rule"]
    assert "error" in asyncio.run(lead.test_idea("feedback-rule"))             # waits for the owner
    ledger.freeze_spec(spec_hash="a" * 64, run_id="run-1", idea_id="feedback-rule", version=1, spec_json="{}",
                       approval="t")
    ledger.update_idea("feedback-rule", status="approved")                     # what `qrd approve` does
    row = asyncio.run(lead.test_idea("feedback-rule"))
    assert row["verdict"] == "reject" and ledger.get_idea("feedback-rule")["status"] == "tested"


def test_example_brief_matches_the_repo_copy():
    from pathlib import Path
    from qrd.research.scout import EXAMPLE_BRIEF
    repo = Path(__file__).resolve().parents[1] / "ideas" / "vol-managed-equity.md"
    assert EXAMPLE_BRIEF.strip() == repo.read_text(encoding="utf-8").strip()


def test_seeded_metadata_lets_a_fresh_cache_replay(tmp_path):
    seed, cache = tmp_path / "seed", tmp_path / "cache"
    seed.mkdir()
    put_paper(seed, "2301.00009", "2023-01-09")
    ax = Arxiv(cache, mode="cache", seed_dirs=[seed])
    assert ax.paper("2301.00009").published == "2023-01-09"
    assert Arxiv.is_open(ax.license("2301.00009"))
