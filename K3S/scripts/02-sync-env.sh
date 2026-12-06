#!/usr/bin/env bash
set -euo pipefail
SETUP_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DEPLOY_ENV="${DEPLOY_ENV:-prod}"
case "$DEPLOY_ENV" in dev|prod) ;; *) echo "DEPLOY_ENV dev veya prod olmalı" >&2; exit 1 ;; esac
REGISTRY="${REGISTRY:-ghcr.io}"
[ "$REGISTRY" = ghcr.io ] || { echo "REGISTRY=ghcr.io gerekli" >&2; exit 1; }

python3 "$SETUP_ROOT/scripts/prepare-k8s-env.py" "$SETUP_ROOT" "$DEPLOY_ENV"
kubectl apply -f "$SETUP_ROOT/K8S/base/namespaces.yaml"

registry_secret_missing() {
  local namespace
  for namespace in taz-infra taz-prod; do
    kubectl get secret ghcr-registry -n "$namespace" >/dev/null 2>&1 || return 0
  done
  return 1
}

# İlk kurulumda registry secret'ı yoksa GHCR bilgileri sorulur; token diske yazılmaz.
if { [ -z "${GH_USER:-}" ] || [ -z "${GH_TOKEN:-}" ]; } && [ -t 0 ] && registry_secret_missing; then
  read -rp "GHCR kullanıcı adı [${GH_USER:-}]: " answer
  GH_USER="${answer:-${GH_USER:-}}"
  read -rsp "GHCR token (read:packages, ekrana yazılmaz): " GH_TOKEN
  echo
fi

if [ -n "${GH_USER:-}" ] && [ -n "${GH_TOKEN:-}" ]; then
  for namespace in taz-infra taz-prod; do
    kubectl create secret docker-registry ghcr-registry \
      --docker-server="$REGISTRY" --docker-username="$GH_USER" \
      --docker-password="$GH_TOKEN" -n "$namespace" \
      --dry-run=client -o yaml | kubectl apply -f -
  done
else
  for namespace in taz-infra taz-prod; do
    kubectl get secret ghcr-registry -n "$namespace" >/dev/null || {
      echo "İlk kurulumda GH_USER ve GH_TOKEN gerekli ($namespace/ghcr-registry)." >&2
      exit 1
    }
  done
fi
echo "Namespace, registry secret ve Vault senkronizasyon kaynakları hazır."
