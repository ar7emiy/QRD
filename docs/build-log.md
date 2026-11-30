# Build log

Source material for the build video. Every entry should trace to a commit, a test or the ledger.

## 2026-11-29: Phases 0 to 2, offline

**Setup**
- Repo `ar7emiy/QRD`, branch `phase-0-2-first-e2e`. Pinned: google-adk 2.15.1 (a2a extra), a2a-sdk 1.3.1,
  mcp 2.3.0, litellm 1.111.1, anthropic 2.14.0, Python 3.13.
- Docker Desktop failed to start: stale socket files from 2025 in `%LOCALAPPDATA%\Docker\run`, undeletable
  from Windows. Removed from WSL; engine 28.3.2 up, Compose 2.38.2.

**Decisions**
- Three services plus two MCP servers. A2A only at the desk/lab boundary.
- The verdict is code: thresholds in `config/gate.yaml`, committed before any real-data backtest.
- The lab receives a spec hash, not a spec, so nothing can alter a spec in transit.
- Models are chosen per role from `config/models.yaml`; the Skeptic is chosen by a 12-case test set.
- Spend guard reserves worst-case cost before each call (estimated prompt + 8,192 output tokens) and blocks
  calls that would cross the cap. Recorded cost ignores cache discounts, so it is an upper bound.
- Ken French data downloaded at run time, never committed. FRED left out over its terms.

**Things that broke, and fixes**
| Problem | Fix |
|---|---|
| Look-ahead test missed a deliberately cheating strategy (random shock sometimes kept signs) | Deterministic shock (negate and triple later returns) and compare signals directly |
| `anthropic` not installed by ADK | Added and pinned |
| Compose built one image tag three times in parallel | One service owns the build |
| ADK A2A refused `http://lab:8201` | Local CA and HTTPS for the lab |
| Python 3.13 rejected the certificate (`Missing Authority Key Identifier`) | Added key-identifier extensions; test now does a real strict handshake |
| Private project names in the first commit | Amended before any push; private plans moved to gitignored `private/` |

**Verified**
- 16 tests pass (engine timing, leverage clipping, look-ahead perturbation incl. a cheat it must catch,
  parameter validation, study on synthetic data, prior trials lowering the Deflated Sharpe, JSON
  extraction, all eval cases schema-valid, trial limits, budget block with no key and no network, TLS).
- Offline end to end in Docker Compose: spec, review, freeze, A2A over HTTPS, MCP `run_study`,
  code verdict, report. Verdict on synthetic data: reject (alpha t-stat 1.23 < 2.0). $0.
- Ken French daily data: 1926-11-03 to 2026-09-30, 26,237 rows, no gaps.

**Not yet done**
- Live runs: smoke test, Skeptic model comparison, first real end-to-end result. Waiting for API keys.
