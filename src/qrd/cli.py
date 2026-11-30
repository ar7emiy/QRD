"""Command line entry points.

qrd smoke                 one tiny call per provider; proves keys, routing and cost logging
qrd eval-skeptic [--models a,b]   run the Skeptic test set and compare models
qrd run ideas/<brief>.md  full pipeline: spec loop -> freeze -> lab (A2A) -> report
qrd costs                 total model spend recorded in the ledger
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import date, datetime, timezone
import json
import sys
import time
import uuid

from google.adk.apps import App
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types

from qrd.ledger import Ledger, now
from qrd.llm import router
from qrd.llm.guard import SpendGuard
from qrd.settings import load


async def _run_agent(settings, ledger, agent, state: dict, message: str, verbose: bool = True,
                     budget: float | None = None) -> dict:
    runner = Runner(app=App(name="qrd", root_agent=agent,
                            plugins=[SpendGuard(settings, ledger, budget_usd=budget)]),
                    session_service=InMemorySessionService())
    session = await runner.session_service.create_session(app_name="qrd", user_id="owner", state=state)
    try:
        async for ev in runner.run_async(user_id="owner", session_id=session.id,
                                         new_message=types.Content(role="user", parts=[types.Part(text=message)])):
            if verbose and ev.content and ev.content.parts and not ev.partial:
                text = " ".join(p.text for p in ev.content.parts if p.text and not p.thought)
                calls = [p.function_call.name for p in ev.content.parts if p.function_call]
                if calls:
                    print(f"[{ev.author}] tool call: {', '.join(calls)}", flush=True)
                elif text and ev.author not in ("spec_writer", "skeptic"):
                    print(f"[{ev.author}] {text[:400]}", flush=True)
                elif text:
                    print(f"[{ev.author}] replied ({len(text)} chars)", flush=True)
            if ev.error_message:
                print(f"[{ev.author}] ERROR {ev.error_code}: {ev.error_message}", flush=True)
        final = await runner.session_service.get_session(app_name="qrd", user_id="owner", session_id=session.id)
        return dict(final.state)
    finally:
        await runner.close()


def cmd_smoke(args) -> int:
    from google.adk.agents import LlmAgent
    s, ledger = load(), None
    ledger = Ledger(s.ledger_path)
    models = args.models.split(",") if args.models else ["gemini-3.5-flash-lite", "gpt-6-luna", "claude-haiku-5-5"]
    missing = router.missing_keys(models) if s.model_mode != "replay" else []
    if missing:
        print("Missing API keys in .env: " + ", ".join(missing))
        return 2
    ok = True
    for m in models:
        agent = LlmAgent(name="smoke", model=router.build(m), instruction="Reply with exactly: OK")
        run_id = f"smoke-{uuid.uuid4().hex[:6]}"
        t = time.time()
        try:
            asyncio.run(_run_agent(s, ledger, agent, {"run_id": run_id}, "ping", verbose=False))
        except Exception as e:   # one provider failing must not hide the others' results
            print(f"{m:24s} FAIL {type(e).__name__}: {str(e)[:160]}")
            ok = False
            continue
        calls = ledger.calls(run_id)
        good = bool(calls) and all(c["ok"] for c in calls)
        ok &= good
        c = calls[-1] if calls else {}
        print(f"{m:24s} {'OK ' if good else 'FAIL'} {time.time() - t:5.1f}s  "
              f"in={c.get('input_tokens')} out={c.get('output_tokens')} ${c.get('cost_usd', 0):.5f} {c.get('note', '')[:120]}")
    print(f"Total recorded spend: ${ledger.total_cost():.4f}")
    return 0 if ok else 1


def cmd_eval_skeptic(args) -> int:
    from qrd.desk.agents import build_skeptic
    from qrd.desk.parsing import extract_json
    from qrd.contracts import Critique, StudySpec
    from qrd.evals.cases import cases
    s = load()
    ledger = Ledger(s.ledger_path)
    models = args.models.split(",") if args.models else router.model_config()["skeptic_candidates"]
    if s.model_mode != "replay" and (missing := router.missing_keys(models)):
        print("Missing API keys in .env: " + ", ".join(missing))
        return 2
    all_cases = cases()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    summary = []
    for m in models:
        rows = []
        for case in all_cases:
            spec = StudySpec.model_validate(case["spec"])
            run_id = f"eval-{stamp}-{m}-{case['case']}"
            state = {"run_id": run_id, "spec_valid": True,
                     "spec_pretty": json.dumps(spec.model_dump(mode="json"), indent=1)}
            t = time.time()
            try:
                final = asyncio.run(_run_agent(s, ledger, build_skeptic(m), state, "Review the spec.", verbose=False))
            except Exception as e:   # provider error: record as an unparseable review, keep going
                print(f"{m:20s} {case['case']:28s} provider error {type(e).__name__}: {str(e)[:120]}")
                final = {}
            secs = time.time() - t
            calls = ledger.calls(run_id)
            try:
                crit = Critique.model_validate(extract_json(final.get("critique_raw")))
                flagged, parsed = bool(crit.blocking), True
                cats = [f"{i.category}: {i.description}" for i in crit.blocking]
            except Exception as e:   # unparseable review counts as a failure of the reviewer
                flagged, parsed, cats = None, False, [f"unparseable: {str(e)[:80]}"]
            # A provider error (quota, overload) says nothing about judgment: count it apart.
            errored = not parsed and (not calls or not any(c["ok"] for c in calls))
            if errored:
                cats = [f"provider error: {(calls[-1]['note'] if calls else 'no call recorded')[:160]}"]
            correct = parsed and (flagged == case["flawed"])
            rows.append({"case": case["case"], "flawed": case["flawed"], "planted": case["category"],
                         "flagged": flagged, "correct": correct, "errored": errored,
                         "blocking_categories": cats, "cost_usd": sum(c["cost_usd"] for c in calls),
                         "seconds": round(secs, 1), "parsed": parsed})
            outcome = "ERROR" if errored else ("right" if correct else "WRONG")
            print(f"{m:20s} {case['case']:28s} {'flagged' if flagged else 'passed ':8s} "
                  f"{outcome} ${rows[-1]['cost_usd']:.4f} {secs:4.1f}s", flush=True)
            if any(c["mode"] == "blocked" for c in calls):
                print("Budget stop reached; ending the evaluation.")
                break
        caught = sum(r["correct"] for r in rows if r["flawed"])
        false_rej = sum(not r["correct"] and not r["errored"] for r in rows if not r["flawed"])
        errors = sum(r["errored"] for r in rows)
        cost = sum(r["cost_usd"] for r in rows)
        passes = caught >= 6 and false_rej <= 1 and errors == 0 and len(rows) == len(all_cases)
        summary.append({"model": m, "flaws_caught": caught, "of_flawed": sum(r["flawed"] for r in rows),
                        "clean_wrongly_rejected": false_rej, "of_clean": sum(not r["flawed"] for r in rows),
                        "provider_errors": errors,
                        "cost_usd": cost, "mean_seconds": sum(r["seconds"] for r in rows) / max(len(rows), 1),
                        "passes_bar": passes, "cost_per_correct": cost / max(sum(r["correct"] for r in rows), 1),
                        "rows": rows})
        if any(r.get("cost_usd") is None for r in rows):
            break
    out = s.data_dir / "evals"
    out.mkdir(exist_ok=True)
    path = out / f"skeptic-{stamp}.json"
    path.write_text(json.dumps({"at": stamp, "bar": "caught >= 6/8 and wrongly rejected <= 1/4",
                                "mode": s.model_mode, "results": summary}, indent=2), encoding="utf-8")
    print("\nmodel                caught  false-rej  errors  cost $   s/case  passes")
    for r in summary:
        print(f"{r['model']:20s} {r['flaws_caught']}/{r['of_flawed']}     {r['clean_wrongly_rejected']}/{r['of_clean']}"
              f"        {r['provider_errors']:2d}    {r['cost_usd']:.4f}  {r['mean_seconds']:5.1f}   {r['passes_bar']}")
    print(f"Saved {path}")
    return 0


def cmd_run(args) -> int:
    from qrd.desk.agents import build_desk
    s = load()
    ledger = Ledger(s.ledger_path)
    if s.model_mode != "replay":
        need = [router.model_for_role(r) for r in ("spec_writer", "skeptic")]
        if missing := router.missing_keys(need):
            print("Missing API keys in .env: " + ", ".join(missing))
            return 2
    brief = open(args.brief, encoding="utf-8").read()
    run_id = args.run_id or f"run-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:4]}"
    state = {"run_id": run_id, "brief": brief, "today": str(date.today()), "started_at": now(), "round": 0}
    ledger.log("run_started", {"brief": args.brief, "model_mode": s.model_mode, "data_mode": s.data_mode,
                               "models": {r: router.model_for_role(r) for r in ("spec_writer", "skeptic", "lab")}},
               run_id=run_id)
    t = time.time()
    final = asyncio.run(_run_agent(s, ledger, build_desk(s, ledger), state, "Research this idea."))
    ledger.log("run_finished", {"seconds": round(time.time() - t, 1)}, run_id=run_id)
    print(f"\nRun {run_id} finished in {time.time() - t:.0f}s. Report: {final.get('report_path')}")
    return 0 if final.get("report_path") else 1


def cmd_make_scripted(args) -> int:
    from qrd.evals.scripted import build
    from qrd.settings import REPO_ROOT
    h = build(REPO_ROOT / "recordings" / "scripted")
    print(f"Scripted replies written for spec {h[:12]}")
    return 0


def cmd_costs(args) -> int:
    s = load()
    print(f"Recorded model spend: ${Ledger(s.ledger_path).total_cost():.4f}")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="qrd")
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("smoke"); a.add_argument("--models"); a.set_defaults(fn=cmd_smoke)
    a = sub.add_parser("eval-skeptic"); a.add_argument("--models"); a.set_defaults(fn=cmd_eval_skeptic)
    a = sub.add_parser("run"); a.add_argument("brief"); a.add_argument("--run-id"); a.set_defaults(fn=cmd_run)
    a = sub.add_parser("costs"); a.set_defaults(fn=cmd_costs)
    a = sub.add_parser("make-scripted"); a.set_defaults(fn=cmd_make_scripted)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
