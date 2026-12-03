#!/usr/bin/env bash
set -euo pipefail

SETUP_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OVERLAY="$SETUP_ROOT/K8S/overlays/prod"

[ -f "$OVERLAY/infra.secrets.env" ] && \
[ -f "$OVERLAY/vault.secrets.env" ] && \
[ -f "$OVERLAY/backend.secrets.env" ] || {
  echo "Önce 02-sync-env.sh çalıştırılmalı." >&2
  exit 1
}

kubectl apply -k "$OVERLAY"

kubectl rollout status statefulset/postgres -n taz-infra --timeout=600s
kubectl rollout status statefulset/redis -n taz-infra --timeout=300s
kubectl rollout status statefulset/rabbitmq -n taz-infra --timeout=300s
kubectl rollout status statefulset/minio -n taz-infra --timeout=300s
kubectl rollout status deployment/seq -n taz-infra --timeout=300s
kubectl rollout status deployment/vault -n taz-infra --timeout=600s
kubectl rollout status deployment -n taz-prod --timeout=1200s

kubectl get pods -n taz-infra -o wide
kubectl get pods -n taz-prod -o wide
kubectl get pvc -A
kubectl get ingress -A
