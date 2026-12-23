#!/usr/bin/env bash
# Bazani saqlaydi (oxirgi 14 kun) va nusxasini security bot orqali OWNER_ID ga yuboradi. Cron har kuni ishga tushiradi.
# Boshqa loyiha uchun: bash deploy/backup.sh ~/stock-zayafka
set -Eeuo pipefail
cd "$(dirname "$0")/.."
PROJECT="$(realpath "${1:-.}")"
NAME="$(basename "$PROJECT")"
DIR="${BACKUP_DIR:-$HOME/backups/$NAME}"
API="${TELEGRAM_API:-https://api.telegram.org}"

env_value() { sed -n "s/^$1=//p" .env | tail -n 1 | tr -d "\"'\r"; }
TOKEN="$(env_value BOT_TOKEN)"
OWNER="$(env_value OWNER_ID)"

# Token buyruqlar ro'yxatida ko'rinmasligi uchun manzil stdin orqali beriladi
telegram() { printf 'url = "%s/bot%s/%s"\n' "$API" "$TOKEN" "$1" | curl -fsS --retry 3 --max-time 120 -K - "${@:2}" >/dev/null; }

dc() { docker compose --project-directory "$PROJECT" -f "$PROJECT/docker-compose.yml" "$@"; }

trap 'telegram sendMessage -d chat_id="$OWNER" --data-urlencode "text=⚠️ $NAME: baza zaxirasi olinmadi" || true' ERR

mkdir -p "$DIR"
chmod 700 "$DIR"
FILE="$DIR/${NAME}_$(date +%Y%m%d_%H%M%S).dump"
dc exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > "$FILE.tmp"
dc exec -T db pg_restore --list < "$FILE.tmp" >/dev/null   # fayl buzilmaganini tekshirish
mv "$FILE.tmp" "$FILE"
find "$DIR" -name "${NAME}_*.dump*" -mtime +14 -delete
telegram sendDocument -F chat_id="$OWNER" -F "caption=🗄 $NAME zaxirasi $(date +%d.%m.%Y)" -F "document=@$FILE"
echo "$(date '+%F %T') OK $FILE $(stat -c %s "$FILE") bayt"
