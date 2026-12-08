#!/usr/bin/env bash
# =============================================================================
# Taz.SaaS — 02 Backend Services (Vault → servisler → Agent → Gateway)
# Önkoşul: 01-infra.sh (taz-saas-internal network'ü ve altyapı ayakta olmalı)
#
# Kullanım: ./02-services.sh [up|down|pull|ps|logs] [docker|podman|k3s|k8s]   (varsayılan: up)
# =============================================================================
set -euo pipefail
cd "$(dirname "$0")"

PROJECT="taz-apps"
COMPOSE_FILE="docker-compose.apps.yml"
ENV_FILES=(.env .env.services)
ACTION="${1:-up}"

# Başlatma sırası: vault → SERVICES → agent → gateway
SERVICES=(identity payment content bcm llmgateway prompt knowledge toolregistry
          conversation analytics connector connector-worker webscraping business
          workflow guardrail embedding slm speech platform-control-plane)
VAULT_WAIT_SECONDS=120

source scripts/install-runtime.sh
select_runtime "$@"
if [ "$ENGINE" = k3s ] || [ "$ENGINE" = k8s ]; then
  run_kubernetes_stage 2
  exit 0
fi

# ── Ön kontroller ────────────────────────────────────────────
for f in "${ENV_FILES[@]}" .env.vault.sync "$COMPOSE_FILE"; do
  [ -f "$f" ] || { echo "Eksik dosya: $f"; exit 1; }
done
"$ENGINE" network inspect taz-saas-internal >/dev/null 2>&1 \
  || { echo "taz-saas-internal network'ü yok — önce ./01-infra.sh çalıştırın"; exit 1; }
check_postgres
check_models
prepare_host_dirs

ENV_ARGS=()
for f in "${ENV_FILES[@]}"; do ENV_ARGS+=(--env-file "$f"); done
compose() { "${COMPOSE[@]}" -p "$PROJECT" "${ENV_ARGS[@]}" -f "$COMPOSE_FILE" "$@"; }

wait_vault_healthy() {
  echo "Vault healthy bekleniyor (en fazla ${VAULT_WAIT_SECONDS}s)..."
  local waited=0 status
  while [ "$waited" -lt "$VAULT_WAIT_SECONDS" ]; do
    status="$("$ENGINE" ps --filter "name=vault-service" --format '{{.Status}}' | head -1)"
    case "$status" in
      *"(healthy)"*) echo "Vault healthy."; return 0 ;;
    esac
    sleep 3; waited=$((waited + 3))
  done
  echo "Vault ${VAULT_WAIT_SECONDS}s içinde healthy olmadı. Son durum: ${status:-yok}"
  echo "Loglar: $ENGINE logs \$($ENGINE ps -q --filter name=vault-service)"
  exit 1
}

# ── Aksiyon ──────────────────────────────────────────────────
case "$ACTION" in
  up)
    compose pull
    compose up -d vault-service
    wait_vault_healthy
    compose up -d "${SERVICES[@]}"
    compose up -d agent
    compose up -d gateway
    compose ps
    ;;
  down) compose down ;;
  pull) compose pull ;;
  ps)   compose ps ;;
  logs) compose logs -f --tail=100 ;;
  *) echo "Bilinmeyen aksiyon: $ACTION (up|down|pull|ps|logs)"; exit 1 ;;
esac
