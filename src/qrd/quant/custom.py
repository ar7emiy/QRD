"""Agent-written strategy code: the rules it must follow, how it runs, and how it is tested.

When neither a fixed family nor a building-block program can express a paper's rule (a feedback
controller whose state depends on its own past positions, a model fitted on past data, a recursion),
the Spec Writer may write the rule as one short Python function. Four layers stand between that code
and a verdict:

1. Code rules (``check_code``, here): only numpy, pandas and math may be imported; no file, network,
   process or introspection access; a size limit. These give the writer clear errors and are a first
   line of defence, not the boundary.
2. The sandbox (``qrd.sandbox``): the boundary. A separate container with no API keys, no data
   volume, no outbound network, a read-only filesystem and no Linux capabilities. Every call runs the
   code in a fresh process with CPU-time, memory, file-size and process limits and a wall-clock
   timeout. No service that holds keys or data ever runs agent-written code.
3. Look-ahead tests (``lookahead_problems``): at several cut points, the weights up to the cut must
   not change when later data are changed or removed, and a repeat run must agree exactly.
4. Owner approval: a frozen spec with code is backtested only after the owner has read the code and
   approved its hash (``qrd approve``), before any result exists.
"""
from __future__ import annotations

import ast
import hashlib
import json
import math
import os
from typing import Any

import numpy as np
import pandas as pd

MAX_CODE_CHARS = 12_000
ALLOWED_MODULES = {"numpy", "pandas", "math"}
DATA_COLUMNS = ("mkt", "rf", "mkt_excess", "smb", "hml", "mom")
RETURN_COLUMNS = ("mkt", "rf", "mkt_excess", "smb", "hml", "mom")   # shocked in the look-ahead test
CUTS = (0.3, 0.5, 0.7, 0.9)
DEFAULT_TIMEOUT = 120

CONTRACT = """Write exactly one function:

    def weights(data, params):
        ...
        return w   # pandas Series on data.index (or a 1-D array of the same length)

data: pandas DataFrame, one row per trading day (DatetimeIndex), columns: mkt (market return), rf
(T-bill return), mkt_excess (mkt - rf), smb, hml, mom (factor returns; may be NaN early on). All are
daily simple returns known at that day's close.
params: the trial's parameters, exactly as written in implementation.trials.
w[t]: the target weight decided at the close of day t from rows up to and including t. Use NaN while
warming up. The engine trades it at close t+execution_lag_days, clips it to [0, max_weight] and puts
the rest in T-bills, so do not lag or clip yourself unless the rule says so.

Rules (checked by code):
- import only numpy, pandas and math; no classes, no `with`, no names or attributes starting with "_";
  no file, network, eval or introspection functions (open, eval, exec, getattr, read_csv, to_csv, ...).
- causal: no full-sample statistics, shift(-k), centered windows, bfill, or fitting on later rows.
  Code tests this: at several cut points, weights up to the cut must not change when later rows are
  changed or removed.
- deterministic: any randomness must come from np.random.default_rng(<fixed seed>).
- fast: each call must finish in about a minute for 100 years of daily data; loop over numpy arrays
  (data["mkt"].to_numpy()), not pandas rows.
- at most 12,000 characters."""

_BANNED_NAMES = {
    "eval", "exec", "compile", "open", "input", "__import__", "globals", "locals", "vars", "getattr",
    "setattr", "delattr", "hasattr", "breakpoint", "memoryview", "help", "exit", "quit", "dir", "type",
    "object", "super", "classmethod", "staticmethod", "property", "id", "print", "issubclass",
}
_BANNED_ATTRS = {
    # files and other I/O
    "to_csv", "to_pickle", "to_parquet", "to_hdf", "to_sql", "to_excel", "to_json", "to_feather",
    "to_stata", "to_clipboard", "to_html", "to_latex", "to_markdown", "to_xml", "to_orc", "to_gbq",
    "load", "save", "savez", "savez_compressed", "savetxt", "loadtxt", "genfromtxt", "fromfile", "tofile",
    "memmap", "DataSource", "fromregex",
    # string evaluation and escape hatches into the wider library
    "eval", "query", "ctypeslib", "lib", "testing", "f2py", "distutils", "io", "core", "compat", "util",
    "api", "plotting", "os", "sys", "system", "popen", "show_config", "set_printoptions",
}


class CodeError(ValueError):
    pass


def code_sha256(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def check_code(code: str) -> list[str]:
    """Static rules. Returns a list of problems (empty when the code is acceptable)."""
    if not isinstance(code, str) or not code.strip():
        return ["code is empty"]
    if len(code) > MAX_CODE_CHARS:
        return [f"code has {len(code)} characters; the limit is {MAX_CODE_CHARS}"]
    try:
        tree = ast.parse(code)
    except SyntaxError as e:
        return [f"syntax error on line {e.lineno}: {e.msg}"]
    problems: list[str] = []

    def bad(node: ast.AST, msg: str) -> None:
        problems.append(f"line {getattr(node, 'lineno', '?')}: {msg}")

    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef)):
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            continue   # docstring
        if isinstance(node, ast.Assign) and all(isinstance(t, ast.Name) for t in node.targets):
            continue   # module-level constants
        bad(node, "only imports, constants and function definitions are allowed at the top level")
    fns = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "weights"]
    if not fns:
        problems.append("define a top-level function `weights(data, params)`")
    elif len(fns[0].args.args) != 2 or fns[0].args.vararg or fns[0].args.kwarg:
        bad(fns[0], "weights must take exactly two arguments: (data, params)")

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name.split(".")[0] not in ALLOWED_MODULES or "." in a.name:
                    bad(node, f"import {a.name!r} is not allowed (only numpy, pandas, math)")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level or mod.split(".")[0] not in ALLOWED_MODULES or "." in mod:
                bad(node, f"import from {mod!r} is not allowed (only numpy, pandas, math)")
            for a in node.names:
                if a.name == "*" or a.name.startswith("_") or a.name in _BANNED_NAMES | _BANNED_ATTRS:
                    bad(node, f"importing {a.name!r} is not allowed")
        elif isinstance(node, (ast.ClassDef, ast.AsyncFunctionDef, ast.With, ast.AsyncWith, ast.Await,
                               ast.Yield, ast.YieldFrom, ast.Global, ast.Nonlocal)):
            bad(node, f"{type(node).__name__} is not allowed")
        elif isinstance(node, ast.Name):
            if node.id.startswith("_") or node.id in _BANNED_NAMES:
                bad(node, f"name {node.id!r} is not allowed")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_") or node.attr in _BANNED_ATTRS or node.attr.startswith("read_"):
                bad(node, f"attribute {node.attr!r} is not allowed")
        elif isinstance(node, ast.FunctionDef) and node.decorator_list:
            bad(node, "decorators are not allowed")
    # deduplicate, keep order
    return list(dict.fromkeys(problems))[:15]


# --- data on the wire -------------------------------------------------------

def frame(mkt: pd.Series, rf: pd.Series | None, factors: pd.DataFrame | None) -> pd.DataFrame:
    """The table the code sees. Built the same way for synthetic checks and real studies."""
    rf = rf if rf is not None else pd.Series(0.0, index=mkt.index)
    out = pd.DataFrame({"mkt": mkt, "rf": rf, "mkt_excess": mkt - rf}, index=mkt.index)
    for col, src in (("smb", "SMB"), ("hml", "HML"), ("mom", "Mom")):
        out[col] = factors[src] if factors is not None and src in factors else np.nan
    return out


def encode(df: pd.DataFrame) -> dict:
    return {"index": [d.strftime("%Y-%m-%d") for d in df.index],
            "columns": {c: [None if (v is None or (isinstance(v, float) and math.isnan(v))) else float(v)
                            for v in df[c].tolist()] for c in df.columns}}


def decode(payload: dict) -> pd.DataFrame:
    idx = pd.DatetimeIndex(pd.to_datetime(payload["index"]))
    return pd.DataFrame({c: np.array([np.nan if v is None else v for v in vals], dtype=float)
                         for c, vals in payload["columns"].items()}, index=idx)


# --- running ----------------------------------------------------------------

def run(code: str, data: pd.DataFrame, params_list: list[dict], timeout: int | None = None) -> list[pd.Series]:
    """Weights for each params dict, computed in the sandbox. Raises CodeError with a readable reason."""
    problems = check_code(code)
    if problems:
        raise CodeError("code rules: " + "; ".join(problems))
    timeout = timeout or int(os.environ.get("QRD_SANDBOX_TIMEOUT", DEFAULT_TIMEOUT))
    request = {"code": code, "data": encode(data), "params": params_list, "timeout": timeout}
    url = os.environ.get("QRD_SANDBOX_URL")
    if url:
        import httpx
        from qrd.servers.auth import client_headers
        try:
            r = httpx.post(url.rstrip("/") + "/run", content=json.dumps(request), timeout=timeout + 30,
                           headers={**client_headers(), "content-type": "application/json"})
        except httpx.HTTPError as e:
            raise CodeError(f"sandbox unreachable: {type(e).__name__}") from e
        if r.status_code != 200:
            raise CodeError(f"sandbox returned HTTP {r.status_code}: {r.text[:300]}")
        reply = r.json()
    elif os.environ.get("QRD_SANDBOX_LOCAL") == "1":
        from qrd.sandbox.runner import run_request   # tests and development only
        reply = run_request(request)
    else:
        raise CodeError("no sandbox configured (QRD_SANDBOX_URL): agent-written code never runs inside "
                        "a service that holds keys or data")
    if not reply.get("ok"):
        raise CodeError(reply.get("error", "unknown sandbox error"))
    out = []
    for vals in reply["weights"]:
        if len(vals) != len(data):
            raise CodeError(f"weights has {len(vals)} values for {len(data)} days")
        out.append(pd.Series([np.nan if v is None else v for v in vals], index=data.index, dtype=float))
    return out


def _same(a: pd.Series, b: pd.Series) -> bool:
    x, y = a.to_numpy(), b.to_numpy()
    nx, ny = np.isnan(x), np.isnan(y)
    return bool(np.array_equal(nx, ny) and np.allclose(x[~nx], y[~ny], rtol=1e-9, atol=1e-12))


def lookahead_problems(code: str, data: pd.DataFrame, trials: dict[str, dict],
                       base: dict[str, pd.Series] | None = None,
                       cuts: tuple[float, ...] = CUTS) -> tuple[list[str], int]:
    """Run the causality and determinism tests. Returns (problems, number of checks passed or failed)."""
    names, params = list(trials), list(trials.values())
    if base is None:
        base = dict(zip(names, run(code, data, params)))
    problems: list[str] = []
    checks = 0
    again = dict(zip(names, run(code, data, params)))
    for n in names:
        checks += 1
        if not _same(base[n], again[n]):
            problems.append(f"trial {n}: two runs on the same data gave different weights; seed any "
                            "randomness with np.random.default_rng(<fixed seed>)")
    for q in cuts:
        cut = int(len(data) * q)
        shocked = data.copy()
        cols = [c for c in RETURN_COLUMNS if c in shocked]
        shocked.iloc[cut + 1:, [shocked.columns.get_loc(c) for c in cols]] = -3 * data.iloc[cut + 1:][cols].to_numpy()
        changed = dict(zip(names, run(code, shocked, params)))
        removed = dict(zip(names, run(code, data.iloc[: cut + 1], params)))
        day = data.index[cut].date()
        for n in names:
            checks += 2
            head = base[n].iloc[: cut + 1]
            if not _same(head, changed[n].iloc[: cut + 1]):
                problems.append(f"trial {n}: weights up to {day} change when later returns change (look-ahead)")
            if not _same(head, removed[n]):
                problems.append(f"trial {n}: weights up to {day} change when later rows are removed "
                                "(the code uses the sample's length, end date or a full-sample statistic)")
    return list(dict.fromkeys(problems)), checks


def approval_problem(ledger, spec_hash: str, spec) -> str | None:
    """Why a frozen spec may not be backtested yet, or None. Only custom specs need approval."""
    impl = spec.implementation
    if impl.family != "custom":
        return None
    a = ledger.code_approval(spec_hash)
    if a is None:
        return (f"awaiting owner approval: this spec runs agent-written code. The owner must read it "
                f"(qrd show-code {spec_hash[:12]}) and approve it (qrd approve {spec_hash[:12]}) first.")
    if a["code_sha256"] != code_sha256(impl.code):
        return "the approval on record is for different code; refusing to run"
    return None
