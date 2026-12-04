$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
$Python = $env:EDGE_ML_PYTHON
if (-not $Python) {
    $VenvPython = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
    if (Test-Path -LiteralPath $VenvPython) { $Python = $VenvPython } else { $Python = 'python' }
}
Push-Location $RepoRoot
try {
    & $Python -m experiments.run_forecaster --config experiments/config/rq1_forecast.yaml
    exit $LASTEXITCODE
}
finally {
    Pop-Location
}
