# 10 · Agent-written strategy code: sandbox, look-ahead tests, owner approval

Until this step, a paper could be tested only if its rule fit a fixed strategy family or could be written
as a building-block program (doc 08). Rules that keep state across days and feed their own results back
cannot be written that way. One example is a volatility controller that adjusts exposure from the
strategy's own realized volatility. Others are models refitted on past data and recursions. The first
unattended session hit exactly this: one of four queued ideas ended "no spec approved". The fix lets the
Spec Writer write the rule as Python, and surrounds that code with four layers.

## The contract

A spec with `"family": "custom"` carries `implementation.code`: one function.

```python
def weights(data, params):
    # data: DataFrame, one row per trading day: mkt, rf, mkt_excess, smb, hml, mom
    # params: this trial's parameters, from implementation.trials
    # return: target weight decided at each day's close, NaN while warming up
```

Every trial runs the same code with its own `params`, so trials still mean "the same rule with different
settings" and are all charged to the Deflated Sharpe. The code is part of the spec, so it is part of the
spec hash: changing one character is a new spec and, once tested, a new version.
Files: `src/qrd/quant/custom.py` (`CONTRACT`), `src/qrd/contracts.py` (`Implementation.code`).

## Layer 1: code rules (`check_code`)

The source is parsed (`ast`) and refused if it imports anything except numpy, pandas and math. It is also
refused if it uses names such as `open`, `eval` or `getattr`, attributes starting with `_` (the usual way
out of a Python jail), file functions like `read_csv` and `to_csv`, string evaluation (`DataFrame.eval`,
`query`), classes or `with`. These rules give the writer a precise error in the same round. They are
not the security boundary: Python cannot be made safe by inspecting source, and the docs say so.

## Layer 2: the sandbox (the boundary)

`src/qrd/sandbox/` is a small HTTP service (`POST /run`) that runs in its own container:

| Property | Compose (`docker-compose.yml`) | Kubernetes (`k8s/base/sandbox.yaml`) |
|---|---|---|
| No API keys | not built on the shared `*common` block, so no `env_file` | no `envFrom`; only the token, picked by key from the Secret |
| No data | no volume | no PersistentVolumeClaim; `automountServiceAccountToken: false` |
| No way out | only on network `sandbox` with `internal: true` (no gateway) | NetworkPolicy: ingress from backtest-mcp and run Jobs, no egress |
| Can't change itself | `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges`, `pids_limit` | `readOnlyRootFilesystem`, drop ALL, no privilege escalation |

Inside, each request starts a fresh `python -I -m qrd.sandbox.worker` with an empty environment and a
wall-clock timeout (`runner.py`). The worker imports numpy and pandas first, then lowers its own limits:
CPU seconds, 3 GB of memory, no file writes (`RLIMIT_FSIZE=0`), no new processes (`RLIMIT_NPROC=0`) and
16 file descriptors. Only then does it run the code, with a reduced set of builtins and an import function
that refuses anything outside numpy, pandas and math (`worker.py`). Anything the code prints is
discarded, so it cannot forge the reply.

Two details learned while building it:
- numpy's C code imports its own submodules through the import function of whoever called it, which here
  is the strategy. The runtime guard therefore allows `numpy.*` and `pandas.*`, while the static rules
  keep the strategy itself from importing submodules.
- Docker Desktop's built-in Kubernetes does not enforce NetworkPolicy. There, the other layers carry the
  protection; GKE's Dataplane V2 enforces it.

The desk and the backtest server never run the code themselves: `custom.run()` sends it to
`QRD_SANDBOX_URL`, and refuses if none is set. (Tests set `QRD_SANDBOX_LOCAL=1` to use the same worker
in a subprocess.)

Check it yourself with the stack running: from inside the sandbox, `socket.connect(("1.1.1.1", 443))`
fails, `data-mcp` does not resolve, `/data` does not exist and writing under `/app` fails.

## Layer 3: look-ahead tests (`lookahead_problems`)

Building blocks are causal by construction; free-form code is not, so the test is stronger:
- **Changed future.** At 4 cut points (30%, 50%, 70%, 90% of the sample), later returns are negated and
  tripled. Weights up to the cut must not move.
- **Removed future.** The same cut points, with later rows deleted. This catches code that uses the
  sample's length, its end date or a full-sample statistic, which a shock can miss.
- **Repeat run.** The same input twice must give identical weights (fixed seeds).

For a spec with two trials that is 18 checks. They run twice: on 40 synthetic years before the spec can
be frozen (`SpecCheck`), and on the real data before a study is scored (`study.run`). The tests in
`tests/test_custom.py` include code that uses a full-sample mean, `shift(-1)`, `len(data)` and unseeded
randomness; each is caught.

## Layer 4: the owner's approval, before any result

A frozen custom spec is not sent to the lab. The freezer records `code_awaiting_approval`, the report
says "Awaiting owner approval. Nothing has been backtested", and the Research Lead treats it as parked,
not as a verdict. You then:

```powershell
docker compose run --rm desk qrd show-code <hash>   # rules, trials, the code, the Skeptic's last review
docker compose run --rm desk qrd approve <hash>     # type "approve"; records the code's sha256
docker compose run --rm desk qrd test <hash>        # lab, report, videos: the usual path
```

Approval comes before results on purpose. If you saw the verdict first, approving or rejecting the code
would be one more way to choose the outcome. The backtest server checks the approval itself
(`approval_problem` in `run_study`): it must exist and match the code's hash. No agent has a tool that
writes it, and the Research Lead can test an idea only after its status becomes "approved".

`qrd spec-status <hash>` prints the order of events from the ledger (parked, approved, tested); the
acceptance script uses it to prove the order on every replay.

## Where it sits in the flow

```
spec_writer --(code in spec)--> spec_check --(sandbox: rules, run, 18 checks)--> skeptic (+ code checklist)
   --> freezer --(custom: park, log code hash)--> report "awaiting approval"
owner: show-code -> approve
qrd test / Research Lead --> lab --> backtest MCP --(approval? hash?)--> sandbox --> study --> report, videos
```

## Exercises

1. Run `pytest tests/test_custom.py -k cheats` and read which test catches each cheat.
2. Write a strategy whose weights use `data["mkt"].rolling(21, center=True).mean()` and pass it to
   `strategies.trial_problems("custom", {"a": {}}, code)` (with `QRD_SANDBOX_LOCAL=1`). Which check fails?
3. With the stack up, run `docker compose exec sandbox python -c "import socket; socket.create_connection(('1.1.1.1', 443), 3)"`.
4. Approve a spec, then edit its code in the ledger by hand and run `qrd test`. The backtest server refuses
   twice over: the stored spec no longer matches its hash, and the approval is for different code.
