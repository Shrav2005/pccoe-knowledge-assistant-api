#!/usr/bin/env sh
# Linux/macOS equivalent of backup.ps1
set -e
cd "$(dirname "$0")/.."
stamp=$(date +%Y%m%d-%H%M%S); mkdir -p backups
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc -f /tmp/backup.dump'
docker compose cp db:/tmp/backup.dump "backups/pccoe-db-$stamp.dump" && docker compose exec -T db rm -f /tmp/backup.dump
docker compose exec -T worker tar -czf /tmp/storage.tgz -C /data storage
docker compose cp worker:/tmp/storage.tgz "backups/pccoe-storage-$stamp.tgz" && docker compose exec -T worker rm -f /tmp/storage.tgz
ls -lh backups | tail -3
