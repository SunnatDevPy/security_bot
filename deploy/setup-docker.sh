#!/usr/bin/env bash
# Bir marta: sudo bash deploy/setup-docker.sh
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
apt-get -o DPkg::Lock::Timeout=180 -qq update
apt-get -o DPkg::Lock::Timeout=180 -qq -y install docker.io docker-compose-v2 docker-buildx cron curl >/dev/null
systemctl enable --now docker cron >/dev/null 2>&1
usermod -aG docker "${SUDO_USER:?sudo orqali ishga tushiring}"
echo "TAYYOR: $(docker --version)"
