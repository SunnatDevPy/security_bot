#!/usr/bin/env bash
# Bazani saqlaydi (oxirgi 14 kun) va nusxasini Telegram'da OWNER_ID ga yuboradi. Cron har kuni ishga tushiradi.
set -Eeuo pipefail
cd "$(dirname "$0")/.."
DIR="${BACKUP_DIR:-$HOME/backups/security}"
API="${TELEGRAM_API:-https://api.telegram.org}"

env_value() { sed -n "s/^$1=//p" .env | tail -n 1 | tr -d "\"'\r"; }
TOKEN="$(env_value BOT_TOKEN)"
OWNER="$(env_value OWNER_ID)"

# Token buyruqlar ro'yxatida ko'rinmasligi uchun manzil stdin orqali beriladi
telegram() { printf 'url = "%s/bot%s/%s"\n' "$API" "$TOKEN" "$1" | curl -fsS --retry 3 --max-time 120 -K - "${@:2}" >/dev/null; }

trap 'telegram sendMessage -d chat_id="$OWNER" --data-urlencode "text=⚠️ Security bot: baza zaxirasi olinmadi" || true' ERR

mkdir -p "$DIR"
chmod 700 "$DIR"
FILE="$DIR/security_$(date +%Y%m%d_%H%M%S).dump"
docker compose exec -T db sh -c 'pg_dump -U "$POSTGRES_USER" -Fc "$POSTGRES_DB"' > "$FILE.tmp"
docker compose exec -T db pg_restore --list < "$FILE.tmp" >/dev/null   # fayl buzilmaganini tekshirish
mv "$FILE.tmp" "$FILE"
find "$DIR" -name 'security_*.dump*' -mtime +14 -delete
telegram sendDocument -F chat_id="$OWNER" -F "caption=🗄 Security bot zaxirasi $(date +%d.%m.%Y)" -F "document=@$FILE"
echo "$(date '+%F %T') OK $FILE $(stat -c %s "$FILE") bayt"
