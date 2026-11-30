# Google Kubernetes Engine (GKE)

The same manifests as the local cluster, with the `gke` overlay: images from Artifact Registry, a
`standard-rwo` disk, every pod on one node, and a $2 model-API cap for that environment (its acceptance run is a $0 replay).
[scripts/gke.ps1](../../scripts/gke.ps1) runs each step and prints what it does.

## What you do once

```powershell
winget install --id Google.CloudSDK -e      # the gcloud CLI (you accept Google's terms)
gcloud auth login                           # sign in in your browser
gcloud components install gke-gcloud-auth-plugin   # kubectl uses it to sign in to GKE
```

## Steps

```powershell
.\scripts\gke.ps1 setup   -Project <project-id>   # APIs, Artifact Registry repo, $10 budget alert
.\scripts\gke.ps1 push    -Project <project-id>   # push qrd and qrd-studio images
.\scripts\gke.ps1 cluster -Project <project-id>   # Autopilot cluster, about 10 minutes
.\scripts\gke.ps1 deploy  -Project <project-id>   # Secret from .env, apply the overlay, wait
.\scripts\k8s.ps1 mode replay /app/recordings/research-official -Overlay gke
.\scripts\k8s.ps1 run -Overlay gke qrd research --target 3
.\scripts\gke.ps1 teardown -Project <project-id>  # delete the cluster and images
.\scripts\gke.ps1 verify   -Project <project-id>  # nothing billable left
```

## Ideas behind each step

| Step | Cloud concept |
|---|---|
| `setup` | **APIs** are switched on per project. **Artifact Registry** is the private image store. A **budget alert** emails you at thresholds; it does not stop spending, so teardown matters. |
| `push` | Docker authenticates to the registry through gcloud (`configure-docker`). Images are tagged with the registry path. |
| `cluster` | **Autopilot**: Google runs the nodes and bills per pod resource request, which is why requests are small. |
| `deploy` | The same Kustomize base as locally; only the overlay differs. That is the portability the course is about. |
| `teardown` / `verify` | Deleting the cluster removes pods, disks and load balancers; images are deleted separately; `verify` lists what remains. |

## Next steps not done here

- **Secret Manager + workload identity**: pods read keys from Secret Manager with their own Google identity
  instead of a Kubernetes Secret made from `.env`.
- **Agent Engine / Cloud Run**: ADK agents can also run on Google's managed agent runtime; QRD keeps
  Kubernetes because the course is about multi-service deployments.
- **Cloud SQL** instead of SQLite, so several nodes (and one global budget) share one ledger.
