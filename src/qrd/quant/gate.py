"""Verdict gate: pure code, thresholds from config/gate.yaml. No model is consulted."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml


def load_gate(config_dir: Path) -> dict:
    return yaml.safe_load((config_dir / "gate.yaml").read_text(encoding="utf-8"))


def evaluate(m: dict[str, Any], cfg: dict) -> dict:
    """``m`` holds the study metrics; returns verdict, per-check results and reasons."""
    t = cfg["thresholds"]
    checks = [
        {"name": "deflated_sharpe", "value": m["dsr"], "threshold": f">= {t['min_dsr']}",
         "passed": m["dsr"] >= t["min_dsr"]},
        {"name": "alpha_t_stat", "value": m["alpha_t"], "threshold": f">= {t['min_alpha_t']}",
         "passed": m["alpha_t"] >= t["min_alpha_t"]},
        {"name": "stressed_cost_sharpe", "value": m["stressed_sharpe_annual"], "threshold": "> 0",
         "passed": m["stressed_sharpe_annual"] > 0},
        {"name": "holdout_sharpe", "value": m["holdout_sharpe_annual"], "threshold": "> 0",
         "passed": m["holdout_sharpe_annual"] > 0},
    ]
    if t.get("holdout_must_beat_exposure_matched", True):
        checks.append({"name": "holdout_vs_exposure_matched",
                       "value": m["holdout_sharpe_annual"] - m["holdout_exposure_matched_sharpe_annual"],
                       "threshold": "> 0 (Sharpe difference)",
                       "passed": m["holdout_sharpe_annual"] > m["holdout_exposure_matched_sharpe_annual"]})
    if m["selection"] == "in_sample_best" and m.get("pbo") is not None:
        checks.append({"name": "pbo", "value": m["pbo"], "threshold": f"<= {t['max_pbo']}",
                       "passed": m["pbo"] <= t["max_pbo"]})
    failures = [c for c in checks if not c["passed"]]
    if m["holdout_years"] < cfg["min_holdout_years"]:
        verdict = "insufficient_evidence"
    elif failures:
        verdict = "reject"
    else:
        verdict = "pass"
    reasons = [f"{c['name']} = {c['value']:.3f}, needs {c['threshold']}" for c in failures]
    if verdict == "insufficient_evidence":
        reasons.insert(0, f"holdout is {m['holdout_years']:.1f} years, needs {cfg['min_holdout_years']}")
    return {"verdict": verdict, "checks": checks, "reasons": reasons, "gate_version": cfg["version"]}
