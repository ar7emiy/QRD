"""End-to-end check of the sandbox as deployed: `python -m qrd.sandbox.selfcheck` from the desk container.

Sends a causal strategy, a look-ahead cheat and a strategy that tries to read a file through the real
sandbox service (QRD_SANDBOX_URL). Passes only if the first is accepted and the other two are refused.
Used by CI and by the acceptance script.
"""
from __future__ import annotations

import os
import sys

GOOD = '''
import numpy as np

def weights(data, params):
    r = data["mkt"].to_numpy()
    n = params["lookback"]
    w = np.full(len(r), np.nan)
    state = 1.0
    for t in range(n, len(r)):
        vol = r[t - n + 1:t + 1].std() * np.sqrt(252)
        state = 0.9 * state + 0.1 * min(1.0, 0.15 / vol)
        w[t] = state
    return w
'''
CHEAT = '''
def weights(data, params):
    m = data["mkt"]
    return (m > m.mean()).astype(float)
'''
HOSTILE = '''
import pandas as pd

def weights(data, params):
    return pd.read_csv("/data/ledger.sqlite")
'''


def main() -> int:
    from qrd.quant import strategies
    if not os.environ.get("QRD_SANDBOX_URL"):
        print("FAIL: QRD_SANDBOX_URL is not set")
        return 1
    trials = {"a": {"lookback": 21}}
    good = strategies.trial_problems("custom", trials, GOOD)
    cheat = strategies.trial_problems("custom", trials, CHEAT)
    hostile = strategies.trial_problems("custom", trials, HOSTILE)
    ok = not good and any("look-ahead" in p for p in cheat) and any("read_csv" in p for p in hostile)
    print(f"causal strategy: {'accepted' if not good else good[:1]}")
    print(f"look-ahead cheat: {'refused' if cheat else 'ACCEPTED'} ({len(cheat)} problems)")
    print(f"file access: {'refused' if hostile else 'ACCEPTED'}")
    print("PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
