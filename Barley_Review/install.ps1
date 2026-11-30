$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
$barleyPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $barleyPython)) {
    $barleyInterpreter = $null
    if (Get-Command py -ErrorAction SilentlyContinue) {
        foreach ($barleyVersion in @('-3.13', '-3.12', '-3.11')) {
            try { $barleyCandidate = & py $barleyVersion -c "import sys,struct; assert struct.calcsize('P')==8; print(sys.executable)" 2>$null }
            catch { continue }
            if ($LASTEXITCODE -eq 0 -and $barleyCandidate) { $barleyInterpreter = $barleyCandidate.Trim(); break }
        }
    }
    if (-not $barleyInterpreter -and (Get-Command python -ErrorAction SilentlyContinue)) {
        try { $barleyCandidate = & python -c "import sys,struct; assert (3,11) <= sys.version_info[:2] <= (3,13) and struct.calcsize('P')==8; print(sys.executable)" 2>$null }
        catch { $barleyCandidate = $null }
        if ($LASTEXITCODE -eq 0 -and $barleyCandidate) { $barleyInterpreter = $barleyCandidate.Trim() }
    }
    if (-not $barleyInterpreter) {
        throw 'Install Python 3.13 (64-bit) from https://www.python.org/downloads/windows/ and enable Add Python to PATH. Python 3.11 and 3.12 (64-bit) also work. Then run this installer again.'
    }
    & $barleyInterpreter -m venv .venv
    if ($LASTEXITCODE -ne 0) { throw 'The virtual environment could not be created.' }
}
& $barleyPython -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed. Check the internet connection and rerun INSTALL_WINDOWS.bat.' }
Write-Host ''
Write-Host 'Installation complete. Open START_WINDOWS.bat to start Barley Review.' -ForegroundColor Green
