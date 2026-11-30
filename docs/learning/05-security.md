# Secrets, authentication and budgets

**What you need to know:** a *secret* is a value that grants access (API keys, tokens) and must never
reach git, a log or a model. *Authentication* is how one service proves to another that it may call
it. A *budget* is the third control: even a correct, authenticated system must not be able to spend
without limit.

## Secrets: where each one lives

| Where | How keys get in | What protects them |
|---|---|---|
| Laptop (Compose) | `.env` read through `env_file:` | `.env` is gitignored; [scripts/check_public.py](../../scripts/check_public.py) fails CI if a key pattern appears in any tracked file |
| Kubernetes | `scripts/k8s.ps1 up` creates the `qrd-api-keys` Secret from `.env` (API keys and the service token only) | never written into a manifest; settings such as the budget stay in the ConfigMap |
| Google Cloud | same Secret on GKE; the next step is Secret Manager with workload identity | covered in [07-gke.md](07-gke.md) |

Rules this project follows: keys are read by the SDKs from the environment and never pass through QRD
code; nothing prints them; the publication check runs in CI on every push; and all commits use a no-reply
email.

## Service-to-service authentication

Every MCP server and A2A service checks `Authorization: Bearer <QRD_INTERNAL_TOKEN>`
([src/qrd/servers/auth.py](../../src/qrd/servers/auth.py)). Callers add it: `McpToolset(headers=...)`
for MCP, and an `httpx` client with the header for `RemoteA2aAgent`. The A2A *agent card* stays
public, because publishing it is how A2A discovery works.

- A shared token is the simplest real control: one secret per environment, rotated by changing it in
  one place. The offline demo uses a fixed, non-secret token, since it has nothing to protect.
- Transport: A2A traffic is HTTPS inside Compose and Kubernetes (a local CA, see [04-a2a.md](04-a2a.md)),
  so the token is never sent in clear text between services. MCP traffic stays on the private network.
- The cloud upgrade is **workload identity**: each service gets its own identity and the platform
  issues short-lived signed tokens, so there is no long-lived shared secret to leak.

Try it:

```powershell
docker compose up -d --wait
curl.exe -s -o NUL -w "%{http_code}`n" http://localhost:8101/mcp              # 401: no token
curl.exe -s -k -w "`n" https://localhost:8201/.well-known/agent-card.json      # the card is public
```

## Budgets

The spend guard ([src/qrd/llm/guard.py](../../src/qrd/llm/guard.py)) reserves the worst case before
every model call (estimated prompt plus the maximum output) and refuses calls that would cross the cap.
Two lessons from building it:

1. **Cap the output.** Gemini had no output limit at first; one Spec Writer turn produced 19,000 tokens
   while the guard assumed 8,192. Every Gemini role now has `max_output_tokens` and a reasoning level
   (`gemini_thinking` in [config/models.yaml](../../config/models.yaml)).
2. **A cap belongs to a ledger.** Each environment (laptop, dev project, local cluster, GKE) has its own
   ledger, so each has its own cap; they are set so their sum stays under the owner's total. A single
   shared ledger (a cloud database) would make the cap global; that is the production design.

Provider-side limits (spend caps in each provider's console) are the outer layer, and the GCP budget
alert covers cloud resources.
