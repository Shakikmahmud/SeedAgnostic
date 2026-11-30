$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$barleyPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $barleyPython)) { & (Join-Path $PSScriptRoot 'install.ps1') }
$barleyUrl = 'http://127.0.0.1:8765'
try {
    $barleyHealth = Invoke-RestMethod "$barleyUrl/api/health" -TimeoutSec 2
    if ($barleyHealth.app -eq 'barley-review') { Start-Process $barleyUrl; Write-Host "Barley Review is already running: $barleyUrl"; exit 0 }
} catch {}
$barleyDataDir = if ($env:BARLEY_REVIEW_HOME) { $env:BARLEY_REVIEW_HOME } else { Join-Path $env:LOCALAPPDATA 'BarleyReview' }
$barleyLogDir = Join-Path $barleyDataDir 'logs'
New-Item -ItemType Directory -Force -Path $barleyLogDir | Out-Null
$barleyPythonWindowless = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
$barleyRunScript = Join-Path $PSScriptRoot 'run.py'
Start-Process -FilePath $barleyPythonWindowless -ArgumentList @("`"$barleyRunScript`"", '--no-browser') -WorkingDirectory $PSScriptRoot -RedirectStandardOutput (Join-Path $barleyLogDir 'launcher-output.log') -RedirectStandardError (Join-Path $barleyLogDir 'launcher-error.log') | Out-Null
for ($barleyAttempt = 0; $barleyAttempt -lt 40; $barleyAttempt++) {
    Start-Sleep -Milliseconds 300
    try {
        $barleyHealth = Invoke-RestMethod "$barleyUrl/api/health" -TimeoutSec 1
        if ($barleyHealth.app -eq 'barley-review') {
            Start-Process $barleyUrl
            Write-Host "Barley Review is running: $barleyUrl" -ForegroundColor Green
            Write-Host 'You can close this window. Use STOP_WINDOWS.bat when you want to stop the app.'
            exit 0
        }
    } catch {}
}
throw "The app did not start. Open $barleyLogDir\launcher-error.log for the error, or run .venv\Scripts\python.exe run.py in VS Code."
