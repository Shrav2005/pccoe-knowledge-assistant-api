# Back up the PostgreSQL database (compressed custom format) and the stored original documents.
# Binary data is copied with `docker compose cp` (PowerShell redirection would corrupt it).
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
New-Item -ItemType Directory -Force backups | Out-Null
docker compose exec -T db sh -c "pg_dump -U `"`$POSTGRES_USER`" -d `"`$POSTGRES_DB`" -Fc -f /tmp/backup.dump"
docker compose cp db:/tmp/backup.dump "backups/pccoe-db-$stamp.dump"
docker compose exec -T db rm -f /tmp/backup.dump
docker compose exec -T worker tar -czf /tmp/storage.tgz -C /data storage
docker compose cp worker:/tmp/storage.tgz "backups/pccoe-storage-$stamp.tgz"
docker compose exec -T worker rm -f /tmp/storage.tgz
Get-ChildItem backups | Sort-Object LastWriteTime -Descending | Select-Object -First 4 Name, Length
