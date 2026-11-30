<#
QRD on Kubernetes (Docker Desktop's cluster, or GKE with -Overlay gke after scripts/gke.ps1 setup).

  .\scripts\k8s.ps1 up                       build images, create the secret from .env, deploy, wait
  .\scripts\k8s.ps1 run qrd run ideas/vol-managed-equity.md   run a one-off Job and stream its log
  .\scripts\k8s.ps1 run qrd research --target 3          the Research Lead, as the CronJob would run it
  .\scripts\k8s.ps1 mode replay /app/recordings/live-2026-11-29   every service replays recorded replies ($0)
  .\scripts\k8s.ps1 mode live              back to real model calls
  .\scripts\k8s.ps1 status                   pods, services, jobs
  .\scripts\k8s.ps1 chaos                    delete the lab pod and time how long Kubernetes takes to replace it
  .\scripts\k8s.ps1 down                     delete everything in the qrd namespace (the data volume too)
#>
param(
    [Parameter(Position = 0)][ValidateSet("up", "run", "mode", "status", "chaos", "down")][string]$Action = "status",
    [Parameter(Position = 1, ValueFromRemainingArguments = $true)][string[]]$Command,
    [string[]]$Env = @(),
    [ValidateSet("local", "gke")][string]$Overlay = "local",
    [string]$Context = ""
)
# Continue, not Stop: Windows PowerShell 5.1 turns any redirected stderr from docker or kubectl into a
# terminating error under Stop. Exit codes are checked explicitly where they matter.
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
if (-not $Context) { $Context = if ($Overlay -eq "local") { "docker-desktop" } else { (kubectl config current-context) } }
$k = @("--context", $Context, "-n", "qrd")

function Wait-Rollouts {
    foreach ($d in "data-mcp", "backtest-mcp", "literature-mcp", "lab", "studio", "sandbox") {
        kubectl @k rollout status "deployment/$d" --timeout=600s | Out-Host
    }
}

switch ($Action) {
    "up" {
        if ($Overlay -eq "local") { docker compose build data-mcp studio | Out-Host }
        kubectl --context $Context apply -f k8s/base/namespace.yaml | Out-Host
        if (Test-Path .env) {
            # The Secret is made from .env at deploy time; keys never appear in a manifest or in git.
            # Only the API keys go in: settings such as the budget come from the ConfigMap, because
            # each environment has its own ledger and therefore its own cap.
            $keys = New-TemporaryFile
            Get-Content .env | Where-Object { $_ -match '^([A-Z_]+_API_KEY|QRD_INTERNAL_TOKEN)=' } | Set-Content -Encoding ascii $keys
            kubectl @k create secret generic qrd-api-keys --from-env-file=$keys --dry-run=client -o yaml |
                kubectl @k apply -f - | Out-Host
            Remove-Item $keys
        }
        kubectl --context $Context apply -k "k8s/overlays/$Overlay" | Out-Host
        Wait-Rollouts
        kubectl @k get pods -o wide | Out-Host
    }
    "run" {
        if (-not $Command) { $Command = @("qrd", "run", "ideas/vol-managed-equity.md") }
        $job = Get-Content k8s/jobs/desk-job.yaml -Raw
        $argsYaml = "[" + (($Command | ForEach-Object { '"' + ($_ -replace '"', '\"') + '"' }) -join ", ") + "]"
        $job = $job -replace 'args: \[.*\]', "args: $argsYaml"
        $extra = @('{name: SSL_CERT_FILE, value: /data/tls/bundle.pem}') + ($Env | ForEach-Object {
            $kv = $_ -split "=", 2; "{name: $($kv[0]), value: `"$($kv[1])`"}" })
        $job = $job -replace 'env: \[\{name: SSL_CERT_FILE, value: /data/tls/bundle.pem\}\]', ("env: [" + ($extra -join ", ") + "]")
        if ($Overlay -eq "gke") {
            $img = (kubectl @k get deployment lab -o jsonpath="{.spec.template.spec.containers[0].image}")
            $job = $job -replace 'image: qrd:local', "image: $img" -replace 'imagePullPolicy: Never', 'imagePullPolicy: IfNotPresent'
        }
        $name = ($job | kubectl --context $Context create -f - -o name)
        Write-Host "Started $name"
        kubectl @k wait --for=condition=ready pod -l "job-name=$($name.Split('/')[1])" --timeout=300s | Out-Null
        kubectl @k logs -f $name | Out-Host
        # the log stream ends a moment before the Job's status is updated
        kubectl @k wait --for=condition=complete $name --timeout=120s 2>$null | Out-Null
        $ok = kubectl @k get $name -o jsonpath="{.status.succeeded}"
        if ($ok -ne "1") { Write-Host "Job failed"; exit 1 }
        Write-Host "Job succeeded"
    }
    "mode" {
        # Model mode is per service (the lab and the studio call models too), so it lives in the
        # shared ConfigMap; changing it restarts the services so they pick it up.
        $mode = if ($Command) { $Command[0] } else { "live" }
        $patch = @{ data = @{ QRD_MODEL_MODE = $mode; QRD_LITERATURE_MODE = $(if ($mode -eq "replay") { "cache" } else { "live" }) } }
        if ($Command.Count -gt 1) { $patch.data.QRD_REPLAY_DIR = $Command[1] }
        # pass the patch as a file: Windows PowerShell strips the quotes from JSON given as an argument
        $file = New-TemporaryFile
        $patch | ConvertTo-Json -Compress | Set-Content -Encoding ascii $file
        kubectl @k patch configmap qrd-config --type merge --patch-file $file | Out-Host
        Remove-Item $file
        $now = kubectl @k get configmap qrd-config -o jsonpath="{.data.QRD_MODEL_MODE}"
        if ($now -ne $mode) { throw "ConfigMap still says $now; not restarting" }
        foreach ($d in "data-mcp", "backtest-mcp", "literature-mcp", "lab", "studio", "sandbox") { kubectl @k rollout restart "deployment/$d" | Out-Null }
        Wait-Rollouts
    }
    "status" {
        kubectl @k get pods,svc,jobs,cronjobs,pvc | Out-Host
    }
    "chaos" {
        $pod = kubectl @k get pod -l app=lab -o jsonpath="{.items[0].metadata.name}"
        $t = Get-Date
        kubectl @k delete pod $pod --wait=false | Out-Host
        kubectl @k wait --for=delete "pod/$pod" --timeout=120s | Out-Null
        kubectl @k rollout status deployment/lab --timeout=300s | Out-Host
        $new = kubectl @k get pod -l app=lab -o jsonpath="{.items[0].metadata.name}"
        Write-Host ("Deleted {0}; replacement {1} ready after {2:n0} s" -f $pod, $new, ((Get-Date) - $t).TotalSeconds)
    }
    "down" {
        kubectl --context $Context delete namespace qrd --wait=true | Out-Host
    }
}
