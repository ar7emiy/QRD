"""Agent-written strategy code: rules, sandbox runs, look-ahead tests, approval."""
from __future__ import annotations

import json
import sys

import pandas as pd
import pytest

from qrd.data import datasets
from qrd.quant import custom, strategies

GOOD = '''
import numpy as np

def weights(data, params):
    r = data["mkt"].to_numpy()
    n = params["lookback"]
    w = np.full(len(r), np.nan)
    state = 1.0
    for t in range(n, len(r)):
        vol = r[t - n + 1:t + 1].std() * np.sqrt(252)
        state = 0.9 * state + 0.1 * min(1.0, 0.15 / vol)    # depends on its own past: not a block program
        w[t] = state
    return w
'''

FULL_SAMPLE = '''
def weights(data, params):
    m = data["mkt"]
    return (m > m.mean()).astype(float)        # full-sample mean: look-ahead
'''

PEEKS = '''
def weights(data, params):
    return (data["mkt"].shift(-1) > 0).astype(float)
'''

USES_LENGTH = '''
import numpy as np

def weights(data, params):
    n = len(data)
    return np.where(np.arange(n) > n // 2, 1.0, 0.5)    # depends on where the sample ends
'''

RANDOM = '''
import numpy as np

def weights(data, params):
    return np.random.random(len(data))
'''

SEEDED = '''
import numpy as np

def weights(data, params):
    rng = np.random.default_rng(42)
    noise = rng.random(len(data))
    return (noise > 0.5).astype(float)
'''


@pytest.fixture(autouse=True)
def local_sandbox(monkeypatch):
    monkeypatch.setenv("QRD_SANDBOX_LOCAL", "1")
    monkeypatch.delenv("QRD_SANDBOX_URL", raising=False)


@pytest.fixture(scope="module")
def data():
    m = datasets.synthetic_market(years=12)
    return custom.frame(m["mkt"], m["rf"], m[["SMB", "HML", "Mom"]])


@pytest.mark.parametrize("code, fragment", [
    ("import os\ndef weights(data, params):\n    return data['mkt']", "import 'os'"),
    ("import numpy.ctypeslib\ndef weights(data, params):\n    return 1", "numpy.ctypeslib"),
    ("from subprocess import run\ndef weights(data, params):\n    return 1", "subprocess"),
    ("def weights(data, params):\n    return open('/etc/passwd')", "'open'"),
    ("def weights(data, params):\n    return data.__class__", "'__class__'"),
    ("import pandas as pd\ndef weights(data, params):\n    return pd.read_csv('http://x')", "read_csv"),
    ("def weights(data, params):\n    return eval('1')", "'eval'"),
    ("def weights(data, params):\n    return data.eval('mkt*2')", "'eval'"),
    ("class A: pass\ndef weights(data, params):\n    return 1", "ClassDef"),
    ("def weights(data):\n    return 1", "exactly two arguments"),
    ("def signal(data, params):\n    return 1", "weights(data, params)"),
    ("print('hi')\ndef weights(data, params):\n    return 1", "top level"),
])
def test_code_rules_reject(code, fragment):
    problems = custom.check_code(code)
    assert problems and any(fragment in p for p in problems), problems


def test_code_rules_accept_good_code():
    assert custom.check_code(GOOD) == []


def test_sandbox_runs_good_code(data):
    a, b = custom.run(GOOD, data, [{"lookback": 21}, {"lookback": 63}])
    assert len(a) == len(data) and a.index.equals(data.index)
    assert a.iloc[:21].isna().all() and a.iloc[30:].notna().all()
    assert not a.equals(b)


def test_sandbox_reports_errors_with_the_strategy_line(data):
    code = "def weights(data, params):\n    x = 1\n    return data['nope']\n"
    with pytest.raises(custom.CodeError, match="KeyError.*strategy line 3"):
        custom.run(code, data, [{}])


def test_sandbox_rejects_a_scalar_result(data):
    # a scalar is not a weight per day; the worker rejects it rather than broadcasting it
    from qrd.sandbox.runner import run_request
    reply = run_request({"code": "def weights(data, params):\n    return 1\n", "data": custom.encode(data.iloc[:5]),
                         "params": [{}], "timeout": 20})
    assert not reply["ok"] and "1-D" in reply["error"]


def test_sandbox_times_out(data):
    code = "def weights(data, params):\n    while True:\n        pass\n"
    with pytest.raises(custom.CodeError, match="did not finish|CPU time|killed"):
        custom.run(code, data.iloc[:10], [{}], timeout=3)


@pytest.mark.skipif(sys.platform == "win32", reason="resource limits exist only on Linux (the sandbox image)")
def test_sandbox_memory_limit(data):
    code = "import numpy as np\ndef weights(data, params):\n    x = np.ones(10**10)\n    return x\n"
    with pytest.raises(custom.CodeError, match="MemoryError|killed|crashed"):
        custom.run(code, data.iloc[:10], [{}], timeout=20)


def test_no_sandbox_no_run(data, monkeypatch):
    monkeypatch.delenv("QRD_SANDBOX_LOCAL")
    with pytest.raises(custom.CodeError, match="no sandbox configured"):
        custom.run(GOOD, data, [{"lookback": 21}])


def test_lookahead_suite_passes_causal_code(data):
    problems, checks = custom.lookahead_problems(GOOD, data, {"a": {"lookback": 21}})
    assert problems == [] and checks == 1 + 2 * len(custom.CUTS)


@pytest.mark.parametrize("code, fragment", [
    (FULL_SAMPLE, "look-ahead"), (PEEKS, "look-ahead"), (USES_LENGTH, "removed"), (RANDOM, "two runs"),
])
def test_lookahead_suite_catches_cheats(data, code, fragment):
    problems, _ = custom.lookahead_problems(code, data, {"a": {}})
    assert any(fragment in p for p in problems), problems


def test_seeded_randomness_is_deterministic_but_still_checked(data):
    problems, _ = custom.lookahead_problems(SEEDED, data, {"a": {}})
    # a fixed seed over the whole sample still ties early weights to the sample's length: removed rows
    # change the draws only if the code draws per row from the end; here draws are from the start
    assert not any("two runs" in p for p in problems)


def test_trial_problems_for_custom_family():
    assert strategies.trial_problems("custom", {"a": {"lookback": 21}}, GOOD) == []
    assert any("look-ahead" in p for p in strategies.trial_problems("custom", {"a": {}}, FULL_SAMPLE))
    assert strategies.trial_problems("custom", {"a": {}}, None) == ["family custom needs implementation.code"]


def test_contract_requires_code_only_for_custom():
    from tests.specs import clean_spec as base_spec
    from qrd.contracts import StudySpec
    s = base_spec()
    s["implementation"]["code"] = GOOD
    with pytest.raises(ValueError, match="code is required"):
        StudySpec.model_validate(s)
    s["implementation"].update(family="custom", trials={"a": {"lookback": 21}}, primary="a")
    spec = StudySpec.model_validate(s)
    assert spec.implementation.code == GOOD
    del s["implementation"]["code"]
    with pytest.raises(ValueError, match="code is required"):
        StudySpec.model_validate(s)


def test_old_spec_hashes_unchanged_by_the_new_field():
    from tests.specs import clean_spec as base_spec
    from qrd.contracts import StudySpec
    from qrd.hashing import canonical_json
    spec = StudySpec.model_validate(base_spec())
    assert "code" not in json.loads(canonical_json(spec))["implementation"]


def test_approval_rules(tmp_path):
    from tests.specs import clean_spec as base_spec
    from qrd.contracts import StudySpec
    from qrd.ledger import Ledger
    s = base_spec()
    s["implementation"].update(family="custom", trials={"a": {"lookback": 21}}, primary="a", code=GOOD)
    spec = StudySpec.model_validate(s)
    ledger = Ledger(tmp_path / "l.sqlite")
    assert "awaiting owner approval" in custom.approval_problem(ledger, "f" * 64, spec)
    ledger.approve_code(spec_hash="f" * 64, code_sha256=custom.code_sha256(GOOD + "\n# changed"),
                        approved_by="owner", note="t")
    assert "different code" in custom.approval_problem(ledger, "f" * 64, spec)
    ledger.approve_code(spec_hash="f" * 64, code_sha256=custom.code_sha256(GOOD), approved_by="owner", note="t")
    assert custom.approval_problem(ledger, "f" * 64, spec) is None
    plain = StudySpec.model_validate(base_spec())
    assert custom.approval_problem(ledger, "e" * 64, plain) is None


def test_study_runs_custom_code_on_data(tmp_path, monkeypatch):
    from tests.specs import clean_spec as base_spec
    from qrd.contracts import StudySpec
    from qrd.quant import study
    from qrd.quant.gate import load_gate
    from qrd.settings import load
    monkeypatch.setenv("QRD_DATA_DIR", str(tmp_path))
    s = base_spec()
    s["implementation"].update(family="custom", trials={"a": {"lookback": 21}, "b": {"lookback": 63}},
                               primary="a", code=GOOD)
    spec = StudySpec.model_validate(s)
    ds = datasets.load(spec.implementation.dataset, tmp_path, "synthetic")
    out = study.run(spec, ds, load_gate(load().config_dir), [])
    assert out["metrics"]["lookahead_checks"] == 2 * (1 + 2 * len(custom.CUTS))
    assert out["design"]["code_sha256"] == custom.code_sha256(GOOD)
    assert out["verdict"] in ("pass", "reject", "insufficient_evidence")


# --- the desk around the code -------------------------------------------------------------------

def _custom_spec_dict(code=GOOD):
    from tests.specs import clean_spec
    s = clean_spec()
    s["implementation"].update(family="custom", trials={"a": {"lookback": 21}, "b": {"lookback": 63}},
                               primary="a", code=code)
    return s


def _run_code_agent(agent, state):
    import asyncio
    from google.adk.apps import App
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from google.genai import types

    async def go():
        runner = Runner(app=App(name="t", root_agent=agent), session_service=InMemorySessionService())
        sess = await runner.session_service.create_session(app_name="t", user_id="u", state=state)
        async for _ in runner.run_async(user_id="u", session_id=sess.id,
                                        new_message=types.Content(role="user", parts=[types.Part(text="go")])):
            pass
        out = (await runner.session_service.get_session(app_name="t", user_id="u", session_id=sess.id)).state
        await runner.close()
        return out
    return asyncio.run(go())


def test_spec_check_runs_custom_code_in_the_sandbox_and_shows_it_separately(tmp_path):
    from qrd.desk.agents import SpecCheck
    from qrd.ledger import Ledger
    ledger = Ledger(tmp_path / "l.sqlite")
    st = _run_code_agent(SpecCheck(name="spec_check", ledger=ledger),
                         {"spec_draft": json.dumps(_custom_spec_dict()), "today": "2026-11-30"})
    assert st["spec_valid"], st.get("spec_errors")
    assert st["spec_code"] == GOOD and st["code_checks"] == 2 * (1 + 2 * len(custom.CUTS))
    assert "def weights" not in st["spec_pretty"]

    bad = _run_code_agent(SpecCheck(name="spec_check", ledger=ledger),
                          {"spec_draft": json.dumps(_custom_spec_dict(FULL_SAMPLE)), "today": "2026-11-30"})
    assert not bad["spec_valid"] and any("look-ahead" in e for e in bad["spec_errors"])


def test_spec_check_takes_code_from_a_python_block():
    from qrd.desk.agents import _with_code_block
    d = _custom_spec_dict()
    d["implementation"]["code"] = "see the python block"
    raw = "```json\n{}\n```\n```python\n" + GOOD + "```"
    assert _with_code_block(d, raw)["implementation"]["code"].strip() == GOOD.strip()


def test_freezer_holds_custom_specs_until_the_owner_approves(tmp_path, monkeypatch):
    from qrd.contracts import StudySpec
    from qrd.desk.agents import Freezer
    from qrd.hashing import canonical_json, digest
    from qrd.ledger import Ledger
    ledger = Ledger(tmp_path / "l.sqlite")
    spec = StudySpec.model_validate(_custom_spec_dict())
    state = {"approved": True, "spec_json": canonical_json(spec), "spec_hash": digest(spec), "run_id": "r1"}
    st = _run_code_agent(Freezer(name="freezer", ledger=ledger), dict(state))
    assert st["frozen"] and not st["ready_to_test"] and st["status"] == "awaiting_code_approval"
    ledger.approve_code(spec_hash=digest(spec), code_sha256=custom.code_sha256(GOOD), approved_by="owner", note="t")
    st = _run_code_agent(Freezer(name="freezer", ledger=ledger), dict(state))
    assert st["ready_to_test"]


def test_report_for_code_awaiting_approval(tmp_path, monkeypatch):
    from qrd import report
    from qrd.contracts import StudySpec
    from qrd.hashing import canonical_json, digest
    from qrd.ledger import Ledger
    from qrd.settings import load
    monkeypatch.setenv("QRD_DATA_DIR", str(tmp_path))
    s = load()
    ledger = Ledger(s.ledger_path)
    spec = StudySpec.model_validate(_custom_spec_dict())
    h = digest(spec)
    ledger.freeze_spec(spec_hash=h, run_id="r1", idea_id=spec.idea_id, version=1, spec_json=canonical_json(spec),
                       approval="t")
    path = report.write(s, ledger, run_id="r1", lab_text="", lab_study_id=None, lab_verdict=None,
                        state={"spec_hash": h, "frozen": True, "status": "awaiting_code_approval",
                               "code_checks": 18, "started_at": "2026-11-30T00:00:00+00:00"})
    text = path.read_text(encoding="utf-8")
    assert "Awaiting owner approval" in text and f"qrd approve {h[:12]}" in text
    assert "## Strategy code (agent-written)" in text and "not approved yet" in text and "def weights" in text


def test_owner_commands(tmp_path, monkeypatch, capsys):
    import asyncio
    from qrd import cli
    from qrd.contracts import StudySpec
    from qrd.hashing import canonical_json, digest
    from qrd.ledger import Ledger
    from qrd.runtime import run_frozen
    from qrd.settings import load
    monkeypatch.setenv("QRD_DATA_DIR", str(tmp_path))
    s = load()
    ledger = Ledger(s.ledger_path)
    spec = StudySpec.model_validate(_custom_spec_dict())
    h = digest(spec)
    ledger.freeze_spec(spec_hash=h, run_id="r1", idea_id=spec.idea_id, version=1, spec_json=canonical_json(spec),
                       approval="t")
    ledger.add_idea(idea_id=spec.idea_id, source="arxiv", source_id="1", title="t", url=None, published=None,
                    score=1.0, brief="b")
    ledger.update_idea(spec.idea_id, status="awaiting_approval")

    with pytest.raises(ValueError, match="awaiting owner approval"):
        asyncio.run(run_frozen(s, ledger, h, label="t", verbose=False))
    assert cli.main(["show-code", h[:12]]) == 0
    assert "def weights" in capsys.readouterr().out
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("no\n"))
    assert cli.main(["approve", h[:12]]) == 1 and ledger.code_approval(h) is None
    assert cli.main(["approve", h[:12], "--yes", "--note", "read it"]) == 0
    assert ledger.code_approval(h)["note"] == "read it"
    assert ledger.get_idea(spec.idea_id)["status"] == "approved"
    assert cli.main(["approve", "zz"]) == 2           # not a hash prefix


def test_worker_import_guard():
    from qrd.sandbox.worker import _import
    assert _import("numpy").__name__ == "numpy"
    for name in ("os", "subprocess", "socket", "qrd"):
        with pytest.raises(ImportError):
            _import(name)


def test_spec_status_shows_the_order_of_events(tmp_path, monkeypatch, capsys):
    from qrd import cli
    from qrd.contracts import StudySpec
    from qrd.hashing import canonical_json, digest
    from qrd.ledger import Ledger
    from qrd.settings import load
    monkeypatch.setenv("QRD_DATA_DIR", str(tmp_path))
    ledger = Ledger(load().ledger_path)
    spec = StudySpec.model_validate(_custom_spec_dict())
    h = digest(spec)
    ledger.freeze_spec(spec_hash=h, run_id="r1", idea_id=spec.idea_id, version=1, spec_json=canonical_json(spec),
                       approval="t")
    ledger.log("code_awaiting_approval", {"spec_hash": h, "code_sha256": "x"}, run_id="r1")
    assert cli.main(["spec-status", h[:12]]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["family"] == "custom" and st["awaiting_approval_at"] and st["approved_at"] is None and st["studies"] == []
