#!/usr/bin/env bash
# Zaxiradan tiklash: bash deploy/restore.sh ~/backups/security/security_....dump
set -euo pipefail
FILE="$(realpath "${1:?zaxira faylini ko\'rsating}")"
cd "$(dirname "$0")/.."
docker compose stop bot
docker compose exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists --no-owner --single-transaction' < "$FILE"
docker compose start bot
echo "TIKLANDI: $FILE"
