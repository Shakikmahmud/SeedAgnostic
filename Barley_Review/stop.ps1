param([switch]$Force)
$ErrorActionPreference = 'Stop'
$barleyDataDir = if ($env:BARLEY_REVIEW_HOME) { $env:BARLEY_REVIEW_HOME } else { Join-Path $env:LOCALAPPDATA 'BarleyReview' }
$barleyPidFile = Join-Path $barleyDataDir 'server.json'
if (-not (Test-Path $barleyPidFile)) { Write-Host 'No running app record was found.'; exit 0 }
$barleyServer = Get-Content -Raw $barleyPidFile | ConvertFrom-Json
$barleyProcessId = [int]$barleyServer.pid
$barleyProcess = Get-CimInstance Win32_Process -Filter "ProcessId = $barleyProcessId" -ErrorAction SilentlyContinue
if (-not $barleyProcess) { Write-Host 'Barley Review has already stopped.'; exit 0 }
$barleyExpectedScript = (Join-Path $PSScriptRoot 'run.py').ToLowerInvariant()
if (-not $barleyProcess.CommandLine -or -not $barleyProcess.CommandLine.ToLowerInvariant().Contains($barleyExpectedScript)) { throw 'The recorded process is not this Barley Review installation. It was left running.' }
try {
    $barleyHealth = Invoke-RestMethod "http://127.0.0.1:$($barleyServer.port)/api/health" -TimeoutSec 2
    if ($barleyHealth.busy -and -not $Force) { throw 'A job is running. Finish or cancel it in the app first.' }
} catch {
    if ($_.Exception.Message -like '*job is running*') { throw }
}
Stop-Process -Id $barleyProcessId
Remove-Item $barleyPidFile -ErrorAction SilentlyContinue
Write-Host 'Barley Review stopped. Local data and annotations are retained.'
