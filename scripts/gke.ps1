<#
QRD on Google Kubernetes Engine (Autopilot), step by step. Every step prints what it does.

Before the first run (you, once):
  winget install --id Google.CloudSDK -e      install the gcloud CLI (accepts Google's terms)
  gcloud auth login                           sign in (opens a browser)
  gcloud components install gke-gcloud-auth-plugin   kubectl needs it to talk to GKE (if it refuses to run
                                              non-interactively, follow the CLOUDSDK_PYTHON hint it prints)

Then:
  .\scripts\gke.ps1 setup   -Project <id>     enable APIs, Artifact Registry repo, $10 budget alert
  .\scripts\gke.ps1 push    -Project <id>     tag and push qrd:local and qrd-studio:local
  .\scripts\gke.ps1 cluster -Project <id>     create the Autopilot cluster (about 10 minutes)
  .\scripts\gke.ps1 deploy  -Project <id>     secret from .env, apply the gke overlay, wait
  .\scripts\k8s.ps1 run -Overlay gke qrd run ideas/vol-managed-equity.md    (any run, as locally)
  .\scripts\gke.ps1 teardown -Project <id>    delete the cluster and the images
  .\scripts\gke.ps1 verify  -Project <id>     confirm nothing billable is left
#>
param(
    [Parameter(Position = 0, Mandatory = $true)][ValidateSet("setup", "push", "cluster", "deploy", "teardown", "verify")][string]$Action,
    [Parameter(Mandatory = $true)][string]$Project,
    [string]$Region = "us-central1",
    [string]$Cluster = "qrd",
    [int]$BudgetUsd = 10
)
# Continue, not Stop: Windows PowerShell 5.1 turns any redirected stderr from docker or kubectl into a
# terminating error under Stop. Exit codes are checked explicitly where they matter.
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$registry = "$Region-docker.pkg.dev/$Project/qrd"
function Step($msg) { Write-Host "`n== $msg" -ForegroundColor Cyan }

switch ($Action) {
    "setup" {
        Step "Use project $Project"
        gcloud config set project $Project
        Step "Enable the APIs QRD uses (Kubernetes Engine, Artifact Registry, budgets)"
        gcloud services enable container.googleapis.com artifactregistry.googleapis.com billingbudgets.googleapis.com
        Step "Create a Docker repository in Artifact Registry ($Region)"
        $exists = gcloud artifacts repositories list --location $Region --format "value(name)" | Select-String "/qrd$"
        if (-not $exists) {
            gcloud artifacts repositories create qrd --repository-format docker --location $Region --description "QRD images"
        }
        Step "Budget alert at `$$BudgetUsd (emails billing admins at 50, 90 and 100 percent; it does not stop spend)"
        $billing = (gcloud billing projects describe $Project --format "value(billingAccountName)") -replace "billingAccounts/", ""
        gcloud billing budgets create --billing-account $billing --display-name "qrd-$Project" `
            --budget-amount "${BudgetUsd}USD" --filter-projects "projects/$Project" `
            --threshold-rule percent=0.5 --threshold-rule percent=0.9 --threshold-rule percent=1.0
    }
    "push" {
        Step "Let Docker push to Artifact Registry"
        gcloud auth configure-docker "$Region-docker.pkg.dev" --quiet
        foreach ($img in "qrd", "qrd-studio") {
            Step "Push $img"
            docker tag "${img}:local" "$registry/${img}:v1"
            docker push "$registry/${img}:v1"
        }
    }
    "cluster" {
        Step "Create Autopilot cluster $Cluster in $Region (Google manages nodes; you pay per pod request)"
        gcloud container clusters create-auto $Cluster --region $Region --project $Project
        gcloud container clusters get-credentials $Cluster --region $Region --project $Project
    }
    "deploy" {
        gcloud container clusters get-credentials $Cluster --region $Region --project $Project
        $ctx = kubectl config current-context
        Step "Namespace and the API-key Secret (from .env; never stored in git or in a manifest)"
        kubectl --context $ctx apply -f k8s/base/namespace.yaml
        # only keys and the service token: settings in .env (mode, budget) must not override the ConfigMap
        $keys = New-TemporaryFile
        Get-Content .env | Where-Object { $_ -match '^([A-Z_]+_API_KEY|QRD_INTERNAL_TOKEN)=' } | Set-Content -Encoding ascii $keys
        kubectl --context $ctx -n qrd create secret generic qrd-api-keys --from-env-file=$keys --dry-run=client -o yaml |
            kubectl --context $ctx -n qrd apply -f -
        Remove-Item $keys
        Step "Apply the gke overlay with this project's image names"
        (kubectl kustomize k8s/overlays/gke) -replace "REGION-docker.pkg.dev/PROJECT/qrd/", "$registry/" |
            kubectl --context $ctx apply -f -
        foreach ($d in "data-mcp", "backtest-mcp", "literature-mcp", "lab", "studio", "sandbox") {
            kubectl --context $ctx -n qrd rollout status "deployment/$d" --timeout=900s
        }
        kubectl --context $ctx -n qrd get pods -o wide
    }
    "teardown" {
        Step "Delete the qrd namespace first, so Kubernetes releases (and deletes) the data volume's disk"
        gcloud container clusters get-credentials $Cluster --region $Region --project $Project 2>$null
        kubectl delete namespace qrd --wait=true 2>$null
        Step "Delete the cluster (pods and load balancers go with it)"
        gcloud container clusters delete $Cluster --region $Region --project $Project --quiet
        Step "Delete any disk a volume left behind (deleting a cluster does not delete them)"
        foreach ($line in (gcloud compute disks list --project $Project --filter "name~^pvc-" --format "value(name,zone.basename())" 2>$null)) {
            $n, $z = $line -split "\s+"
            gcloud compute disks delete $n --zone $z --project $Project --quiet
        }
        Step "Delete the pushed images"
        foreach ($img in "qrd", "qrd-studio") {
            gcloud artifacts docker images delete "$registry/$img" --delete-tags --quiet 2>$null
        }
    }
    "verify" {
        Step "Anything billable left?"
        $clusters = gcloud container clusters list --project $Project --format "value(name)"
        $disks = gcloud compute disks list --project $Project --format "value(name)" 2>$null
        $images = gcloud artifacts docker images list $registry --format "value(package)" 2>$null
        Write-Host "clusters: $(if ($clusters) { $clusters } else { 'none' })"
        Write-Host "disks:    $(if ($disks) { $disks } else { 'none' })"
        Write-Host "images:   $(if ($images) { $images } else { 'none' })"
        if ($clusters -or $disks -or $images) { exit 1 }
    }
}
