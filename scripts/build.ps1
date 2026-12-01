# Build the Docker image from a copy of the project outside OneDrive.
# (OneDrive "online-only" placeholder files make `docker build` fail with "invalid file request".)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$stage = Join-Path $env:TEMP 'pccoe-assistant-build'
robocopy $root $stage /MIR /XD .git .venv node_modules dist data backups __pycache__ .pytest_storage /XF .env *.pyc /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy failed ($LASTEXITCODE)" }
docker build --target app -t pccoe-assistant:latest $stage
if ($LASTEXITCODE -ne 0) { throw 'docker build failed' }
Set-Location $root
docker compose up -d --no-build
