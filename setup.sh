#!/usr/bin/env bash
# =============================================================================
# Taz.SaaS — tek komutla kurulum
#
# Kullanım: ./setup.sh [up|down|configure|check] [docker|podman|k3s|k8s]   (varsayılan: up)
#   up        — ilk kurulumda gerekli tüm değerleri sorar, .env dosyalarını (K3S/K8S'te
#               ayrıca Secret/ConfigMap'leri) üretir; ardından 01 → 02 → 03 çalışır.
#   configure — tüm soruları yeniden sorar (Enter = mevcut değer korunur), kurulum yapmaz.
#   down      — 03 → 02 → 01 sırasıyla durdurur.
#   check     — (k3s/k8s) `up`'ın cluster'a bir şey uygulamadan önce yaptığı her şey: env dosyaları, pod CIDR türetme,
#               Traefik X-Forwarded-For güvenlik kontrolü, birleşik config + zorunlu anahtar/secret preflight'ı.
#               Cluster'a hiçbir şey uygulamaz. `up` aynı preflight'ı kendisi de çalıştırır.
# Etkileşimsiz kullanım: her soru TAZ_SETUP_<ID> ortam değişkeniyle verilebilir
# (bkz. scripts/configure-env.py).
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")"

ACTION="${1:-up}"
source scripts/install-runtime.sh
case "$ACTION" in
  up|down|configure|check) ;;
  *) echo "Bilinmeyen aksiyon: $ACTION (up|down|configure|check)" >&2; exit 1 ;;
esac
select_runtime "$@"
export INSTALL_MODE="$ENGINE"

case "$ACTION" in
  configure) configure_env reconfigure ;;
  check) readiness_check ;;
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
