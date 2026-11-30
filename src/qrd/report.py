"""Run report: everything needed to check a verdict, traced to the ledger."""
from __future__ import annotations

import json
from pathlib import Path

from qrd.ledger import Ledger, now
from qrd.settings import Settings

CAVEATS = [
    "Research only. Not investment advice; nothing here places or recommends orders.",
    "Market index returns, not a tradable fund: fund fees and tracking error are not modeled.",
    "The data are revised (not point-in-time) and this history has been studied by many researchers, "
    "so a pass would not be new out-of-sample evidence.",
    "Costs are a flat assumption per trade; real costs vary with size, venue and market stress.",
]


def _fmt(x, nd=3):
    if x is None:
        return "n/a"
    if isinstance(x, float):
        return f"{x:.{nd}f}"
    return str(x)


def _code_section(ledger: Ledger, state: dict) -> list[str]:
    """Agent-written code is part of the evidence: print it, its hash and who approved it."""
    row = ledger.get_spec(state["spec_hash"]) if state.get("frozen") and state.get("spec_hash") else None
    if row is None:
        return []
    impl = json.loads(row["spec_json"])["implementation"]
    if impl.get("family") != "custom":
        return []
    from qrd.quant.custom import code_sha256
    a = ledger.code_approval(row["spec_hash"])
    approval = (f"approved by {a['approved_by']} at {a['at']}: {a['note']}" if a
                else "not approved yet")
    return ["## Strategy code (agent-written)", "",
            f"Written by the Spec Writer, run only in the sandbox. sha256 `{code_sha256(impl['code'])[:16]}…`; "
            f"{approval}.", "", "```python", impl["code"].rstrip(), "```", ""]


def write(settings: Settings, ledger: Ledger, *, run_id: str, state: dict, lab_text: str,
          lab_study_id: str | None, lab_verdict: str | None) -> Path:
    out_dir = settings.data_dir / "reports"
    out_dir.mkdir(parents=True, exist_ok=True)
    ended = now()
    study_row = ledger.study(lab_study_id) if lab_study_id else None
    if study_row is None:   # lab reply unusable: fall back to the ledger, and don't compare verdicts
        lab_verdict = None
        study_row = ledger.latest_study_for_spec(state["spec_hash"]) if state.get("frozen") else None
    result = None
    if study_row:
        result = json.loads((settings.results_dir / study_row["result_path"]).read_text(encoding="utf-8"))
    desk_calls = ledger.calls(run_id)
    lab_calls = ledger.calls_between(state.get("started_at", ended), ended, "quant_lab")
    calls = desk_calls + lab_calls
    cost = sum(c["cost_usd"] for c in calls)

    L: list[str] = [f"# QRD run {run_id}", ""]
    if result:
        consistent = lab_verdict is None or lab_verdict == result["verdict"]
        L += [f"**Verdict: {result['verdict'].upper()}** (decided by code, gate v{result['design']['gate_version']})", ""]
        if not consistent:
            L += [f"> Warning: the lab agent reported `{lab_verdict}`, the ledger says `{result['verdict']}`. "
                  "The ledger value is authoritative.", ""]
        if result["reasons"]:
            L += ["Reasons:"] + [f"- {r}" for r in result["reasons"]] + [""]
    elif state.get("status") == "awaiting_code_approval":
        h = state["spec_hash"]
        L += ["**Awaiting owner approval. Nothing has been backtested.**", "",
              "The approved spec runs agent-written strategy code (below). It passed the code rules and "
              f"{state.get('code_checks', 0)} look-ahead and repeat-run checks in the sandbox on synthetic "
              "data. It will not run on real data until the owner has read it and approved this exact code:", "",
              "```", f"qrd show-code {h[:12]}", f"qrd approve {h[:12]}", f"qrd test {h[:12]}", "```", ""]
    else:
        L += [f"**No study ran.** Status: {state.get('status', 'unknown')}", ""]
        if lab_text:
            L += ["Lab reply:", "```", lab_text, "```", ""]

    L += ["## Run", "", f"- Started {state.get('started_at')}, finished {ended}",
          f"- Model mode: {settings.model_mode}; data mode: {settings.data_mode}",
          f"- Model cost: ${cost:.4f} across {len(calls)} calls (upper bound: cache discounts ignored)",
          f"- Spec hash: `{state.get('spec_hash')}`" if state.get("frozen") else "- No spec frozen"]
    if state.get("freeze_run_id"):
        L.append(f"- Spec frozen earlier, in run {state['freeze_run_id']}; its review rounds are below")
    L.append("")

    L += ["## Spec review rounds", ""]
    for r in state.get("rounds", []):
        L.append(f"### Round {r['round']}: Skeptic said {r['outcome']}")
        if r.get("open_major"):
            L.append(f"**Frozen anyway: last round, no blocking issues, {r['open_major']} major issue(s) left "
                     "open.** The rule allows majors on the final round; they are listed below and were "
                     "not fixed in the tested spec.")
            L.append("")
        if r.get("errors"):
            L += [f"- code: {e}" for e in r["errors"]]
        crit = r.get("critique")
        if crit:
            L.append(f"_{crit['summary']}_")
            L += [f"- **{i['severity']}** {i['category']}: {i['description']}" for i in crit["issues"]]
        L.append("")

    if result:
        d, m = result["design"], result["metrics"]
        L += ["## Study design", "",
              f"- Dataset `{d['dataset']}` ({d['dataset_mode']}), sha256 `{d['dataset_sha256'][:16]}…`",
              f"- Window {d['window'][0]} to {d['window'][1]}; holdout from {d['holdout_start']} "
              f"({m['holdout_years']:.1f} years)",
              f"- Execution: {d['execution']}; rebalance {d['rebalance']}; cost {d['cost_bps']} bps "
              f"(stress {d['stress_cost_bps']} bps); max weight {d['max_weight']}",
              f"- Trials this study: {m['trials_this_study']}; trials charged incl. earlier studies: "
              f"{m['trials_charged']}; primary `{d['primary']}` fixed before testing", ""]
        L += ["## Gate checks", "", "| Check | Value | Needs | Passed |", "|---|---|---|---|"]
        L += [f"| {c['name']} | {_fmt(c['value'])} | {c['threshold']} | {'yes' if c['passed'] else 'no'} |"
              for c in result["checks"]]
        L += ["", "## Trials (excess returns over T-bills)", "",
              "| Trial | Params | In-sample Sharpe | Holdout Sharpe | Holdout max DD |", "|---|---|---|---|---|"]
        for t in result["trials"]:
            L.append(f"| {t['name']}{' (primary)' if t['is_primary'] else ''} | `{json.dumps(t['params'])}` | "
                     f"{_fmt(t['in_sample']['sharpe_annual'], 2)} | {_fmt(t['holdout']['sharpe_annual'], 2)} | "
                     f"{_fmt(t['holdout']['max_drawdown'], 2)} |")
        L += ["", "## Benchmarks", "", "| Benchmark | In-sample Sharpe | Holdout Sharpe | Holdout max DD |",
              "|---|---|---|---|"]
        for n, b in result["benchmarks"].items():
            L.append(f"| {n} | {_fmt(b['in_sample']['sharpe_annual'], 2)} | {_fmt(b['holdout']['sharpe_annual'], 2)} | "
                     f"{_fmt(b['holdout']['max_drawdown'], 2)} |")
        a = result["attribution"]
        L += ["", f"Average weight in the market: {result['avg_weight']:.2f}. "
              f"Annual turnover: {result['annual_turnover']:.2f}x.",
              f"Factor attribution (in-sample, HAC t-stats): alpha {m['alpha_annual']:.4f}/yr "
              f"(t = {m['alpha_t']:.2f}); betas " +
              ", ".join(f"{k} {a['coef'][k]:.2f}" for k in a["coef"] if k != "alpha") + "."]
        L += [f"Deflated Sharpe {m['dsr']:.3f}; probabilistic Sharpe vs zero {m['psr_vs_zero']:.3f}."]
        if m.get("lookahead_checks"):
            how = m.get("lookahead_method") or "3 cut points, later returns changed"
            L.append(f"Look-ahead test: passed {m['lookahead_checks']} checks ({how}).")
        L.append("")
        pub = result.get("publication_split")
        if pub:
            def row(label, d):
                if not d:
                    return f"| {label} | - | - | - |"
                f2 = lambda x: "-" if x is None else f"{x:.2f}"
                return f"| {label} | {d.get('years', 0):.1f} | {f2(d.get('sharpe_annual'))} | {f2(d.get('max_drawdown'))} |"
            L += ["## Before and after publication (diagnostic, not part of the verdict)", "",
                  f"Source first public: {pub['date']}. The period after publication overlaps the holdout.", "",
                  "| Period (primary trial) | Years | Sharpe | Max DD |", "|---|---|---|---|",
                  row("Before publication", pub["before"]), row("After publication", pub["after"])]
            if pub.get("buy_and_hold_after"):
                b = pub["buy_and_hold_after"]
                L.append(f"| Buy and hold, after publication | - | {b.get('sharpe_annual') or 0:.2f} | {b.get('max_drawdown') or 0:.2f} |")
            L.append("")

    L += _code_section(ledger, state)
    L += ["## Model calls", "", "| Agent | Model | Mode | In tokens | Out tokens | Cost $ | OK |",
          "|---|---|---|---|---|---|---|"]
    L += [f"| {c['agent']} | {c['model']} | {c['mode']} | {c['input_tokens']} | {c['output_tokens']} | "
          f"{c['cost_usd']:.4f} | {'yes' if c['ok'] else 'no: ' + (c['note'] or '')[:80]} |" for c in calls]
    L += ["", "## Caveats", ""] + [f"- {c}" for c in CAVEATS] + [""]

    path = out_dir / f"{run_id}.md"
    path.write_text("\n".join(L), encoding="utf-8")
    (out_dir / f"{run_id}.json").write_text(json.dumps({
        "run_id": run_id, "state": {k: v for k, v in state.items() if not k.startswith("_")},
        "study_id": study_row["study_id"] if study_row else None, "verdict": result["verdict"] if result else None,
        "lab_reported": {"study_id": lab_study_id, "verdict": lab_verdict}, "cost_usd": cost,
        "calls": calls}, indent=2, default=str), encoding="utf-8")
    return path
