param([int]$Workers = 8, [string]$PythonCmd = "python")
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot
$DbPath = Join-Path $RepoRoot "pipeline\queue.db"
if (-not (Test-Path $DbPath)) {
  & $PythonCmd pipeline/coordinator.py --seed
}
$Plan = @(
  @("w1","rbi_guidelines"), @("w2","rbi_guidelines"),
  @("w3","consumer_laws"), @("w4","consumer_laws"),
  @("w5","data_protection_laws"), @("w6","data_protection_laws"),
  @("w7","bank_tnc_corpus"), @("w8","bank_tnc_corpus")
)
if ($Workers -lt 8) { $Plan = $Plan[0..($Workers-1)] }
New-Item -ItemType Directory -Force -Path (Join-Path $RepoRoot "pipeline\logs") | Out-Null
foreach ($p in $Plan) {
  $Wid = $p[0]; $Dom = $p[1]
  $Title = "RAG-Worker-$Wid [$Dom]"
  $Log = Join-Path $RepoRoot "pipeline\logs\worker_$Wid.log"
  $Inner = "cd '$RepoRoot'; `$Host.UI.RawUI.WindowTitle = '$Title'; $PythonCmd -u pipeline/worker.py --worker-id $Wid --domain $Dom 2>&1 | Tee-Object -FilePath '$Log'"
  Start-Process powershell.exe -ArgumentList "-NoExit","-Command",$Inner
  Write-Host "launched $Wid ($Dom)"
  Start-Sleep -Milliseconds 400
}
$MonLog = Join-Path $RepoRoot "pipeline\logs\monitor.log"
$MonInner = "cd '$RepoRoot'; `$Host.UI.RawUI.WindowTitle = 'RAG-Monitor-LIVE'; $PythonCmd -u pipeline/monitor.py --interval 3 2>&1 | Tee-Object -FilePath '$MonLog'"
Start-Process powershell.exe -ArgumentList "-NoExit","-Command",$MonInner
Write-Host "launched monitor"
& $PythonCmd pipeline/coordinator.py --stats
