"""Backtest MCP server: deterministic validation and studies. No model runs here.

``run_study`` takes only a spec hash. The spec itself is read from the ledger where
the desk froze it, so no agent can alter a spec on its way to the backtest.
"""
from __future__ import annotations

from datetime import date
import json
import os
import uuid

from mcp.server.mcpserver import MCPServer
from pydantic import ValidationError

from qrd.contracts import StudySpec, code_checks
from qrd.data import datasets
from qrd.hashing import digest
from qrd.ledger import Ledger
from qrd.quant import blocks, strategies, study
from qrd.quant.gate import load_gate
from qrd.servers.common import transport_security
from qrd.settings import load

server = MCPServer(name="qrd-backtest", instructions="Deterministic validation and backtests.")


@server.tool()
def list_strategy_families() -> dict:
    """Strategy families, their parameters and the engine's fixed rules."""
    s = load()
    return {"families": strategies.FAMILY_DOCS, "building_blocks": blocks.docs(),
            "engine_rules": {"execution": "signal at close t, trade at close t+lag, lag >= 1",
                             "weights": "between 0 and max_weight <= 1; no leverage, no shorting",
                             "cash": "uninvested capital earns the risk-free rate",
                             "costs": "cost_bps of traded notional per trade"},
            "verdict_gate": load_gate(s.config_dir)}


@server.tool()
def validate_spec(spec_json: str) -> dict:
    """Check a draft spec against the schema and code rules. Does not run anything."""
    try:
        spec = StudySpec.model_validate_json(spec_json)
    except ValidationError as e:
        return {"valid": False, "errors": [f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()]}
    problems = code_checks(spec, date.today())
    if spec.implementation.dataset not in datasets.CATALOG:
        problems.append(f"unknown dataset {spec.implementation.dataset}")
    for name, params in spec.implementation.trials.items():
        try:
            probe = datasets.synthetic_market(years=40 if spec.implementation.family == "composite" else 3)
            w = strategies.weights(spec.implementation.family, probe["mkt"], params, probe["rf"],
                                   probe[["SMB", "HML", "Mom"]])
            if spec.implementation.family == "composite" and w.notna().sum() == 0:
                problems.append(f"trial {name}: the program never produces a weight on 40 years of test data")
        except ValueError as e:
            problems.append(f"trial {name}: {e}")
    return {"valid": not problems, "errors": problems, "spec_hash": digest(spec) if not problems else None}


@server.tool()
def run_study(spec_hash: str) -> dict:
    """Run the frozen spec with this hash: all trials, benchmarks, stress, holdout and gate."""
    s = load()
    ledger = Ledger(s.ledger_path)
    row = ledger.get_spec(spec_hash.strip())
    if row is None:
        return {"error": f"No frozen spec with hash {spec_hash!r}. The desk must freeze it first."}
    spec = StudySpec.model_validate_json(row["spec_json"])
    if digest(spec) != row["spec_hash"]:
        return {"error": "Stored spec does not match its hash; refusing to run"}
    ds = datasets.load(spec.implementation.dataset, s.datasets_dir, s.data_mode)
    result = study.run(spec, ds, load_gate(s.config_dir),
                       ledger.prior_trial_sharpes(spec.idea_id, exclude_spec=spec_hash, data_mode=ds.mode))
    study_id = f"{spec.idea_id}-{uuid.uuid4().hex[:8]}"
    result.update({"study_id": study_id, "spec_hash": spec_hash})
    path = s.results_dir / f"{study_id}.json"
    path.write_text(json.dumps(result, indent=2, default=float), encoding="utf-8")
    ledger.record_study(study_id=study_id, spec_hash=spec_hash, idea_id=spec.idea_id, data_mode=ds.mode,
                        dataset_sha256=ds.sha256, verdict=result["verdict"], result_path=path.name,
                        trials=result["trials"])
    return {"study_id": study_id, "verdict": result["verdict"], "reasons": result["reasons"],
            "metrics": {k: result["metrics"][k] for k in
                        ("dsr", "alpha_t", "holdout_sharpe_annual", "holdout_exposure_matched_sharpe_annual",
                         "stressed_sharpe_annual", "trials_charged", "holdout_years")},
            "window": result["design"]["window"], "data_mode": ds.mode}


def main() -> None:
    server.run("streamable-http", host="0.0.0.0", port=int(os.environ.get("PORT", "8102")),
               stateless_http=True, json_response=True, transport_security=transport_security())


if __name__ == "__main__":
    main()
