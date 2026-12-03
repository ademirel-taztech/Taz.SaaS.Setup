#!/usr/bin/env bash
set -euo pipefail

SETUP_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
K8S_ROOT="$SETUP_ROOT/K8S"

command -v kubectl >/dev/null || { echo "kubectl bulunamadı" >&2; exit 1; }
kubectl cluster-info >/dev/null
kubectl get nodes -o wide

echo "--- K3s ---"
if command -v k3s >/dev/null; then
  k3s --version
else
  kubectl get nodes -o jsonpath='{.items[0].status.nodeInfo.containerRuntimeVersion}{"\n"}'
fi

echo "--- Traefik ---"
kubectl get deployment traefik -n kube-system

echo "--- Capacity ---"
kubectl describe nodes | rg -n "Capacity:|Allocatable:|cpu:|memory:|ephemeral-storage:|Allocated resources:" -A8

echo "--- Required source files ---"
for f in \
  "$SETUP_ROOT/.env" \
  "$SETUP_ROOT/.env.infra" \
  "$SETUP_ROOT/.env.services" \
  "$SETUP_ROOT/.env.web" \
  "$SETUP_ROOT/.env.vault.sync" \
  "$K8S_ROOT/overlays/prod/kustomization.yaml"; do
  [ -f "$f" ] || { echo "Eksik dosya: $f" >&2; exit 1; }
done

echo "Preflight başarılı."
