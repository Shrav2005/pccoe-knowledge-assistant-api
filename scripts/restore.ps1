# Restore a database dump (and optionally the document storage archive). Asks before overwriting.
param([Parameter(Mandatory)][string]$DbDump, [string]$StorageArchive)
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)
$ok = Read-Host "This REPLACES the current database with $DbDump. Type RESTORE to continue"
if ($ok -ne 'RESTORE') { Write-Host 'Cancelled.'; exit 1 }
docker compose stop api worker
docker compose cp $DbDump db:/tmp/restore.dump
docker compose exec -T db sh -c "pg_restore -U `"`$POSTGRES_USER`" -d `"`$POSTGRES_DB`" --clean --if-exists --no-owner /tmp/restore.dump; rm -f /tmp/restore.dump"
if ($StorageArchive) {
    docker compose start worker
    docker compose cp $StorageArchive worker:/tmp/storage.tgz
    docker compose exec -T worker sh -c "tar -xzf /tmp/storage.tgz -C /data && rm -f /tmp/storage.tgz"
}
docker compose start api worker
Write-Host 'Restore complete.'
