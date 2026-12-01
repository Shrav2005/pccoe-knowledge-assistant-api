# Stop all services. Data (database, Redis, downloaded documents) stays in Docker volumes.
Set-Location (Split-Path -Parent $PSScriptRoot)
docker compose stop
