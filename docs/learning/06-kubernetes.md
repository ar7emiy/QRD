# Kubernetes in this project

**What you need to know:** Kubernetes runs containers for you and keeps them running. You describe
the state you want in YAML; controllers make it so and keep it so.

| Kubernetes object | QRD file | Compose equivalent |
|---|---|---|
| **Deployment**: keep N copies of a pod running, replace them when they die, roll out new versions | [k8s/base/services.yaml](../../k8s/base/services.yaml) | a service with `restart:` |
| **Service**: a stable DNS name and port in front of the pods | same file | the service name on the Compose network |
| **ConfigMap**: non-secret settings as environment variables | [k8s/base/config.yaml](../../k8s/base/config.yaml) | `environment:` |
| **Secret**: keys, created from `.env` by the script | `scripts/k8s.ps1 up` | `env_file: .env` |
| **PersistentVolumeClaim**: storage that outlives pods | [k8s/base/storage.yaml](../../k8s/base/storage.yaml) | the `qrd-data` volume |
| **Probes**: readiness (send traffic?) and liveness (restart?) | `readinessProbe`, `livenessProbe` | `healthcheck:` |
| **Job**: run to completion once | [k8s/jobs/desk-job.yaml](../../k8s/jobs/desk-job.yaml) | `docker compose run --rm desk` |
| **CronJob**: a Job on a schedule (the research loop, suspended until you enable it) | [k8s/base/research-cronjob.yaml](../../k8s/base/research-cronjob.yaml) | none |
| **Kustomize overlays**: one base, small per-environment changes | [k8s/overlays/local](../../k8s/overlays/local), [k8s/overlays/gke](../../k8s/overlays/gke) | `-f compose.offline.yml` |

Service names are identical to Compose (`data-mcp`, `lab`, ...), so the same URLs work in both places.

## Try it (Docker Desktop's cluster)

```powershell
.\scripts\k8s.ps1 up                                   # build, Secret from .env, deploy, wait for rollouts
.\scripts\k8s.ps1 status
kubectl -n qrd describe pod -l app=lab                 # events, probes, resources
.\scripts\k8s.ps1 chaos                                # delete the lab pod; the Deployment replaces it
.\scripts\k8s.ps1 mode replay /app/recordings/research-official   # every service replays recordings ($0)
.\scripts\k8s.ps1 run qrd research --target 3          # the autonomous loop as a one-off Job
kubectl -n qrd logs -l app=studio --tail 30
.\scripts\k8s.ps1 down                                 # deletes the namespace and the data volume
```

Enable the weekly research loop (it spends real money in live mode):

```powershell
kubectl -n qrd patch cronjob research -p '{\"spec\":{\"suspend\":false}}'
```

## Things worth noticing

- **Model mode is per service.** The lab and the studio call models too, so a replay needs every service
  in replay mode, which is why the mode lives in the shared ConfigMap and `mode` restarts the services.
  The first attempt only switched the Job and quietly made live calls; the script now refuses to restart
  unless the ConfigMap really changed.
- **One ReadWriteOnce volume.** Every pod mounts the same disk, which works because Docker Desktop has a
  single node. On GKE a pod-affinity rule keeps the pods on one node; more nodes would need a
  ReadWriteMany class (Filestore) or a database instead of SQLite.
- **`imagePullPolicy: Never`** locally: the cluster uses the images Docker Desktop already has. On GKE the
  overlay points at Artifact Registry instead.
- **Non-root pods** (`runAsUser: 10001`, `fsGroup` so the volume is writable), resource requests and limits
  on every container.
- **Jobs do not retry blindly** (`backoffLimit: 0`): a failed research run is investigated, not repeated.
