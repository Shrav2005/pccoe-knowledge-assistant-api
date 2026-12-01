# Start (or restart) the whole stack. Safe to run repeatedly: compose never starts duplicate containers.
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
docker compose up -d
docker compose ps
$port = (Select-String -Path .env -Pattern '^APP_PORT=(\d+)' -ErrorAction SilentlyContinue).Matches.Groups[1].Value
if (-not $port) { $port = 8800 }
Write-Host "App: http://127.0.0.1:$port   API docs: http://127.0.0.1:$port/api/docs"
