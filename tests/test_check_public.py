"""The publication check: real key shapes are caught; scope names like desk-... are not."""
import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location("check_public", Path(__file__).resolve().parents[1] / "scripts/check_public.py")
cp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cp)


def test_secret_patterns():
    assert cp.SECRET.search("OPENAI_API_KEY=sk-proj-" + "A" * 30)
    assert cp.SECRET.search('"key": "sk-ant-' + "b" * 30 + '"')
    assert cp.SECRET.search("AIza" + "C" * 35)
    assert not cp.SECRET.search('"replay_scope": "desk-ewma-trend-following-us-market"')
