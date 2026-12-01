# Development mode on Windows: PostgreSQL + Redis in Docker, API + worker + Vite dev server run natively with hot reload.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
docker compose up -d db redis
$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { python -m venv .venv }
& $py -m pip install -q -r backend\requirements.txt -r backend\requirements-dev.txt
Push-Location backend; & $py -m alembic upgrade head; Pop-Location
$env:VITE_API_TARGET = 'http://127.0.0.1:8801'
Start-Process -FilePath $py -ArgumentList '-m','uvicorn','app.main:app','--reload','--port','8801' -WorkingDirectory (Join-Path $root 'backend')
Start-Process -FilePath $py -ArgumentList '-m','app.jobs.worker' -WorkingDirectory (Join-Path $root 'backend')
Push-Location frontend; if (-not (Test-Path node_modules)) { npm ci }; npm run dev; Pop-Location
