# Docker in this project

**What you need to know:** an *image* is a frozen filesystem plus a start command; a *container*
is a running copy of an image; a *volume* is storage that outlives containers; *Compose* starts
several containers on a private network where they find each other by service name.

## Where it shows up

| Concept | File | What to notice |
|---|---|---|
| Image | [docker/Dockerfile](../../docker/Dockerfile) | Dependencies are installed before the source is copied, so editing code doesn't reinstall packages (layer caching). Runs as a non-root user. |
| One image, many services | [docker-compose.yml](../../docker-compose.yml) | `data-mcp`, `backtest-mcp`, `lab` and `desk` all use `qrd:local`; only `command` differs. One service owns the build so Compose doesn't build the same tag three times in parallel (we hit that error). |
| Service discovery | `QRD_*_URL` variables | Containers reach each other as `http://data-mcp:8101`, never `localhost`. |
| Volume | `qrd-data:/data` | Ledger, downloaded data, results and certificates are shared by all services and survive restarts. |
| Health checks | `lab.healthcheck` | `--wait` and `depends_on: condition: service_healthy` hold the desk until the lab answers. |
| Profiles | `desk.profiles: ["run"]` | The desk is a job, not a server: `up` skips it; `run` starts it once. |
| Overlays | [compose.offline.yml](../../compose.offline.yml) | A second file overrides environment variables. Same images, different behaviour. |
| Secrets | `env_file: .env` | Keys enter containers as environment variables; `.env` is gitignored. On Kubernetes this becomes a Secret, on GCP Secret Manager. |
| Ports | `127.0.0.1:8101:8101` | Published only on loopback, so nothing is exposed to your network. |

## Try it

```powershell
docker compose -f docker-compose.yml -f compose.offline.yml -p qrd-offline up -d --build --wait
docker compose -p qrd-offline ps
docker compose -p qrd-offline logs lab --tail 20
docker compose -f docker-compose.yml -f compose.offline.yml -p qrd-offline run --rm desk qrd run ideas/vol-managed-equity.md
docker compose -p qrd-offline exec lab ls /data/reports
docker volume ls
docker compose -p qrd-offline down -v
```

`-p` (project name) keeps the offline stack and its volume separate from the live one.

## Problems we hit

- **Docker Desktop would not start:** `initializing Inference manager ... dockerInference: The file cannot be
  accessed by the system`. Two stale Unix-socket files from August 2025 in `%LOCALAPPDATA%\Docker\run`
  could not be deleted from Windows; `rm` from inside WSL removed them, and Docker started.
- **`image "qrd:local": already exists`:** parallel builds of one tag. Fixed by building in one service.
