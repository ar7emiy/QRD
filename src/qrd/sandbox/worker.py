"""One run of agent-written code. Started by qrd.sandbox.runner; reads a JSON request on stdin and
writes one JSON reply on stdout.

Order matters: trusted imports first (numpy, pandas, our checks), then the limits, then the code.
After the limits, this process cannot start processes or threads, write files, open more than a few
descriptors, use more than 3 GB of memory or more CPU time than the request allows. The code runs with
a reduced set of builtins and an import function that only knows numpy, pandas and math.
"""
from __future__ import annotations

import builtins
import io
import json
import sys
import traceback

import numpy as np
import pandas as pd

from qrd.quant.custom import ALLOWED_MODULES, check_code, decode

SAFE_BUILTINS = {n: getattr(builtins, n) for n in (
    "abs", "all", "any", "bool", "dict", "enumerate", "filter", "float", "int", "isinstance", "len", "list",
    "map", "max", "min", "pow", "range", "reversed", "round", "set", "slice", "sorted", "str", "sum", "tuple",
    "zip", "divmod", "frozenset", "complex", "callable", "iter", "next", "True", "False", "None",
    "ArithmeticError", "AssertionError", "Exception", "FloatingPointError", "IndexError", "KeyError",
    "LookupError", "OverflowError", "RuntimeError", "StopIteration", "TypeError", "ValueError",
    "ZeroDivisionError", "NotImplementedError")}
_real_import = builtins.__import__


def _import(name, globals=None, locals=None, fromlist=(), level=0):
    # Submodules must pass: numpy's C code imports its own internals (numpy._core._methods) through the
    # builtins of whatever Python code called it, which here is the strategy. The static rules already
    # stop the strategy from importing submodules itself.
    if level or name.split(".")[0] not in ALLOWED_MODULES:
        raise ImportError(f"import of {name!r} is not allowed")
    return _real_import(name, globals, locals, fromlist, level)


def _limit(cpu_seconds: int) -> None:
    try:
        import resource
    except ImportError:      # Windows: development and tests only; the container is Linux
        return
    for res, value in ((resource.RLIMIT_CPU, cpu_seconds), (resource.RLIMIT_AS, 3 << 30),
                       (resource.RLIMIT_FSIZE, 0), (resource.RLIMIT_NPROC, 0), (resource.RLIMIT_NOFILE, 16)):
        try:
            resource.setrlimit(res, (value, value))
        except (ValueError, OSError):
            # a limit we cannot lower is a reason to stop, not to run unprotected
            raise SystemExit(f"could not set resource limit {res}")


def _as_weights(w, index: pd.DatetimeIndex) -> list:
    if isinstance(w, pd.DataFrame):
        raise TypeError("weights must return a Series or 1-D array, not a DataFrame")
    if isinstance(w, pd.Series):
        if len(w) != len(index) or not w.index.equals(index):
            raise ValueError("the returned Series must use data.index unchanged")
        arr = w.to_numpy(dtype=float)
    else:
        arr = np.asarray(w, dtype=float)
        if arr.ndim != 1 or len(arr) != len(index):
            raise ValueError(f"weights must be 1-D with {len(index)} values, got shape {arr.shape}")
    if np.isinf(arr).any():
        raise ValueError("weights contain infinite values")
    return [None if np.isnan(x) else float(x) for x in arr]


def _error(e: BaseException) -> str:
    """The exception and the line of strategy code it came from, nothing from our side."""
    frames = [f for f in traceback.extract_tb(e.__traceback__) if f.filename == "<strategy>"]
    where = f" (strategy line {frames[-1].lineno}: {frames[-1].line})" if frames else ""
    return f"{type(e).__name__}: {str(e)[:400]}{where}"


def main() -> None:
    out = sys.stdout
    sys.stdout = io.StringIO()          # nothing the code prints can corrupt the reply
    reply: dict
    try:
        req = json.loads(sys.stdin.read())
        problems = check_code(req["code"])
        if problems:
            reply = {"ok": False, "error": "code rules: " + "; ".join(problems)}
        else:
            data = decode(req["data"])
            _limit(int(req.get("timeout", 120)))
            ns = {"__builtins__": {**SAFE_BUILTINS, "__import__": _import}, "__name__": "strategy"}
            try:
                exec(compile(req["code"], "<strategy>", "exec"), ns)
                fn = ns.get("weights")
                if not callable(fn):
                    raise TypeError("no function named weights")
                reply = {"ok": True, "weights": [_as_weights(fn(data.copy(), dict(p)), data.index)
                                                 for p in req["params"]]}
            except (Exception, RecursionError, MemoryError) as e:
                reply = {"ok": False, "error": _error(e)}
    except Exception as e:   # malformed request
        reply = {"ok": False, "error": f"bad request: {type(e).__name__}: {e}"}
    out.write(json.dumps(reply))
    out.flush()


if __name__ == "__main__":
    main()
