#!/usr/bin/env bash
# =============================================================================
# Taz.SaaS — tek komutla kurulum
#
# Kullanım: ./setup.sh [up|down|configure] [docker|podman|k3s|k8s]   (varsayılan: up)
#   up        — ilk kurulumda gerekli tüm değerleri sorar, .env dosyalarını (K3S/K8S'te
#               ayrıca Secret/ConfigMap'leri) üretir; ardından 01 → 02 → 03 çalışır.
#   configure — tüm soruları yeniden sorar (Enter = mevcut değer korunur), kurulum yapmaz.
#   down      — 03 → 02 → 01 sırasıyla durdurur.
# Etkileşimsiz kullanım: her soru TAZ_SETUP_<ID> ortam değişkeniyle verilebilir
# (bkz. scripts/configure-env.py).
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")"

ACTION="${1:-up}"
source scripts/install-runtime.sh
case "$ACTION" in
  up|down|configure) ;;
  *) echo "Bilinmeyen aksiyon: $ACTION (up|down|configure)" >&2; exit 1 ;;
esac
select_runtime "$@"
export INSTALL_MODE="$ENGINE"

case "$ACTION" in
  configure) configure_env reconfigure ;;
  up)
    ./01-infra.sh up "$ENGINE"
    ./02-services.sh up "$ENGINE"
    ./03-webapps.sh up "$ENGINE"
    ;;
  down)
    ./03-webapps.sh down "$ENGINE"
    ./02-services.sh down "$ENGINE"
    ./01-infra.sh down "$ENGINE"
    ;;
esac
