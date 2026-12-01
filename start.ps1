# Local start: builds the frontend once and serves everything from http://127.0.0.1:8000
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$venv = Join-Path $root '.venv'
$py = Join-Path $venv 'Scripts\python.exe'
if (-not (Test-Path $py)) { python -m venv $venv }
& $py -m pip install -q -r (Join-Path $root 'backend\requirements.txt')
Push-Location (Join-Path $root 'frontend')
if (-not (Test-Path 'node_modules')) { npm ci --no-audit --no-fund }
npm run build
Pop-Location
$port = if ($env:PORT) { $env:PORT } else { '8000' }
Write-Host "Open http://127.0.0.1:$port  (Ctrl+C to stop)"
Push-Location (Join-Path $root 'backend')
& $py -m uvicorn app.main:app --host 127.0.0.1 --port $port
Pop-Location
