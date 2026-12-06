#!/usr/bin/env bash
# =============================================================================
# Taz.SaaS — 01 Infrastructure (Redis, RabbitMQ, Seq, Chrome)
# taz-saas-internal network'ünü oluşturur — 02 ve 03'ten önce çalıştırılmalı.
#
# Kullanım: ./01-infra.sh [up|down|pull|ps|logs] [docker|podman|k3s|k8s]   (varsayılan: up)
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")"

PROJECT="taz-infra"
COMPOSE_FILE="docker-compose.infra.yml"
ENV_FILES=(.env .env.infra)
ACTION="${1:-up}"

source scripts/install-runtime.sh
select_runtime "$@"
if [ "$ENGINE" = k3s ] || [ "$ENGINE" = k8s ]; then
  run_kubernetes_stage 1
  exit 0
fi

# ── Ön kontroller ────────────────────────────────────────────
for f in "${ENV_FILES[@]}" "$COMPOSE_FILE"; do
  [ -f "$f" ] || { echo "Eksik dosya: $PWD/$f"; exit 1; }
done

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
