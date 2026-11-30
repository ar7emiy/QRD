"""Start one worker process per request: fresh interpreter, empty environment, limits, timeout.

The worker (qrd.sandbox.worker) applies its own resource limits before it runs the code. This module
only starts it, feeds it the request and enforces the wall-clock timeout, so a hung or hostile
program is killed whatever it does.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys

MAX_REPLY_BYTES = 64 * 1024 * 1024


def _env() -> dict[str, str]:
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": "/tmp", "PYTHONHASHSEED": "0",
           "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1", "OPENBLAS_NUM_THREADS": "1",
           "OMP_NUM_THREADS": "1", "MKL_NUM_THREADS": "1", "NUMEXPR_NUM_THREADS": "1"}
    for k in ("SYSTEMROOT", "TEMP", "TMP"):     # Windows needs these to start Python (tests only)
        if k in os.environ:
            env[k] = os.environ[k]
    return env


def run_request(request: dict) -> dict:
    timeout = int(request.get("timeout", 120))
    try:
        p = subprocess.run([sys.executable, "-I", "-m", "qrd.sandbox.worker"], input=json.dumps(request).encode(),
                           capture_output=True, timeout=timeout + 10, env=_env(), cwd="/" if os.name != "nt" else None)
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"the code did not finish within {timeout} seconds"}
    if len(p.stdout) > MAX_REPLY_BYTES:
        return {"ok": False, "error": "the code produced too much output"}
    try:
        reply = json.loads(p.stdout.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        reason = {-9: "killed (CPU time or memory limit)", -24: "CPU time limit", -25: "tried to write a file",
                  137: "killed (memory limit)"}.get(p.returncode, f"exit code {p.returncode}")
        tail = p.stderr.decode("utf-8", "replace").strip().splitlines()[-3:]
        return {"ok": False, "error": f"the code crashed: {reason}" + (f" ({' | '.join(tail)[:300]})" if tail else "")}
    return reply
