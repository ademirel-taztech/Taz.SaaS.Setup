#!/usr/bin/env bash
# =============================================================================
# Taz.SaaS — 03 Web Apps (web, app, admin, taz-landing, widget)
# Önkoşul: 01-infra.sh (taz-saas-internal network'ü), 02-services.sh (API)
#
# Kullanım: ./03-webapps.sh [up|down|pull|ps|logs] [docker|podman|k3s|k8s]   (varsayılan: up)
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")"

PROJECT="taz-webui"
COMPOSE_FILE="docker-compose.webui.yml"
ENV_FILES=(.env .env.web)
ACTION="${1:-up}"

source scripts/install-runtime.sh
select_runtime "$@"
if [ "$ENGINE" = k3s ] || [ "$ENGINE" = k8s ]; then
  run_kubernetes_stage 3
  exit 0
fi

# ── Ön kontroller ────────────────────────────────────────────
for f in "${ENV_FILES[@]}" "$COMPOSE_FILE"; do
  [ -f "$f" ] || { echo "Eksik dosya: $f"; exit 1; }
done
"$ENGINE" network inspect taz-saas-internal >/dev/null 2>&1 \
  || { echo "taz-saas-internal network'ü yok — önce ./01-infra.sh çalıştırın"; exit 1; }

ENV_ARGS=()
for f in "${ENV_FILES[@]}"; do ENV_ARGS+=(--env-file "$f"); done
compose() { "${COMPOSE[@]}" -p "$PROJECT" "${ENV_ARGS[@]}" -f "$COMPOSE_FILE" "$@"; }

# ── Aksiyon ──────────────────────────────────────────────────
case "$ACTION" in
  up)
    compose pull
    compose up -d
    compose ps
    ;;
  down) compose down ;;
  pull) compose pull ;;
  ps)   compose ps ;;
  logs) compose logs -f --tail=100 ;;
  *) echo "Bilinmeyen aksiyon: $ACTION (up|down|pull|ps|logs)"; exit 1 ;;
esac
