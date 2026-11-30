"""Fact sheet for one run, and the check that keeps every number in a script honest."""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from qrd.ledger import Ledger
from qrd.settings import Settings


def _r(x: Any, nd: int = 2) -> Any:
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(float(x), nd)


def build(settings: Settings, ledger: Ledger, run_id: str) -> dict[str, Any]:
    """Everything a video may say, read from the report and the study result (never from a model)."""
    rep_path = settings.data_dir / "reports" / f"{run_id}.json"
    rep = json.loads(rep_path.read_text(encoding="utf-8"))
    state = rep.get("state", {})
    study_row = ledger.study(rep["study_id"]) if rep.get("study_id") else None
    if study_row is None and state.get("spec_hash"):
        study_row = ledger.latest_study_for_spec(state["spec_hash"])
    if study_row is None:
        raise ValueError(f"run {run_id} has no study result to make a video from")
    res = json.loads((settings.results_dir / study_row["result_path"]).read_text(encoding="utf-8"))
    # runs that only test a spec frozen earlier (qrd test) have no spec in their state: use the ledger's copy
    spec = json.loads(state.get("spec_json") or ledger.get_spec(study_row["spec_hash"])["spec_json"])
    m, prim = res["metrics"], next(t for t in res["trials"] if t["is_primary"])
    bench = res["benchmarks"]
    pub = res.get("publication_split") or {}
    facts = {
        "run_id": run_id, "study_id": study_row["study_id"], "idea_id": spec["idea_id"],
        "title": spec["title"], "source_urls": spec["source_urls"],
        "mechanism": spec["economic_mechanism"], "signal_rule": spec["signal_rule"],
        "entry_rule": spec["entry_rule"], "exit_rule": spec["exit_rule"], "sizing_rule": spec["sizing_rule"],
        "verdict": res["verdict"], "reasons": res["reasons"],
        "checks": [{"name": c["name"], "value": _r(c.get("value"), 3), "passed": c.get("passed"),
                    "needs": c.get("threshold")} for c in res["checks"]],
        "window": res["design"]["window"], "holdout_start": res["design"]["holdout_start"],
        "holdout_years": _r(m["holdout_years"], 1), "trials": len(res["trials"]),
        "trials_charged": m.get("trials_charged", len(res["trials"])), "primary": prim["name"],
        "cost_bps": res["design"]["cost_bps"], "rebalance": res["design"]["rebalance"],
        "sharpe_in_sample": _r(prim["in_sample"]["sharpe_annual"]),
        "sharpe_holdout": _r(prim["holdout"]["sharpe_annual"]),
        "max_dd_holdout": _r(prim["holdout"]["max_drawdown"]),
        "bh_sharpe_in_sample": _r(bench["buy_and_hold"]["in_sample"]["sharpe_annual"]),
        "bh_sharpe_holdout": _r(bench["buy_and_hold"]["holdout"]["sharpe_annual"]),
        "bh_max_dd_holdout": _r(bench["buy_and_hold"]["holdout"]["max_drawdown"]),
        "em_sharpe_holdout": _r(bench["exposure_matched"]["holdout"]["sharpe_annual"]),
        "alpha_t": _r(m["alpha_t"]), "alpha_annual": _r(m["alpha_annual"], 4),
        "dsr": _r(m["dsr"], 3), "avg_weight": _r(res["avg_weight"]), "annual_turnover": _r(res["annual_turnover"]),
        "publication": ({"date": pub.get("date"), "after_years": _r((pub.get("after") or {}).get("years"), 1),
                         "sharpe_after": _r((pub.get("after") or {}).get("sharpe_annual"))} if pub else None),
        "curves": res["curves"],
    }
    kinds = ["title", "statement", "formula", "curves", "weights", "checks", "verdict"]
    if not res["curves"].get("primary_weight"):       # results from before weights were stored
        kinds.remove("weights")
    facts["available_scenes"] = kinds
    facts["allowed_numbers"] = sorted(allowed_numbers(facts, spec))
    return facts


def _walk(x: Any):
    if isinstance(x, dict):
        for v in x.values():
            yield from _walk(v)
    elif isinstance(x, (list, tuple)):
        for v in x:
            yield from _walk(v)
    elif isinstance(x, bool):
        return
    elif isinstance(x, (int, float)):
        yield float(x)
    elif isinstance(x, str):
        for tok in NUM_RE.findall(x):
            yield float(tok.replace(",", ""))


NUM_RE = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")


def allowed_numbers(facts: dict, spec: dict) -> set[float]:
    """Numbers a script may state: fact-sheet values in common roundings and as percentages,
    every number in the frozen spec (windows, thresholds, years), and the counting numbers 0 to 10."""
    out: set[float] = set(float(i) for i in range(11))
    src = {k: v for k, v in facts.items() if k not in ("curves", "allowed_numbers")}
    for v in list(_walk(src)) + list(_walk(spec)):
        out.add(v)                              # the value exactly as stored (e.g. 0.0181)
        for nd in (0, 1, 2, 3):
            out.add(round(v, nd))
            out.add(round(v * 100, nd))         # 0.16 -> 16 (percent)
        out.add(abs(round(v, 2)))
    return out


WORDS = {w: i for i, w in enumerate("zero one two three four five six seven eight nine ten eleven twelve thirteen "
                                    "fourteen fifteen sixteen seventeen eighteen nineteen twenty".split())}
WORDS.update({"thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
              "hundred": 100})


def _as_number(tok: str) -> float | None:
    tok = tok.lower().replace(",", "")
    if tok in WORDS:
        return float(WORDS[tok])
    parts = tok.split("-")
    if len(parts) > 1 and all(p in WORDS for p in parts):
        total = 0
        for p in parts:                                  # twenty-one = 21; two-hundred = 200
            total = total * WORDS[p] if WORDS[p] == 100 and total else total + WORDS[p]
        return float(total)
    try:
        return float(tok)
    except ValueError:
        return None


def check_claims(texts: list[str], facts: dict) -> list[str]:
    """Claims code can check exactly. Today: how many trials were run or charged."""
    ok = {float(facts.get("trials", -1)), float(facts.get("trials_charged", -1))}
    bad = []
    for t in texts:
        words = re.findall(r"[\w.-]+", t or "")
        for i, w in enumerate(words):
            v = _as_number(w)
            # a count: a whole number up to 100 (not a year, not a decimal) a few words before "trials",
            # as in "3 charged trials" or "nine cumulative research trials"
            ahead = [x.lower().rstrip(".,;:") for x in words[i + 1:i + 5]]
            if v is None or v != int(v) or not 0 <= v <= 100 or "." in w:
                continue
            if any(x in ("trial", "trials") for x in ahead) and v not in ok:
                bad.append(f"'{' '.join(words[i:i + 5])}' (this study ran {facts.get('trials')} trials and was "
                           f"charged {facts.get('trials_charged')})")
    return bad


def check_script_numbers(texts: list[str], allowed: set[float] | list[float]) -> list[str]:
    """Return every number in ``texts`` (digits, or number words above ten) the fact sheet does not support."""
    ok = set(allowed)
    bad = []
    for t in texts:
        words = [w for w in re.findall(r"[A-Za-z]+(?:-[A-Za-z]+)?", t or "") if (_as_number(w) or 0) > 10]
        for w in words:
            if _as_number(w) not in ok:
                bad.append(w)
        for tok in NUM_RE.findall(t or ""):
            v = float(tok.replace(",", ""))
            if not any(abs(v - a) <= 1e-9 or abs(abs(v) - a) <= 1e-9 for a in ok):
                bad.append(tok)
    return sorted(set(bad))


def save(settings: Settings, facts: dict) -> Path:
    out = settings.data_dir / "videos" / facts["run_id"]
    out.mkdir(parents=True, exist_ok=True)
    path = out / "facts.json"
    path.write_text(json.dumps(facts, indent=1), encoding="utf-8")
    return path
