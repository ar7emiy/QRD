<#
Acceptance: proves QRD works end to end and repeatably. Every step is $0 (recorded model replies).

  .\scripts\acceptance.ps1                       laptop checks + Compose replay + local Kubernetes replay
  .\scripts\acceptance.ps1 -SkipKubernetes       laptop checks + Compose replay only
  .\scripts\acceptance.ps1 -Gke -Project <id>    also replay on an existing GKE deployment

What "pass" means:
  1. unit tests and the publication check pass;
  2. the offline demo (scripted replies, synthetic data) produces a report;
  3. replaying the recorded autonomous research session on a brand-new volume reproduces every recorded
     verdict and spec hash (recordings/<name>/expected.json), with a report and two videos per verdict;
  4. the same replay as a Kubernetes Job reproduces the same verdicts.
#>
param(
    [string]$Recording = "research-official",
    [switch]$SkipKubernetes,
    [switch]$Gke,
    [string]$Project = ""
)
# Continue, not Stop: Windows PowerShell 5.1 turns any redirected stderr from docker or kubectl into a
# terminating error under Stop. Exit codes are checked explicitly where they matter.
$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$results = [ordered]@{}
$expected = Get-Content "recordings/$Recording/expected.json" -Raw | ConvertFrom-Json
function Step($name) { Write-Host "`n=== $name" -ForegroundColor Cyan }
function Record($name, [bool]$ok, $detail) {
    $results[$name] = @{ ok = $ok; detail = $detail }
    Write-Host ("{0} {1}: {2}" -f $(if ($ok) { "PASS" } else { "FAIL" }), $name, $detail) -ForegroundColor $(if ($ok) { "Green" } else { "Red" })
}
function Compare-Verdicts($rows, $where) {
    # rows: idea_id, verdict, spec_hash (from the ledger of the environment that just replayed)
    $missing = @()
    foreach ($p in $expected.verdicts.PSObject.Properties) {
        $row = $rows | Where-Object { $_.idea_id -eq $p.Name } | Select-Object -First 1
        if (-not $row -or $row.verdict -ne $p.Value.verdict -or $row.spec_hash -ne $p.Value.spec_hash) {
            $missing += "$($p.Name): expected $($p.Value.verdict)/$($p.Value.spec_hash.Substring(0,12)), got $($row.verdict)/$(if ($row.spec_hash) { $row.spec_hash.Substring(0,12) })"
        }
    }
    Record "verdicts reproduced ($where)" ($missing.Count -eq 0) $(if ($missing) { $missing -join "; " } else { "$(@($expected.verdicts.PSObject.Properties).Count) verdicts, identical spec hashes" })
}
$ledgerQuery = "import sqlite3,json; c=sqlite3.connect('/data/ledger.sqlite'); c.row_factory=sqlite3.Row; print(json.dumps([dict(r) for r in c.execute('select i.idea_id, s.verdict, s.spec_hash from ideas i join specs p on p.idea_id=i.idea_id join studies s on s.spec_hash=p.spec_hash')]))"
$costQuery = "import sqlite3; c=sqlite3.connect('/data/ledger.sqlite'); print(round(c.execute('select coalesce(sum(cost_usd),0) from model_calls').fetchone()[0],6))"
$videoQuery = "import glob; print(len(glob.glob('/data/videos/*/short.mp4')), len(glob.glob('/data/videos/*/explainer.mp4')), len(glob.glob('/data/reports/*.md')))"

Step "1. Unit tests and publication check"
& .venv\Scripts\python -m pytest -q -p no:warnings | Select-Object -Last 1 | Out-Host
Record "unit tests" ($LASTEXITCODE -eq 0) "pytest"
& .venv\Scripts\python scripts\check_public.py | Select-Object -Last 1 | Out-Host
Record "publication check" ($LASTEXITCODE -eq 0) "secrets, private names, data rights, emails"

Step "2. Offline demo (scripted replies, synthetic data)"
$off = @("-f", "docker-compose.yml", "-f", "compose.offline.yml", "-f", "compose.ci.yml", "-p", "qrd-acc-offline")
docker compose @off down -v 2>$null | Out-Null
docker compose @off up -d --build --wait 2>$null | Out-Null
$out = docker compose @off run --rm desk qrd run ideas/vol-managed-equity.md 2>&1 | ForEach-Object { "$_" }
Record "offline demo" ([bool]($out | Select-String "Report written")) (($out | Select-String "Report written") -as [string])
docker compose @off down -v 2>$null | Out-Null

Step "3. Replay the recorded research session on a fresh Compose project"
$rep = @("-p", "qrd-acc")
$env:QRD_MODEL_MODE = "replay"; $env:QRD_REPLAY_DIR = "/app/recordings/$Recording"; $env:QRD_LITERATURE_MODE = "cache"
docker compose @rep down -v 2>$null | Out-Null
docker compose @rep up -d --wait 2>$null | Out-Null
$t = Get-Date
docker compose @rep run --rm desk qrd research --target $expected.target 2>&1 | ForEach-Object { "$_" } |
    Select-String -Pattern "VERDICT|VIDEO|review_gate|research_lead\] tool" | ForEach-Object { $_.Line } | Out-Host
$rows = (docker compose @rep run --rm --no-deps desk python -c $ledgerQuery 2>$null | Select-Object -Last 1) | ConvertFrom-Json
Compare-Verdicts $rows "Compose"
$cost = docker compose @rep run --rm --no-deps desk python -c $costQuery 2>$null | Select-Object -Last 1
Record "replay cost (Compose)" ([double]$cost -eq 0) "`$$cost in model calls"
$v = (docker compose @rep run --rm --no-deps desk python -c $videoQuery 2>$null | Select-Object -Last 1) -split " "
Record "videos and reports (Compose)" ([int]$v[0] -ge @($expected.verdicts.PSObject.Properties).Count -and [int]$v[1] -ge @($expected.verdicts.PSObject.Properties).Count) "$($v[0]) shorts, $($v[1]) explainers, $($v[2]) reports in $([int]((Get-Date) - $t).TotalMinutes) min"
docker compose @rep down -v 2>$null | Out-Null
Remove-Item Env:QRD_MODEL_MODE, Env:QRD_REPLAY_DIR, Env:QRD_LITERATURE_MODE -ErrorAction SilentlyContinue

function Test-Cluster($overlay, $label) {
    Step "Replay on $label"
    if ($overlay -eq "local") {
        & "$PSScriptRoot\k8s.ps1" down 2>$null | Out-Null
        & "$PSScriptRoot\k8s.ps1" up | Out-Null
    }
    & "$PSScriptRoot\k8s.ps1" mode replay "/app/recordings/$Recording" -Overlay $overlay | Out-Null
    & "$PSScriptRoot\k8s.ps1" chaos -Overlay $overlay | Select-Object -Last 1 | Out-Host
    & "$PSScriptRoot\k8s.ps1" run qrd research --target $expected.target -Overlay $overlay |
        Select-String -Pattern "VERDICT|VIDEO|Job succeeded|Job failed" | ForEach-Object { $_.Line } | Out-Host
    $ctx = if ($overlay -eq "local") { "docker-desktop" } else { kubectl config current-context }
    $rows = (kubectl --context $ctx -n qrd exec deploy/lab -- python -c $ledgerQuery | Select-Object -Last 1) | ConvertFrom-Json
    Compare-Verdicts $rows $label
    $cost = kubectl --context $ctx -n qrd exec deploy/lab -- python -c $costQuery
    Record "replay cost ($label)" ([double]$cost -eq 0) "`$$cost in model calls"
    $v = (kubectl --context $ctx -n qrd exec deploy/studio -- python -c $videoQuery) -split " "
    Record "videos and reports ($label)" ([int]$v[0] -ge 1) "$($v[0]) shorts, $($v[1]) explainers, $($v[2]) reports"
}
if (-not $SkipKubernetes) { Test-Cluster "local" "local Kubernetes" }
if ($Gke) { Test-Cluster "gke" "GKE" }

Step "Summary"
$failed = @($results.GetEnumerator() | Where-Object { -not $_.Value.ok })
$results.GetEnumerator() | ForEach-Object { "{0,-5} {1}" -f $(if ($_.Value.ok) { "PASS" } else { "FAIL" }), $_.Key } | Out-Host
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
New-Item -ItemType Directory -Force var/acceptance | Out-Null
$results | ConvertTo-Json -Depth 4 | Set-Content "var/acceptance/$stamp.json"
if ($failed.Count) { Write-Host "$($failed.Count) check(s) failed" -ForegroundColor Red; exit 1 }
Write-Host "All checks passed" -ForegroundColor Green
