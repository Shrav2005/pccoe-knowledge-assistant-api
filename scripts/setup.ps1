# One-time setup on Windows: checks prerequisites, creates .env with random secrets, builds images, starts the stack.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
function Need($cmd, $hint) { if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) { throw "$cmd not found. $hint" } }
Need docker 'Install Docker Desktop: https://www.docker.com/products/docker-desktop/'
docker info --format '{{.ServerVersion}}' | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'Docker Desktop is not running. Start it and retry.' }
function RandHex($n) { -join ((1..$n) | ForEach-Object { '{0:x}' -f (Get-Random -Maximum 16) }) }
if (-not (Test-Path .env)) {
    $key = Read-Host 'Gemini API key (press Enter to skip; answers will then be extractive quotes)'
    (Get-Content .env.example) `
        -replace '^GEMINI_API_KEY=.*', "GEMINI_API_KEY=$key" `
        -replace '^POSTGRES_PASSWORD=.*', "POSTGRES_PASSWORD=$(RandHex 36)" `
        -replace '^JWT_SECRET=.*', "JWT_SECRET=$(RandHex 64)" `
        -replace '^ADMIN_TOKEN=.*', "ADMIN_TOKEN=$(RandHex 48)" | Set-Content -Encoding utf8 .env
    Write-Host 'Created .env with random secrets.'
}
docker compose build
docker compose up -d
Write-Host "`nStarting... open http://127.0.0.1:8800 once 'docker compose ps' shows the api as healthy."
Write-Host "Register the username listed in ADMIN_USERS (default 'admin') to get the admin dashboard, then start a crawl from Jobs."
